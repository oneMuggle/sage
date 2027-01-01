"""工具权限执行层（M1 工具安全加固）。

移植 claw-code ``rust/crates/runtime/src/permission_enforcer.rs`` 与
``permissions.rs`` 的"先执行许可、后分发工具"（enforcement-before-dispatch）
设计，适配 sage 桌面 GUI 形态：

- 四种权限模式（``PermissionMode``）对应 claw 的 ReadOnly / WorkspaceWrite /
  Prompt / DangerFullAccess。
- 用户规则（``PermissionRule``，fnmatch 通配）优先于模式矩阵，顺序为
  **deny > allow > ask**（deny 永远胜出）。
- EXECUTE 类工具额外跑 bash 风险校验（``backend.tools.bash_validation``）：
  DESTRUCTIVE 命令在 READ_ONLY 下直接拒，在其它模式（含 FULL_ACCESS）
  升级为 needs_approval——这是显式 allow 规则也无法绕过的安全网。

本模块不依赖 FastAPI / asyncio，可单测。设置加载（``load_enforcer_from_settings``）
惰性导入 settings_repo，避免 tools ↔ data 循环依赖。
"""

from __future__ import annotations

import fnmatch
import logging
import threading
from collections import OrderedDict
from contextvars import Token
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from backend.domain.tool_names import (
    MCP_TOOL_PREFIX,
    PLUGIN_TOOL_PREFIX,
    is_plugin_tool_wildcard,
    plugin_tool_belongs_to_plugin,
    plugin_tool_wildcard_for_plugin,
    tool_name_in_allowlist,
)
from backend.tools.base import _is_safe_path
from backend.tools.bash_validation import BashRisk, validate_bash
from backend.tools.context import (
    current_tool_context,
    reset_approved_paths,
    set_approved_paths,
)

logger = logging.getLogger(__name__)


class PermissionMode(str, Enum):
    """全局权限模式（持久化值即枚举 value）。"""

    READ_ONLY = "read_only"
    WORKSPACE_WRITE = "workspace_write"
    PROMPT = "prompt"
    FULL_ACCESS = "full_access"


class ToolCapability(str, Enum):
    """工具能力分级——决定模式矩阵如何适用。"""

    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"


#: 内置工具能力分类表 —— 必须覆盖 ``ALL_BUILTIN_TOOL_NAMES`` 全部工具。
#:
#: 2026-11-05 自管理对等 M0.1：此前只登记 24 个工具，其余 ~87 个内置
#: 工具全部回退 ``DEFAULT_TOOL_CAPABILITY``（WRITE），在默认
#: WORKSPACE_WRITE 模式下被静默放行 —— 含 update_sage_config /
#: schedule_task / git_commit / apply_patch / checkpoint_restore 与
#: 大量 office 写工具。现按工具真实副作用逐条登记；
#: ``tests/unit/test_tool_capabilities.py`` 断言本表与
#: ``ALL_BUILTIN_TOOL_NAMES`` 精确相等，新增内置工具漏登记会直接 CI 红灯。
#:
#: 分类口径：
#: - READ：无本地副作用（含纯读取型网络工具 web_search / web_fetch）；
#: - WRITE：修改本地状态或工作区（配置、git、office、todo、设计产物等）；
#: - EXECUTE：执行代码/命令，或对机器外产生不可撤销动作
#:   （浏览器登录/导航、office_delete 等不可逆删除）。
#:
#: R90 的动态插件工具无法逐一枚举，统一以 ``plugin__`` 前缀归 EXECUTE：
#: 调用 handler 即执行第三方代码，manifest 权限只是声明、不是沙箱。
TOOL_CAPABILITIES: Dict[str, ToolCapability] = {
    # --- 文件 / 代码探索 ---
    "read_file": ToolCapability.READ,
    "list_dir": ToolCapability.READ,
    "glob_search": ToolCapability.READ,
    "grep_search": ToolCapability.READ,
    "file_summary": ToolCapability.READ,
    "codebase_search": ToolCapability.READ,
    "symbol_search": ToolCapability.READ,
    "write_file": ToolCapability.WRITE,
    "edit_file": ToolCapability.WRITE,
    "apply_patch": ToolCapability.WRITE,
    # --- 网络 ---
    "web_search": ToolCapability.READ,
    "web_fetch": ToolCapability.READ,
    "http_download": ToolCapability.WRITE,
    "download_status": ToolCapability.WRITE,
    "download_cancel": ToolCapability.WRITE,
    # --- 记忆 / 会话检索 ---
    "memory_search": ToolCapability.READ,
    # M4：记忆原文展开 + 深层分层查询（只读）
    "memory_expand": ToolCapability.READ,
    "memory_reflect": ToolCapability.READ,
    "memory_save": ToolCapability.WRITE,
    "session_search": ToolCapability.READ,
    # v2 (2026-12): session_read — 分页读取单会话消息历史（READ 级）
    "session_read": ToolCapability.READ,
    "lsp": ToolCapability.READ,  # P5-T1：语言服务器只读语义导航（READ，workspace 边界）
    # --- Office 只读面 ---
    "office_list": ToolCapability.READ,
    "office_read": ToolCapability.READ,
    "office_read_pdf": ToolCapability.READ,
    "office_read_pdf_form": ToolCapability.READ,
    "office_read_latex": ToolCapability.READ,
    "office_analyze": ToolCapability.READ,
    "office_analyze_word_template": ToolCapability.READ,
    "office_analyze_ppt_template": ToolCapability.READ,
    "office_analyze_latex_template": ToolCapability.READ,
    "office_parse_bibtex": ToolCapability.READ,
    "office_lint_word": ToolCapability.READ,
    "office_audit_word": ToolCapability.READ,
    "office_audit_latex": ToolCapability.READ,
    "office_audit_latex_pdf": ToolCapability.READ,
    "office_check_latex_compliance": ToolCapability.READ,
    "office_extract_rules": ToolCapability.READ,
    "office_batch_audit": ToolCapability.READ,
    "office_style_from_rulepack": ToolCapability.READ,
    "office_journal_parse_template": ToolCapability.READ,
    "office_journal_validate": ToolCapability.READ,
    # --- Office 写入面（可撤销/可恢复的本地写） ---
    "office_create": ToolCapability.WRITE,
    "office_update": ToolCapability.WRITE,
    "office_restore": ToolCapability.WRITE,
    "office_archive": ToolCapability.WRITE,
    "office_generate_pdf": ToolCapability.WRITE,
    "office_fill_pdf_form": ToolCapability.WRITE,
    "office_fill_word_template": ToolCapability.WRITE,
    "office_refill_word_template": ToolCapability.WRITE,
    "office_convert_word": ToolCapability.WRITE,
    "office_fill_ppt_template": ToolCapability.WRITE,
    "office_fill_latex_template": ToolCapability.WRITE,
    "office_fix_word": ToolCapability.WRITE,
    "office_repair_word": ToolCapability.WRITE,
    "office_ooxml": ToolCapability.WRITE,
    "office_revise_word": ToolCapability.WRITE,
    "office_render_audit": ToolCapability.WRITE,
    "office_apply_word_style": ToolCapability.WRITE,
    "office_refresh_toc": ToolCapability.WRITE,
    "office_compile_latex": ToolCapability.WRITE,
    "office_latexdiff": ToolCapability.WRITE,
    "office_extract_latex_project": ToolCapability.WRITE,
    "office_journal_fill_from_content": ToolCapability.WRITE,
    "office_journal_generate_article": ToolCapability.WRITE,
    # 2026-11-05 M0.3：删除是不可逆动作，归执行面 —— 默认模式下逐次审批。
    "office_delete": ToolCapability.EXECUTE,
    # --- 运行时诊断 / 执行 ---
    "runtime_probe": ToolCapability.READ,
    "project_diagnose": ToolCapability.READ,
    "runtime_exec": ToolCapability.EXECUTE,
    "repl": ToolCapability.EXECUTE,
    # execute_code 与 bash 同级：子进程可执行任意代码（RPC 禁止面见 execute_code_tool._rpc_denial_reason）。
    "execute_code": ToolCapability.EXECUTE,
    # --- Git ---
    "git_branch": ToolCapability.READ,
    "git_commit_message": ToolCapability.READ,
    "git_diff": ToolCapability.READ,
    "git_log": ToolCapability.READ,
    "git_status": ToolCapability.READ,
    "git_checkout": ToolCapability.WRITE,
    "git_commit": ToolCapability.WRITE,
    "git_stash": ToolCapability.WRITE,
    # --- 检查点 ---
    "checkpoint_create": ToolCapability.READ,
    "checkpoint_list": ToolCapability.READ,
    "checkpoint_restore": ToolCapability.WRITE,
    # --- 浏览器 ---
    "browser_launch": ToolCapability.EXECUTE,
    "browser_login": ToolCapability.EXECUTE,
    "browser_navigate": ToolCapability.EXECUTE,
    "browser_snapshot": ToolCapability.READ,
    "browser_screenshot": ToolCapability.READ,
    "browser_downloads": ToolCapability.READ,
    "browser_interact": ToolCapability.WRITE,
    "browser_cookies": ToolCapability.WRITE,
    "browser_close": ToolCapability.WRITE,
    "browser_tabs": ToolCapability.WRITE,
    # 多账号（2026-11-20）：列表只读；切换会清 cookie/localStorage 并刷新
    # 外部页面（改变对外身份），按 EXECUTE 对待（同 browser_login 口径）。
    "browser_list_accounts": ToolCapability.READ,
    "browser_switch_account": ToolCapability.EXECUTE,
    # --- 技能 ---
    # skill 可编排任意工具调用, SKILL.md 脚本更直接跑子进程(script_runner
    # 沙箱内), 语义上是"执行任意动作"——按最严格能力对待。
    "skill": ToolCapability.EXECUTE,
    # skill_save 只产出 pending 草稿, 生效仍需用户在 UI 审批, 属本地写。
    "skill_save": ToolCapability.WRITE,
    # skill_read_resource 只读技能内白名单资源（references/scripts/assets/
    # templates），与渲染路径同口径 —— 无副作用，按 READ 对待。
    "skill_read_resource": ToolCapability.READ,
    # --- 站点知识沉淀（spec §7.1 / §6.2）---
    # profile_record_note 只写用户目录下的 notes sidecar，本地副作用。
    "profile_record_note": ToolCapability.WRITE,
    # profile_discover_backends 只写用户目录下的 backends sidecar，本地副作用。
    "profile_discover_backends": ToolCapability.WRITE,
    # --- 多模态 ---
    "text_to_speech": ToolCapability.WRITE,
    "generate_image": ToolCapability.WRITE,
    "speech_to_text": ToolCapability.READ,
    "ocr_image": ToolCapability.READ,
    # --- 文档解析 ---
    # parse_document 归 WRITE：读本地文档本身无写副作用，但 engine=auto/
    # mineru 时会把文档内容上传到内网 MinerU（出网副作用）—— 与 http_download
    # 同口径。更严的门禁由类上的 RiskClass.EXTERNAL 声明承担（EXTERNAL 工具
    # 不吃会话记忆豁免，保持逐次审批）。
    "parse_document": ToolCapability.WRITE,
    # --- 编排 / 会话内状态 ---
    # todo_write 归 READ：仅维护 agent 会话内的内部草稿状态（内存桶），
    # 对用户数据零副作用——与 claw-code 将 TodoWrite 视为非敏感工具一致。
    "todo_write": ToolCapability.READ,
    "structured_output": ToolCapability.READ,
    # ask_user_question 归 READ —— 零副作用(仅渲染问题卡片 + 等待用户输入);
    # run_loop 在分发前特判该工具名并走提问闸口, 不过权限执行器,
    # 不存在双重审批。
    "ask_user_question": ToolCapability.READ,
    # agent 归 EXECUTE —— 派生的子代理是一个自主 LLM 循环（最多 6 轮
    # run_loop、发网络请求、占 worker 线程至多 SUBAGENT_TIMEOUT_S），
    # 开放性比 skill 更强。
    "agent": ToolCapability.EXECUTE,
    # report 归 READ —— 子智能体提交执行报告，仅回传结构化数据，
    # 无文件/配置/网络副作用（与 structured_output 同口径）。
    "report": ToolCapability.READ,
    # 2026-12-25 M10: load_tool_group 归 READ —— 仅把默认延迟的工具组补装进
    # 本会话注册表（能力面扩大但不执行动作）；被加载的写工具照常过逐工具门禁。
    "load_tool_group": ToolCapability.READ,
    # --- 自管理（生效面受 SELF_MODIFY_TOOLS 逐次审批约束） ---
    "read_sage_config": ToolCapability.READ,
    "diagnose_sage_config": ToolCapability.READ,
    "update_sage_config": ToolCapability.WRITE,
    "list_scheduled_tasks": ToolCapability.READ,
    "schedule_task": ToolCapability.WRITE,
    "cancel_scheduled_task": ToolCapability.WRITE,
    # 2026-11-05: 会话唤醒 —— 注册未来自我恢复（WakeStore 持久化副作用）。
    "wake_session_at": ToolCapability.WRITE,
    # 2026-11-06 Phase 1: 后台任务一等公民 —— wake_on_background 登记 COMPLETION
    # 唤醒（持久化副作用，SELF_MODIFY 闸）；wait_background 纯轮询读。
    "wake_on_background": ToolCapability.WRITE,
    "wait_background": ToolCapability.READ,
    # --- 待办 ---
    "list_todos": ToolCapability.READ,
    "add_todo": ToolCapability.WRITE,
    "update_todo": ToolCapability.WRITE,
    "complete_todo": ToolCapability.WRITE,
    "delete_todo": ToolCapability.WRITE,
    # --- 工作日志（P2） ---
    "list_worklogs": ToolCapability.READ,
    "add_worklog": ToolCapability.WRITE,
    # --- 设计 ---
    "design_list_systems": ToolCapability.READ,
    "design_list_templates": ToolCapability.READ,
    "design_generate": ToolCapability.WRITE,
    "design_iterate": ToolCapability.WRITE,
    "design_export": ToolCapability.WRITE,
    "design_embed_chart": ToolCapability.WRITE,
    # --- 自透明只读（M1）：只读运行时状态，不进 SELF_MODIFY_TOOLS ---
    "sage_self_status": ToolCapability.READ,
    "sage_doctor": ToolCapability.READ,
    "sage_usage": ToolCapability.READ,
    # --- 命令执行 ---
    "bash": ToolCapability.EXECUTE,
    "bash_output": ToolCapability.EXECUTE,  # 读取后台 shell 输出也算执行面扩展
    "kill_shell": ToolCapability.EXECUTE,   # 终止后台进程：执行面副作用
    "literature_pipeline": ToolCapability.WRITE,
    "research_pipeline": ToolCapability.WRITE,
    "enqueue_off_peak": ToolCapability.WRITE,
    "goal_draft": ToolCapability.WRITE,
    # 软著材料生成：scan 只读扫描；generate 落盘 docx（WRITE）。
    "software_copyright_scan": ToolCapability.READ,
    "software_copyright_generate": ToolCapability.WRITE,
}

#: 未知工具默认能力（fail-safe：既不静默放行执行，也不过度拦截读）。
#: 保持 WRITE 而非 EXECUTE —— 动态 MCP / 每会话编排工具未登记时若按
#: EXECUTE 处理，会导致每次调用都要求审批；内置工具的全量覆盖由
#: ``test_tool_capabilities.py`` 守卫，插件工具由 ``plugin__`` 前缀单独归
#: EXECUTE，不依赖这个兜底。
DEFAULT_TOOL_CAPABILITY = ToolCapability.WRITE

#: 自管理工具集合：修改 Sage 自身持久行为（配置 / 定时调度）。
#:
#: 2026-11-05 M0.5：这个集合在 ``_mode_decision`` 里强制升级为审批 ——
#: WORKSPACE_WRITE（默认模式）下逐次确认，READ_ONLY 拒绝，FULL_ACCESS
#: 维持放行（与模式矩阵一致）。显式 allow 规则仍可放行：那是用户的
#: 持久授权，视为知情同意。子代理白名单本就不含这些工具，此处是主循环
#: 的最后一道闸。
SELF_MODIFY_TOOLS: FrozenSet[str] = frozenset(
    {
        "update_sage_config",
        "schedule_task",
        "cancel_scheduled_task",
        "wake_session_at",
        "wake_on_background",
    }
)

# R90 进程外插件工具的 LLM 命名空间前缀 PLUGIN_TOOL_PREFIX 单一来源在
# backend.domain.tool_names；本模块导入后再导出，classify_tool 用它把
# 全部 plugin__* 动态工具归入 EXECUTE。

#: PermissionRule.decision 合法取值
_VALID_RULE_DECISIONS = ("allow", "deny", "ask")


def classify_tool(tool_name: str) -> ToolCapability:
    """查表返回工具能力；内置工具由覆盖守卫保证全部登记。

    未登记工具回退 ``WRITE``（fail-safe）；``plugin__`` 前缀的动态插件工具
    与 ``mcp__`` 前缀的外部 MCP 工具统一归 ``EXECUTE``（对机器外产生动作，
    按执行面走模式矩阵：read_only 拒绝、workspace_write / prompt 逐次审批、
    full_access 放行）。
    """
    if tool_name.startswith((PLUGIN_TOOL_PREFIX, MCP_TOOL_PREFIX)):
        return ToolCapability.EXECUTE
    return TOOL_CAPABILITIES.get(tool_name, DEFAULT_TOOL_CAPABILITY)


@dataclass(frozen=True)
class PermissionDecision:
    """单次工具调用的许可结论（不可变）。

    Attributes:
        allowed:        是否允许执行。
        needs_approval: 是否需要用户审批（True 时 allowed 必为 False，
                        审批通过后由调用方放行执行）。
        reason:         人类可读原因（中文）。
    """

    allowed: bool
    needs_approval: bool
    reason: str

    def __post_init__(self) -> None:
        if self.needs_approval and self.allowed:
            raise ValueError("needs_approval=True 时 allowed 必须为 False")


@dataclass(frozen=True)
class PermissionRule:
    """用户持久化规则（不可变）。

    Attributes:
        tool_pattern: fnmatch 通配符，匹配工具名；``"*"`` 匹配任意工具。
        decision:     ``"allow"`` / ``"deny"`` / ``"ask"``。
    """

    tool_pattern: str
    decision: str

    def __post_init__(self) -> None:
        if self.decision not in _VALID_RULE_DECISIONS:
            raise ValueError(
                f"PermissionRule.decision must be one of {_VALID_RULE_DECISIONS}, got {self.decision!r}"
            )
        if not self.tool_pattern:
            raise ValueError("PermissionRule.tool_pattern must be non-empty")

    def matches(self, tool_name: str, plugin_name: Optional[str] = None) -> bool:
        """匹配工具名；受限插件通配只按权威插件身份匹配。

        普通 pattern 保持大小写敏感 fnmatch。`plugin__*` 与
        `plugin__<plugin>__*` 是 R92/R95 的持久信任边界，不能
        只凭完整工具名字符串前缀判断归属：插件名与 capability
        名都可含 `__`，同一字符串可能对应不同结构化身份。
        因此这类 pattern 必须同时满足：调用方提供了桥接当前
        发布记录中的 `plugin_name`、完整工具名确实属于该
        插件，且单插件 pattern 与由该权威名重新派生的通配
        完全一致。身份缺失或不一致时不命中（fail-closed）。
        """
        if is_plugin_tool_wildcard(self.tool_pattern):
            if not plugin_tool_belongs_to_plugin(tool_name, plugin_name):
                return False
            if self.tool_pattern == PLUGIN_TOOL_PREFIX + "*":
                return True
            return plugin_tool_wildcard_for_plugin(plugin_name) == self.tool_pattern
        return fnmatch.fnmatchcase(tool_name, self.tool_pattern)

    def to_dict(self) -> Dict[str, str]:
        return {"tool_pattern": self.tool_pattern, "decision": self.decision}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> PermissionRule:
        """从 JSON dict 构造；字段缺失 / 非法 → ``ValueError``。"""
        pattern = raw.get("tool_pattern")
        decision = raw.get("decision")
        if not isinstance(pattern, str) or not isinstance(decision, str):
            raise ValueError(f"rule requires string tool_pattern and decision: {raw!r}")
        return cls(tool_pattern=pattern, decision=decision)


# 会话级规则（R105）：仅存进程内存，按 chat session 隔离 ------------
#
# 「仅本次会话记住」把决定写进这里而不是 settings：enforcer
# 在 check 时按当前 ToolExecutionContext 的 session_id 查本
# 存储，与持久规则同口径（deny > allow > ask）合并裁决。
# 进程重启即全部消失（fail-safe 回到逐次询问）；会话数与每
# 会话规则数都有上限，超限按最久未用淘汰，避免长驻进程无
# 界增长。写入只发生在审批应答（见 permission_routes），且
# pattern 派生与持久化共用同一道安全闸——本存储不做校验。
_SESSION_RULES_MAX_SESSIONS = 64
_SESSION_RULES_MAX_PER_SESSION = 200
_session_rules: OrderedDict[str, List[PermissionRule]] = OrderedDict()
_session_rules_lock = threading.Lock()


def remember_session_rule(session_id: str, rule: PermissionRule) -> bool:
    """把一条规则记入指定会话（R105）；完全重复的规则不重记。

    Returns:
        True 表示新增；False 表示已存在同一条规则而跳过。
        ``session_id`` 为空时不落任何规则并返回 False。
    """
    if not session_id:
        return False
    with _session_rules_lock:
        rules = _session_rules.get(session_id)
        if rules is None:
            rules = []
            _session_rules[session_id] = rules
            while len(_session_rules) > _SESSION_RULES_MAX_SESSIONS:
                _session_rules.popitem(last=False)
        else:
            _session_rules.move_to_end(session_id)
        if rule in rules:
            return False
        if len(rules) >= _SESSION_RULES_MAX_PER_SESSION:
            del rules[0]
        rules.append(rule)
        return True


def session_rules_for(session_id: Optional[str]) -> Tuple[PermissionRule, ...]:
    """读取某会话的全部会话规则快照；无会话时为空元组。"""
    if not session_id:
        return ()
    with _session_rules_lock:
        return tuple(_session_rules.get(session_id, ()))


def forget_session_rule(session_id: str, rule: PermissionRule) -> bool:
    """从指定会话按内容删除一条会话规则（R106 撤销）。

    只删第一条与 ``rule`` 完全一致的规则（R105 写入时
    已去重，至多一条）；会话删空后移除其条目，避免
    LRU 里留空壳占位。

    Returns:
        True 表示确有删除；会话不存在、规则未命中或
        ``session_id`` 为空时返回 False（不改存储）。
    """
    if not session_id:
        return False
    with _session_rules_lock:
        rules = _session_rules.get(session_id)
        if not rules or rule not in rules:
            return False
        rules.remove(rule)
        if not rules:
            _session_rules.pop(session_id, None)
        return True


def clear_session_rules(session_id: Optional[str] = None) -> None:
    """清空会话规则：指定 ``session_id`` 只清该会话，None 清全部。"""
    with _session_rules_lock:
        if session_id is None:
            _session_rules.clear()
        else:
            _session_rules.pop(session_id, None)


# 便捷构造器 ---------------------------------------------------------------


def _allow(reason: str) -> PermissionDecision:
    return PermissionDecision(allowed=True, needs_approval=False, reason=reason)


def _deny(reason: str) -> PermissionDecision:
    return PermissionDecision(allowed=False, needs_approval=False, reason=reason)


def _ask(reason: str) -> PermissionDecision:
    return PermissionDecision(allowed=False, needs_approval=True, reason=reason)


class PermissionEnforcer:
    """执行许可检查：规则优先，模式矩阵兜底，bash 校验兜底中的兜底。

    Args:
        mode:           全局权限模式。
        rules:          用户规则序列（按声明顺序，但 deny 永远先于 allow/ask）。
        bash_validator: EXECUTE 工具的风险校验回调，签名
                        ``str -> BashValidationResult``；``None`` 时跳过。
    """

    def __init__(
        self,
        mode: PermissionMode,
        rules: Sequence[PermissionRule],
        bash_validator: Optional[Callable[[str], Any]] = None,
        path_boundary_validator: Optional[
            Callable[[str, Dict[str, Any]], Optional[PermissionDecision]]
        ] = None,
        allowed_tools: Optional[FrozenSet[str]] = None,
    ) -> None:
        self._mode = mode
        self._rules: Tuple[PermissionRule, ...] = tuple(rules)
        self._bash_validator = bash_validator
        self._path_boundary_validator = path_boundary_validator
        # P2-U（2026-12-16）：权限快照允许集 —— 非 None 时 deny-by-default
        # （不在集合内的工具一律拒绝；None = 未声明，旧行为不受限）。
        self._allowed_tools: Optional[FrozenSet[str]] = (
            frozenset(allowed_tools) if allowed_tools is not None else None
        )

    @property
    def mode(self) -> PermissionMode:
        return self._mode

    @property
    def allowed_tools(self) -> Optional[FrozenSet[str]]:
        """权限快照允许集（None = 未声明；非 None = deny-by-default）。"""
        return self._allowed_tools

    def force_mode(self, mode: PermissionMode) -> None:
        """PM1 (round8): 实例级模式覆盖（如计划模式 per-run 只读）。

        只改本实例，不写 settings —— 全局 ``permission_mode`` 配置不受影响。
        """
        self._mode = PermissionMode(mode)

    @property
    def rules(self) -> Tuple[PermissionRule, ...]:
        return self._rules

    def check(  # noqa: PLR0911 — deny-by-default 前置分支 + 既有模式矩阵返回
        self,
        tool_name: str,
        args: Optional[Dict[str, Any]] = None,
        plugin_name: Optional[str] = None,
    ) -> PermissionDecision:
        """工具分发前的许可检查（同步、无副作用）。

        Args:
            tool_name: 工具名（如 ``"bash"``）。
            args:      工具参数字典；EXECUTE 工具读 ``args["command"]`` 做
                       bash 风险校验。
            plugin_name: 桥接当前发布记录中的权威插件名；只供受限
                       插件通配规则做结构化身份匹配。缺失时这类
                       规则不命中，绝不由工具名字符串反推。

        Returns:
            ``PermissionDecision``——每个分支都带人类可读 reason。
        """
        args = args or {}
        capability = classify_tool(tool_name)
        # --- 0. 权限快照 deny-by-default ------------------------------------
        # P2-U：allowed_tools 非 None 时，不在允许集内的工具直接拒绝（含
        # 未登记动态工具）；plugin/mcp 受限通配身份校验沿用统一匹配口径。
        if self._allowed_tools is not None and not tool_name_in_allowlist(
            tool_name, self._allowed_tools, plugin_name=plugin_name
        ):
            return _deny(
                f"权限快照 deny-by-default：工具 {tool_name} 不在允许集合内"
            )
        bash_result = self._validate_execute_command(capability, args)

        # --- 1. 规则层：deny 永远胜出 ----------------------------------------
        matched = self._match_rules(tool_name, plugin_name=plugin_name)
        if matched["deny"] is not None:
            return _deny(f"规则 deny '{matched['deny']}' 命中工具 {tool_name}")

        # --- 2. 破坏性命令安全网（先于 allow 规则生效） ---------------------
        if bash_result is not None and bash_result.risk is BashRisk.DESTRUCTIVE:
            return self._escalate_destructive(bash_result)

        # --- 3. 显式 allow / ask 规则 ---------------------------------------
        if matched["allow"] is not None:
            return _allow(f"规则 allow '{matched['allow']}' 命中工具 {tool_name}")
        if matched["ask"] is not None:
            return _ask(f"规则 ask '{matched['ask']}' 命中工具 {tool_name}")

        # --- 4. 模式矩阵 ----------------------------------------------------
        decision = self._mode_decision(tool_name, capability, bash_result)
        # path boundary override（M1 架构对称扩展）：非 FULL_ACCESS 且原决策
        # 为 allow 时，边界校验可把"写工作区外"升级为 ask/deny。
        if (
            decision.allowed
            and self._mode is not PermissionMode.FULL_ACCESS
            and self._path_boundary_validator is not None
        ):
            override = self._path_boundary_validator(tool_name, args)
            if override is not None:
                return override
        return decision

    def _validate_execute_command(
        self, capability: ToolCapability, args: Dict[str, Any]
    ) -> Optional[Any]:
        """EXECUTE 能力工具跑 bash 风险校验；其余能力返回 None。"""
        if capability is not ToolCapability.EXECUTE or self._bash_validator is None:
            return None
        command = args.get("command")
        if isinstance(command, str) and command.strip():
            return self._bash_validator(command)
        return None

    def _match_rules(
        self, tool_name: str, plugin_name: Optional[str] = None
    ) -> Dict[str, Optional[str]]:
        """按优先级收集首个命中的 deny / allow / ask 规则 pattern。

        R105：当前存在工具执行上下文时，该会话的会话规则
        追加在持久规则之后一并匹配（整体仍是 deny >
        allow > ask，持久 deny 不会被会话 allow 绕开）。
        无上下文（后台任务/单测）时不查会话存储，行为
        与从前完全一致。
        """
        matched: Dict[str, Optional[str]] = {"deny": None, "allow": None, "ask": None}
        ctx = current_tool_context()
        effective = self._rules + (session_rules_for(ctx.session_id) if ctx else ())
        for rule in effective:
            if not rule.matches(tool_name, plugin_name=plugin_name):
                continue
            if matched[rule.decision] is None:
                matched[rule.decision] = rule.tool_pattern
        return matched

    def _escalate_destructive(self, bash_result: Any) -> PermissionDecision:
        """破坏性命令安全网: READ_ONLY 直接拒, 其它模式（含 FULL_ACCESS）升级审批。"""
        risk_reason = f"破坏性命令（{'；'.join(bash_result.reasons)}）"
        if self._mode is PermissionMode.READ_ONLY:
            return _deny(f"{risk_reason}：read_only 模式禁止执行")
        return _ask(f"{risk_reason}：即使在 {self._mode.value} 模式下也必须经用户确认")

    def _mode_decision(  # noqa: PLR0911 — 自管理闸增加 2 个分支，7 个 return 皆必要
        self, tool_name: str, capability: ToolCapability, bash_result: Optional[Any]
    ) -> PermissionDecision:
        """无规则命中时的模式矩阵兜底（每个分支带可读 reason）。"""
        # 自管理升级闸（M0.5）：改 Sage 自身配置/调度在非 FULL_ACCESS
        # 下必须逐次审批；READ_ONLY 直接拒绝。显式 allow 规则在上游
        # 第 3 步已放行（用户持久授权 = 知情同意），deny 永远胜出。
        if tool_name in SELF_MODIFY_TOOLS and self._mode is not PermissionMode.FULL_ACCESS:
            if self._mode is PermissionMode.READ_ONLY:
                return _deny(f"read_only 模式：禁止自管理操作 {tool_name}")
            return _ask(
                f"自管理操作 {tool_name} 会修改 Sage 自身配置/调度，"
                f"在 {self._mode.value} 模式下必须经用户逐次确认"
            )
        if self._mode is PermissionMode.FULL_ACCESS:
            return _allow(f"full_access 模式：放行 {tool_name} 工具")
        if self._mode is PermissionMode.WORKSPACE_WRITE and capability in (
            ToolCapability.READ,
            ToolCapability.WRITE,
        ):
            return _allow(f"workspace_write 模式：放行 {capability.value} 能力工具 {tool_name}")
        if capability is ToolCapability.READ:  # read_only / prompt 下的只读工具
            return _allow(f"{self._mode.value} 模式：放行只读工具 {tool_name}")
        if self._mode is PermissionMode.READ_ONLY:
            return _deny(f"read_only 模式：拒绝 {capability.value} 能力工具 {tool_name} 的调用")
        # workspace_write 的 EXECUTE / prompt 的 WRITE+EXECUTE → 逐次审批
        reason = f"{self._mode.value} 模式：{capability.value} 能力工具 {tool_name} 需要用户逐次确认"
        if bash_result is not None and bash_result.risk is BashRisk.SUSPICIOUS:
            reason += f"（可疑命令：{'；'.join(bash_result.reasons)}）"
        return _ask(reason)


#: 工具名 → 需要校验的路径参数列表 ``((参数名, 生效条件参数名), ...)``。
#:
#: - ``参数名``: 工具入参里的路径字段；缺失 / 非字符串 / 空 → 跳过该字段。
#: - ``生效条件参数名``: 该字段仅在同名入参为真值时才参与校验（``None``
#:   = 总是校验）。用于区分同一工具的读写两种形态（``office_analyze``
#:   默认只读，只有 ``write_report=true`` 才落盘）。
#:
#: 语义：命中路径落在会话工作区内 → 放行；命中项目 ``allowed_paths``
#: 白名单 → 放行；其余 → ``ask``（用户逐次确认）。
#:
#: 读工具不在此表内 —— 读取任意路径与 ``read_file`` 对齐，不做工作区
#: 边界检查（2026-11-02 工作区外文件访问放宽）。
#:
#: 模板 / PDF 填充类工具额外纳入 ``file_path``：它们的临时产物落在源
#: 文件同目录（``fill_word_template`` 写 ``<stem>.fill-*.docx``、
#: ``fill_pdf_form`` 同理），源目录本身就是写入边界。
_BOUNDARY_SPECS: Dict[str, Tuple[Tuple[str, Optional[str]], ...]] = {
    "office_create": (("output_dir", None),),
    "office_update": (("file_path", None),),
    "office_delete": (("file_path", None),),
    "office_repair_word": (("file_path", None),),
    "office_refresh_toc": (("file_path", None),),
    "office_fill_word_template": (("file_path", None), ("output_path", None)),
    "office_refill_word_template": (("file_path", None), ("output_path", None)),
    "office_convert_word": (("file_path", None),),
    "office_fill_ppt_template": (("file_path", None),),
    # generate_pdf 的 file_path 是 output_path 的别名（LLM 偶尔叫错名），
    # 两个字段都纳入校验，避免用别名绕过边界检查。
    "office_generate_pdf": (("output_path", None), ("file_path", None)),
    "office_fill_pdf_form": (("file_path", None), ("output_path", None)),
    "office_analyze": (("file_path", "write_report"),),
    # 以下工具的产物默认落在源文件同目录（<stem>-fixed.docx / diff.tex /
    # <stem>.pdf），只校验输入路径会漏掉同目录写入，故一并纳入。
    "office_compile_latex": (("file_path", None),),
    "office_latexdiff": (("original_path", None), ("revised_path", None)),
    "office_fix_word": (("file_path", None),),
    "office_revise_word": (("file_path", None),),
    "office_render_audit": (("file_path", None),),
    "office_apply_word_style": (("file_path", None),),
    "office_fill_latex_template": (("template_path", None),),
    "office_extract_latex_project": (("zip_path", None),),
    # 软著 generate 落盘 <workspace>/soft_copyright/：扫描目录与输出目录都
    # 是写入/读取边界（output_dir 相对路径按原样交给后续判定）。
    "software_copyright_generate": (("workspace_path", None), ("output_dir", None)),
}


def _boundary_targets(
    tool_name: str, args: Dict[str, Any]
) -> Tuple[str, ...]:
    """按 ``_BOUNDARY_SPECS`` 取出本次调用需要做边界校验的路径串。

    生效条件不满足 / 参数缺失 / 非字符串 / 空串 → 该字段跳过。返回的
    路径保持调用方原样（相对路径也照原样返回，交给后续
    ``_is_safe_path`` / 白名单判定处理）。
    """
    specs = _BOUNDARY_SPECS.get(tool_name)
    if not specs:
        return ()
    targets: List[str] = []
    for arg_key, condition_arg in specs:
        if condition_arg is not None and not args.get(condition_arg):
            continue
        target = args.get(arg_key)
        if not isinstance(target, str) or not target.strip():
            continue
        targets.append(target)
    return tuple(targets)


def make_office_path_boundary(
    boundary_resolver: Optional[Callable[[], Optional[str]]] = None,
) -> Callable[[str, Dict[str, Any]], Optional[PermissionDecision]]:
    """构造 office 写类工具的 path-boundary 校验器。

    ``boundary_resolver`` 每次调用返回当前会话 workspace_root（``None`` 表示
    未绑定 → 不检查边界，与 write_file 未绑定语义一致）。返回的校验器仅对
    ``_BOUNDARY_SPECS`` 里登记的写类工具生效：

    - 路径落在 workspace 内 → ``None``（放行）；
    - 路径落在 workspace 外且命中项目 ``allowed_paths`` 白名单 → ``None``；
    - 其余 → ``ask``（写工作区外需用户确认）。

    ``boundary_resolver`` 抛异常（DB 故障等）时 **fail-closed**：升级为 ask，
    绝不因无法解析边界而静默放行越界写入。
    """

    def _validator(tool_name: str, args: Dict[str, Any]) -> Optional[PermissionDecision]:
        if tool_name not in _BOUNDARY_SPECS:
            return None
        if boundary_resolver is None:
            return None
        try:
            root = boundary_resolver()
        except Exception:  # noqa: BLE001 — 解析失败必须 fail-closed（升级审批）
            return _ask(f"{tool_name} 无法解析会话工作区边界，需人工审批")
        if not root:
            return None
        for target in _boundary_targets(tool_name, args):
            # 工作区内 → 放行。
            if _is_safe_path(target, root):
                continue
            # 项目 allowed_paths 白名单 → 放行（不经审批）。
            if _is_path_in_allowed_paths(target):
                continue
            return _ask(f"{tool_name} 读写工作区外的路径 {target}，需要用户确认")
        return None

    return _validator


def _is_path_in_allowed_paths(target: str) -> bool:
    """``target`` 命中当前 session 的 allowed_paths 白名单 → True。

    无活动 ToolExecutionContext / 查询失败 → False（fail-closed，让调用方
    继续走审批流）。惰性导入避免顶层 import 环。
    """
    if not isinstance(target, str) or not target.strip():
        return False
    try:
        from backend.tools.base import BaseTool
    except Exception:  # noqa: BLE001
        return False
    return BaseTool._is_path_allowed(target)


def boundary_paths_for_call(
    tool_name: str, args: Dict[str, Any]
) -> Tuple[str, ...]:
    """提取一次工具调用中应被用户批准的路径集合（供 agent 注入 approved-paths 作用域）。

    用于审批通过后的 ContextVar 写入：用户批准了某次调用，把提取到的路径
    作为 ``set_approved_paths`` 的输入，使工具层的 ``_enforce_workspace`` 在
    这些路径上放行。

    除路径本身外，还纳入其**父目录**：填充类工具的临时产物与分析报告都
    落在源文件同目录（如 ``<stem>.fill-*.docx`` / ``<stem>-analysis.xlsx``），
    只批准文件本身会漏掉这些同目录写入。

    返回空元组表示无需注入（工具不在边界表 / 路径缺失 / 非绝对路径）。
    落在工作区内的路径也会一并返回——它们本就被放行，注入无副作用。
    """
    paths: List[str] = []
    for target in _boundary_targets(tool_name, args):
        paths.append(target)
        try:
            candidate = Path(target).expanduser()
        except Exception:  # noqa: BLE001 — 路径不可解析就只登记原串
            continue
        if not candidate.is_absolute():
            continue
        parent = str(candidate.parent)
        if parent not in paths:
            paths.append(parent)
    return tuple(paths)


def enter_approved_paths(
    tool_name: str, args: Dict[str, Any], granted: bool
) -> Optional[Token]:
    """用户批准后把本次调用的路径写入 approved-paths 作用域。

    ``granted`` 为 False（未走审批闸口 / 用户拒绝）时返回 ``None``，不放行
    任何路径。返回的 ``Token`` 必须交回 :func:`exit_approved_paths` 清理，
    否则作用域会泄漏到后续工具调用。
    """
    if not granted:
        return None
    approved = boundary_paths_for_call(tool_name, args)
    return set_approved_paths(approved) if approved else None


def exit_approved_paths(token: Optional[Token]) -> None:
    """清理 :func:`enter_approved_paths` 注入的作用域（token 为 None 时无操作）。"""
    if token is not None:
        reset_approved_paths(token)


# ---------------------------------------------------------------------------
# 从 settings 构造 enforcer（agent 运行起点调用）
# ---------------------------------------------------------------------------

#: settings_repo key：权限模式（默认 workspace_write）
SETTINGS_KEY_MODE = "permission_mode"
#: settings_repo key：规则列表 JSON（默认 "[]"）
SETTINGS_KEY_RULES = "permission_rules"

DEFAULT_PERMISSION_MODE = PermissionMode.WORKSPACE_WRITE


def parse_rules(raw: Any) -> List[PermissionRule]:
    """把 settings 里读出的 JSON 值解析成规则列表。

    非法条目被跳过并记 warning——单条坏规则不应导致整个权限系统失效。
    非 list 的顶层值整体回退为空列表。
    """
    if not isinstance(raw, list):
        if raw not in (None, ""):
            logger.warning("permission_rules 不是 JSON list，已回退为空规则: %r", raw)
        return []
    rules: List[PermissionRule] = []
    for item in raw:
        if not isinstance(item, dict):
            logger.warning("permission_rules 含非对象条目，已跳过: %r", item)
            continue
        try:
            rules.append(PermissionRule.from_dict(item))
        except ValueError as exc:
            logger.warning("permission_rules 条目非法，已跳过: %s", exc)
    return rules


def load_enforcer_from_settings(
    repo: Optional[Any] = None,
    path_boundary_validator: Optional[Callable] = None,
) -> PermissionEnforcer:
    """从 settings_repo 读取模式 + 规则，构造 enforcer（注入 bash 校验器）。

    Args:
        repo: 可注入的 ``SettingsRepository``（测试用）；``None`` 时新建。
        path_boundary_validator: 透传给 ``PermissionEnforcer`` 的边界校验回调。

    任何读取 / 解析失败都降级为默认 enforcer（workspace_write + 无规则），
    并记 warning——权限系统失效时 fail-safe 比 fail-open 好，但也不能让
    agent 整个跑不起来。
    """
    from backend.data.settings_repo import SettingsRepository

    repo = repo if repo is not None else SettingsRepository()

    mode = DEFAULT_PERMISSION_MODE
    rules: List[PermissionRule] = []
    try:
        raw_mode = repo.get(SETTINGS_KEY_MODE)
        if raw_mode:
            try:
                mode = PermissionMode(raw_mode)
            except ValueError:
                logger.warning(
                    "未知 permission_mode=%r，回退 %s", raw_mode, DEFAULT_PERMISSION_MODE.value
                )
        rules = parse_rules(repo.get_json(SETTINGS_KEY_RULES))
    except Exception as exc:  # noqa: BLE001 — DB 故障不应阻塞 agent 启动
        logger.warning("读取权限设置失败，回退默认 enforcer: %s", exc)
        mode = DEFAULT_PERMISSION_MODE
        rules = []

    return PermissionEnforcer(
        mode=mode,
        rules=rules,
        bash_validator=validate_bash,
        path_boundary_validator=path_boundary_validator,
    )


__all__ = [
    "PermissionMode",
    "ToolCapability",
    "PermissionDecision",
    "PermissionRule",
    "PermissionEnforcer",
    "TOOL_CAPABILITIES",
    "SELF_MODIFY_TOOLS",
    "DEFAULT_TOOL_CAPABILITY",
    "SETTINGS_KEY_MODE",
    "SETTINGS_KEY_RULES",
    "DEFAULT_PERMISSION_MODE",
    "classify_tool",
    "parse_rules",
    "remember_session_rule",
    "session_rules_for",
    "forget_session_rule",
    "clear_session_rules",
    "make_office_path_boundary",
    "boundary_paths_for_call",
    "enter_approved_paths",
    "exit_approved_paths",
    "load_enforcer_from_settings",
]
