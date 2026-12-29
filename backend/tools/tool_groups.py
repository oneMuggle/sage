"""重型工具组延迟加载（2026-12-25 M10）。

背景：默认注册表 139 个工具 ≈ 35.6k schema tokens/请求，其中 ``office_*``
（44 个，~15.2k）与 ``design_*``（6 个，~1.1k）两个重工具组占 46%，而普通
会话通常用不到。本模块把它们默认延迟加载：

- ``install_default_bundles`` 按 :data:`TOOL_GROUPS` 把组内 bundle 从 eager
  安装列表剔除，并把 :class:`DeferredToolGroupManager` 挂到
  ``registry.deferred_tool_groups``（可按组幂等补装，装进同一注册表，
  下一步迭代起对 LLM 可见——run_loop 每迭代重新拉 schema）；
- 模型经 ``load_tool_group`` 元工具显式加载（见 ``tool_group_tool.py``）；
- 确定性信号自动激活（避免模型「看不到工具」）：
  - 会话级持久化清单（``sessions.metadata.tool_groups``）——跨轮重放；
  - 技能自动激活的 ``allowed-tools`` / 专家 profile 白名单反查
    （:func:`groups_for_tool_names`）；
  - ``@office`` 文档授权（``office_doc_scope`` 非空 → office）；
  - 用户消息关键词（:func:`groups_for_text`，保守匹配）。
- 开关：``SAGE_DEFERRED_TOOL_GROUPS``（逗号列表；``none``/空 = 关闭延迟，
  回到全量 eager 行为；未设置 = 默认 :data:`DEFAULT_DEFERRED_GROUPS`）。

对标：openclaw/opencode per-agent toolset、claude-code deferred tools /
tool search、hermes enabled_toolsets。
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: env 覆盖：逗号分隔组名；none/空 = 关闭延迟加载
ENV_DEFERRED_GROUPS = "SAGE_DEFERRED_TOOL_GROUPS"
#: 会话级持久化键（sessions.metadata JSON）
SESSION_META_KEY = "tool_groups"
#: 默认延迟组（2026-12-27 P1-2 扩容：office 13.6k + design 1.1k + browser 2.3k
#: + multimodal/schedule/sage_config/literature_research/document_parse/
#: self_status/worklog ≈ 4.4k → eager 工具面 30k → ~8.6k tokens；对标
#: hermes deferral，`SAGE_DEFERRED_TOOL_GROUPS=none` 一键回全量）
DEFAULT_DEFERRED_GROUPS: Tuple[str, ...] = (
    "office",
    "design",
    "browser",
    "multimodal",
    "schedule",
    "sage_config",
    "literature_research",
    "document_parse",
    "self_status",
    "worklog",
)


@dataclass(frozen=True)
class ToolGroup:
    """一个可延迟加载的工具组。"""

    name: str
    bundles: Tuple[str, ...]
    description: str
    #: 工具名前缀（groups_for_tool_names 反查，技能 allowed-tools / profile 白名单）
    tool_prefixes: Tuple[str, ...] = ()
    #: 用户消息关键词正则（已 lower，保守匹配；空 = 不参与文本匹配）
    keyword_pattern: str = ""
    #: 前缀不可表达时的精确工具名（P1-2：multimodal/schedule/... 各组混名工具）
    tool_names: Tuple[str, ...] = ()


TOOL_GROUPS: Dict[str, ToolGroup] = {
    "office": ToolGroup(
        name="office",
        bundles=(
            "office_core",
            "office_pdf",
            "office_template",
            "office_analysis",
            "office_journal",
            "office_quality",
        ),
        description=(
            "Word/Excel/PPT/PDF 文档读写、生成、模板填充、校对与修复（office_* 44 个工具）"
        ),
        tool_prefixes=("office_",),
        keyword_pattern=(
            r"\.(?:docx|xlsx|pptx|pdf)\b"
            r"|\b(?:word|excel|powerpoint|pptx|docx|xlsx|pdf)\b"
            r"|幻灯片|演示文稿|office_(?:create|update|read|list|lint|analyze|convert)"
        ),
    ),
    "design": ToolGroup(
        name="design",
        bundles=("design",),
        description="HTML 幻灯片 deck / 原型页面生成、迭代与导出（design_* 6 个工具）",
        tool_prefixes=("design_",),
        keyword_pattern=(
            r"design_(?:generate|deck|prototype|iterate|export)"
            r"|网页版幻灯片|html\s*幻灯片|landing\s*page|原型设计"
        ),
    ),
    "browser": ToolGroup(
        name="browser",
        bundles=("browser",),
        description="内置浏览器导航/快照/交互/截图/登录态（browser_* 12 个工具）",
        tool_prefixes=("browser_",),
        keyword_pattern=(
            r"browser_|浏览器|截图|网页|网站|打开.{0,6}链接|访问.{0,6}(?:页面|站点)"
        ),
    ),
    "multimodal": ToolGroup(
        name="multimodal",
        bundles=("multimodal",),
        description="语音合成/识别、图片生成、OCR 图片文字识别（4 个工具）",
        tool_names=("text_to_speech", "speech_to_text", "generate_image", "ocr_image"),
        keyword_pattern=(
            r"语音|朗读|配音|语音识别|转文字|生成.{0,4}图片|画一张|画图|绘图"
            r"|(?<![A-Za-z0-9_])ocr(?![A-Za-z0-9_])|文字识别|图片.*文字|识图"
        ),
    ),
    "schedule": ToolGroup(
        name="schedule",
        bundles=("schedule",),
        description="定时任务（每天/每周/定时提醒）与定时唤醒会话（4 个工具）",
        tool_prefixes=("schedule_",),
        tool_names=("list_scheduled_tasks", "cancel_scheduled_task", "wake_session_at"),
        keyword_pattern=(
            r"计划任务|cron"
            r"|(?<![A-Za-z0-9_])(?:schedule_task|wake_session_at)(?![A-Za-z0-9_])"
            r"|提醒我|定时(?:任务|提醒|执行|备份|运行|发送)"
            r"|每天[^。\n]{0,8}(?:提醒|定时)|每周[^。\n]{0,8}(?:提醒|定时)"
        ),
    ),
    "sage_config": ToolGroup(
        name="sage_config",
        bundles=("sage_config",),
        description="读取/修改/诊断 sage 自身配置（3 个工具）",
        tool_names=("read_sage_config", "update_sage_config", "diagnose_sage_config"),
        keyword_pattern=(
            r"(?<![A-Za-z0-9_])sage_config(?![A-Za-z0-9_])"
            r"|(?<![A-Za-z0-9_])(?:update|read|diagnose)_sage_config(?![A-Za-z0-9_])"
            r"|修改.{0,8}sage.{0,4}配置|诊断.{0,8}sage.{0,4}配置"
        ),
    ),
    "literature_research": ToolGroup(
        name="literature_research",
        bundles=("literature", "research_pipeline"),
        description="文献调研流水线与科研流水线（2 个工具）",
        tool_names=("literature_pipeline", "research_pipeline"),
        keyword_pattern=(
            r"(?<![A-Za-z0-9_])(?:literature|research)_pipeline(?![A-Za-z0-9_])"
            r"|科研流水线|文献流水线"
        ),
    ),
    "document_parse": ToolGroup(
        name="document_parse",
        bundles=("document_parse", "file_summary"),
        description="文档解析与文件摘要（2 个工具）",
        tool_names=("parse_document", "file_summary"),
        keyword_pattern=(
            r"(?<![A-Za-z0-9_])(?:parse_document|file_summary)(?![A-Za-z0-9_])"
            r"|解析(?:这个)?文档|文档摘要|文件摘要"
        ),
    ),
    "self_status": ToolGroup(
        name="self_status",
        bundles=("self_status",),
        description="sage 自检/诊断/用量（3 个工具）",
        tool_names=("sage_self_status", "sage_doctor", "sage_usage"),
        keyword_pattern=(
            r"(?<![A-Za-z0-9_])(?:sage_self_status|sage_doctor|sage_usage)(?![A-Za-z0-9_])"
            r"|(?:运行|执行|做|跑).{0,4}(?:自检|健康检查)"
        ),
    ),
    "worklog": ToolGroup(
        name="worklog",
        bundles=("worklog",),
        description="工作日志记录与查询（2 个工具）",
        tool_names=("add_worklog", "list_worklogs"),
        keyword_pattern=r"(?<![A-Za-z0-9_])worklog(?![A-Za-z0-9_])|工作日志|记录工作",
    ),
}


def resolve_deferred_groups() -> Tuple[str, ...]:
    """解析生效的延迟组：env 覆盖 > 默认；未知组名 warning 并忽略。"""
    raw = os.environ.get(ENV_DEFERRED_GROUPS)
    if raw is None:
        return DEFAULT_DEFERRED_GROUPS
    lowered = raw.strip().lower()
    if lowered in ("", "none", "off", "0", "false"):
        return ()
    groups: List[str] = []
    for part in raw.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name not in TOOL_GROUPS:
            logger.warning(
                "%s 含未知工具组 %r（可选：%s），已忽略",
                ENV_DEFERRED_GROUPS,
                name,
                "、".join(TOOL_GROUPS),
            )
            continue
        if name not in groups:
            groups.append(name)
    return tuple(groups)


def groups_for_tool_names(names: Iterable[str]) -> Tuple[str, ...]:
    """按工具名前缀/精确名反查应激活的组（技能 allowed-tools / profile 白名单）。"""
    result: List[str] = []
    for raw in names or ():
        name = str(raw or "")
        for group in TOOL_GROUPS.values():
            if group.name in result:
                continue
            if any(name.startswith(prefix) for prefix in group.tool_prefixes) or (
                name in group.tool_names
            ):
                result.append(group.name)
    return tuple(result)


def groups_for_text(text: str) -> Tuple[str, ...]:
    """用户消息关键词 → 应激活的组（保守匹配，宁可少激活也不误激活噪声）。"""
    if not text:
        return ()
    lowered = str(text).lower()
    result: List[str] = []
    for group in TOOL_GROUPS.values():
        if not group.keyword_pattern:
            continue
        try:
            if re.search(group.keyword_pattern, lowered):
                result.append(group.name)
        except re.error:  # noqa: PERF203 — 防御非法正则，不影响其它组
            logger.debug("tool_groups: 组 %s 关键词正则非法", group.name)
    return tuple(result)


@dataclass
class DeferredToolGroupManager:
    """挂在 ``registry.deferred_tool_groups`` 的延迟组管理器。

    由 ``install_default_bundles`` 构造：持有安装上下文（同一 policy /
    network_policy / 服务 getter）与「组 → bundle 对象」映射；``load`` 幂等
    地把组内 bundle 补装进同一注册表。
    """

    registry: Any
    ctx: Any
    bundles_by_group: Dict[str, Tuple[Any, ...]]
    _loaded: List[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def available_groups(self) -> Tuple[str, ...]:
        return tuple(g for g, bundles in self.bundles_by_group.items() if bundles)

    def loaded_groups(self) -> Tuple[str, ...]:
        with self._lock:
            return tuple(self._loaded)

    def has_deferred(self) -> bool:
        return bool(self.available_groups())

    def load(self, group: str) -> Tuple[List[str], str]:
        """按组加载（幂等）；返回 ``(新注册工具名, status)``。

        status ∈ ``loaded`` / ``already_loaded`` / ``failed`` / ``unknown``。
        """
        from backend.application.kernel.tool_install import install_bundles

        name = str(group or "").strip().lower()
        bundles = self.bundles_by_group.get(name) or ()
        if not bundles:
            return [], "unknown"
        with self._lock:
            if name in self._loaded:
                return [], "already_loaded"
            report = install_bundles(self.ctx, bundles, strict=False)
            installed = list(report.installed)
            if report.failed and not installed:
                logger.warning("延迟工具组 %s 安装失败: %s", name, report.failed)
                return [], "failed"
            self._loaded.append(name)
            logger.info(
                "延迟工具组已加载: group=%s 工具数=%d installed=%s",
                name,
                len(installed),
                installed,
            )
            return installed, "loaded"


def get_deferred_group_manager(registry: Any) -> Optional[DeferredToolGroupManager]:
    """取注册表上的延迟组管理器；未启用 → None。"""
    mgr = getattr(registry, "deferred_tool_groups", None)
    return mgr if isinstance(mgr, DeferredToolGroupManager) else None


def ensure_group_loaded_for_tool(registry: Any, tool_name: str) -> bool:
    """确保目标延迟组工具可用：缺失时按需补装，返回**调用结束时该工具是否可解析**。

    RPC（execute_code）等绕过 chat 层激活信号的路径使用（2026-12-28 P2-1）：
    - 已在注册表 → True（无需补装）；
    - 非内置工具名 → False（不触发整组加载，review H2）；
    - 属默认延迟组且组可加载 → 补装 + 记入会话持久化（review M3，跨轮重放）；
      返回值以补装后注册表实查为准（并发下另一线程已装好也返回 True，review H1）。
    fail-open：任何异常返回 False。
    """
    try:
        if not tool_name:
            return False
        if registry.get(tool_name) is not None:
            return True
        from backend.domain.tool_names import ALL_BUILTIN_TOOL_NAMES

        if tool_name not in set(ALL_BUILTIN_TOOL_NAMES):
            return False
        mgr = get_deferred_group_manager(registry)
        if mgr is None:
            return False
        for group in groups_for_tool_names([tool_name]):
            if group not in mgr.available_groups():
                continue
            _, status = mgr.load(group)
            if status == "loaded":
                _record_loaded_group_for_current_session(group)
        return registry.get(tool_name) is not None
    except Exception:  # noqa: BLE001 — 兜底补装失败按未加载处理
        logger.debug("tool_groups: 按需补装失败", exc_info=True)
        return False


def _record_loaded_group_for_current_session(group: str) -> None:
    """按需补装的组记入当前会话元数据（与 load_tool_group 语义一致，review M3）。"""
    try:
        from backend.tools.context import current_tool_context

        ctx = current_tool_context()
        session_id = getattr(ctx, "session_id", None) if ctx is not None else None
        if session_id:
            record_session_group(session_id, group)
    except Exception:  # noqa: BLE001 — 持久化失败不影响本次补装
        logger.debug("tool_groups: 按需补装持久化失败", exc_info=True)


# --- 会话级持久化（sessions.metadata.tool_groups） --------------------------

# 读-改-写在 _SQLITE_LOCK + BEGIN IMMEDIATE 写事务内完成（2026-12-28 P4-T3）：
# SQLite 写锁在 SELECT 之前取得并持有到 commit，多进程/多 worker 并发写同一
# 会话时后到者必读到先到者已提交结果，不再互相覆盖丢组（§258 留下的多进程
# 尾巴；线程锁 _SESSION_GROUPS_LOCK 已由事务 + _SQLITE_LOCK 取代）。


def _parse_session_meta_row(row: Any) -> Optional[Dict[str, Any]]:
    """``row.metadata`` → dict；``None`` 表示解析失败（调用方不得回写覆盖）。"""
    raw = getattr(row, "metadata", None)
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _read_session_meta(session_id: Optional[str]) -> Dict[str, Any]:
    if not session_id:
        return {}
    try:
        from backend.data.session_repo import SessionRepository

        row = SessionRepository().get(str(session_id))
    except Exception:  # noqa: BLE001 — 持久化是增强，读失败按空处理
        logger.debug("tool_groups: 会话元数据读取失败", exc_info=True)
        return {}
    if row is None:
        return {}
    return _parse_session_meta_row(row) or {}


def get_session_groups(session_id: Optional[str]) -> Tuple[str, ...]:
    """会话持久化的已激活延迟组（非法值过滤；fail-open 返回空）。"""
    meta = _read_session_meta(session_id)
    groups = meta.get(SESSION_META_KEY)
    if not isinstance(groups, list):
        return ()
    return tuple(str(g) for g in groups if str(g) in TOOL_GROUPS)


def record_session_groups(session_id: Optional[str], groups: Iterable[str]) -> None:
    """把（新）激活组并入会话元数据（去重保序；fail-open，失败不上抛）。

    读-改-写在同一 ``BEGIN IMMEDIATE`` 事务内完成（2026-12-28 P4-T3，多进程
    安全）：连接正处于其它事务中（in_transaction）时跳过本次持久化，不嵌套。
    """
    if not session_id:
        return
    additions = [str(g) for g in groups if str(g) in TOOL_GROUPS]
    if not additions:
        return
    try:
        from backend.data.database import _SQLITE_LOCK, get_database
        from backend.data.session_repo import SessionRepository

        with _SQLITE_LOCK:
            conn = get_database().get_connection()
            if getattr(conn, "in_transaction", False):
                logger.debug("tool_groups: 连接在事务中，跳过会话组持久化")
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                repo = SessionRepository()
                row = repo.get(str(session_id))
                if row is None:
                    conn.rollback()
                    return
                meta = _parse_session_meta_row(row)
                if meta is None:
                    conn.rollback()
                    return  # 解析失败不回写：避免整列覆盖清空既有元数据（review M5）
                current = [
                    str(g)
                    for g in (meta.get(SESSION_META_KEY) or [])
                    if str(g) in TOOL_GROUPS
                ]
                merged = list(current)
                for g in additions:
                    if g not in merged:
                        merged.append(g)
                if merged == current:
                    conn.rollback()
                    return
                meta[SESSION_META_KEY] = merged
                repo.update(
                    str(session_id), metadata=json.dumps(meta, ensure_ascii=False)
                )
                conn.commit()  # repo.update 已 commit 时为 no-op（兜底闭合事务）
            except BaseException:
                conn.rollback()
                raise
    except Exception:  # noqa: BLE001 — 持久化失败仅丢跨轮重放，不阻断工具加载
        logger.debug("tool_groups: 会话元数据写入失败", exc_info=True)


def record_session_group(session_id: Optional[str], group: str) -> None:
    """单个组激活的持久化快捷入口。"""
    record_session_groups(session_id, [group])


# --- 激活消费端 -------------------------------------------------------------


def activate_groups_for_tool_names(registry: Any, names: Iterable[str]) -> List[str]:
    """技能 allowed-tools / profile 白名单 → 激活对应延迟组（返回新激活组）。"""
    mgr = get_deferred_group_manager(registry)
    if mgr is None:
        return []
    activated: List[str] = []
    for group in groups_for_tool_names(names or ()):
        if group not in mgr.available_groups():
            continue
        _, status = mgr.load(group)
        if status == "loaded":
            activated.append(group)
    return activated


def activate_groups_for_text(registry: Any, text: str) -> List[str]:
    """用户消息关键词 → 激活对应延迟组（返回新激活组）。"""
    mgr = get_deferred_group_manager(registry)
    if mgr is None:
        return []
    activated: List[str] = []
    for group in groups_for_text(text or ""):
        if group not in mgr.available_groups():
            continue
        _, status = mgr.load(group)
        if status == "loaded":
            activated.append(group)
    return activated


def activate_chat_deferred_groups(
    registry: Any,
    session_id: Optional[str] = None,
    *,
    text: str = "",
    tool_names: Iterable[str] = (),
    office_scope: bool = False,
) -> List[str]:
    """chat 装配层统一入口：按全部确定性信号激活延迟组并持久化。

    候选顺序：会话持久化组 → tool_names 反查（profile/技能）→ office_scope →
    用户消息关键词。仅「本轮真正新激活」的组写入会话元数据。fail-open。
    """
    mgr = get_deferred_group_manager(registry)
    if mgr is None:
        return []
    candidates: List[str] = []

    def _add(group: str) -> None:
        if group in TOOL_GROUPS and group not in candidates:
            candidates.append(group)

    try:
        for group in get_session_groups(session_id):
            _add(group)
        for group in groups_for_tool_names(tool_names or ()):
            _add(group)
        if office_scope:
            _add("office")
        for group in groups_for_text(text or ""):
            _add(group)
    except Exception:  # noqa: BLE001 — 信号收集失败按无信号处理
        logger.debug("tool_groups: 候选组收集失败", exc_info=True)

    activated: List[str] = []
    for group in candidates:
        if group not in mgr.available_groups():
            continue
        _, status = mgr.load(group)
        if status == "loaded":
            activated.append(group)
    if activated:
        record_session_groups(session_id, activated)
    return activated


__all__ = [
    "DEFAULT_DEFERRED_GROUPS",
    "ENV_DEFERRED_GROUPS",
    "SESSION_META_KEY",
    "TOOL_GROUPS",
    "DeferredToolGroupManager",
    "ToolGroup",
    "activate_chat_deferred_groups",
    "activate_groups_for_text",
    "activate_groups_for_tool_names",
    "ensure_group_loaded_for_tool",
    "get_deferred_group_manager",
    "get_session_groups",
    "groups_for_text",
    "groups_for_tool_names",
    "record_session_group",
    "record_session_groups",
    "resolve_deferred_groups",
]
