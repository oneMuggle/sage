"""工具审批闸口（M1 工具安全加固）。

当 ``PermissionEnforcer`` 判定某次工具调用 ``needs_approval`` 时，agent 循环
通过本模块挂起执行：

1. agent 侧调用 ``ApprovalGate.request(req, timeout)`` —— 注册一个 Future 并
   await（agent 流在 await 之前先 yield permission_request 事件给前端）。
2. 前端收到事件渲染对话框，用户点击后 POST /api/v1/permissions/{id}/answer。
3. 路由调用 ``ApprovalGate.answer(request_id, approved, remember)`` 解析 Future，
   agent 循环被唤醒继续执行或拒绝。
4. 超时未应答 → ``ApprovalAnswer(False, False, "timeout")``（fail-closed）。

单例装配遵循 ``backend.services.scheduler`` 的模式：``init_permission_gate()``
在 ``main.py`` lifespan 中调用一次，``get_permission_gate()`` 供路由 / agent
取用；未初始化时返回 ``None``，调用方按 default-deny 处理。

并发模型：sage 后端单事件循环，gate 的 dict 操作均在循环线程内，无需加锁。
``answer()`` 可能从路由 handler（同循环）调用，``request()`` 在 agent task 内
await——Future 跨 task 解析是 asyncio 的常规用法。
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: 单个参数值的最大展示长度（超出截断）
ARG_VALUE_MAX_CHARS = 500

#: args_summary 整体最大字符数（超出尾部截断，防撑爆流事件）
ARG_SUMMARY_MAX_CHARS = 4000

#: 命中即脱敏的参数名模式（键名包含这些词的值一律替换为 ***）
_SECRET_KEY_RE = re.compile(r"(key|token|password|secret|credential|auth)", re.IGNORECASE)

#: 未指定超时时的默认等待秒数（5 分钟，与 claw-code 审批超时一致）
DEFAULT_APPROVAL_TIMEOUT_S = 300.0

#: P2-U：审批租约等待中的可投递性轮询间隔（流结束/取消后 ≤该间隔 fail-closed）。
LEASE_WATCH_INTERVAL_S = 0.5

# ==================== U15: 写类工具审批 diff 预览 ====================

#: diff 预览整体最大字符数（超出尾部截断，防撑爆流事件）
DIFF_PREVIEW_MAX_CHARS = 8000

#: 预览读取源文件的字节上限（超大文件只 diff 可见前缀）
_DIFF_READ_MAX_BYTES = 262144

#: 生成 diff 预览的写类工具集合
_DIFF_PREVIEW_TOOLS = frozenset({"write_file", "edit_file", "apply_patch"})


#: 脱敏递归深度上限——防自引用结构（``d["self"] = d``）导致无限递归；
#: 超限的嵌套子树整体替换为占位字符串，同时切断环路。
MAX_SCRUB_DEPTH = 5


#: 从工具参数中提取目标路径的候选键名（按优先级排序）
_TARGET_PATH_KEYS: Tuple[str, ...] = ("path", "file_path", "target_path", "directory", "file")


def extract_target_path(args: Optional[Dict[str, Any]]) -> Optional[str]:
    """从工具参数中提取目标路径（用于前端"项目级允许"按钮）。

    依次检查常见路径键名，返回第一个非空字符串值。
    路径必须为绝对路径或含 ``/`` 的相对路径，否则返回 None。
    """
    if not isinstance(args, dict):
        return None
    for key in _TARGET_PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            candidate = value.strip()
            # 只接受绝对路径或含目录分隔符的相对路径（避免纯文件名误命中）
            if candidate.startswith("/") or "/" in candidate or "\\" in candidate:
                return candidate
    return None


def _scrub_value(value: Any, depth: int) -> Any:
    """递归脱敏：任意深度的 dict/list 里键名命中秘密模式的值 → ``"***"``。

    只处理容器结构（dict/list/tuple）；其它叶子值原样返回，由调用方
    统一字符串化 + 截断。深度超过 ``MAX_SCRUB_DEPTH`` 的容器整体替换为
    占位字符串——现实中的工具参数嵌套不会这么深，而这一封顶让循环
    引用结构不可能撑爆递归。
    """
    if isinstance(value, dict):
        if depth > MAX_SCRUB_DEPTH:
            return "…(超过嵌套深度上限)"
        scrubbed: Dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _SECRET_KEY_RE.search(key_str):
                scrubbed[key_str] = "***"
            else:
                scrubbed[key_str] = _scrub_value(item, depth + 1)
        return scrubbed
    if isinstance(value, (list, tuple)):  # noqa: UP038 — py3.8 不支持 X | Y isinstance
        if depth > MAX_SCRUB_DEPTH:
            return "…(超过嵌套深度上限)"
        return [_scrub_value(item, depth + 1) for item in value]
    return value


def redact_sensitive_args(value: Any) -> Any:
    """结构保留式脱敏：只把敏感键名的值替换为 ``"***"``，其余原样。

    与 :func:`summarize_tool_args` 的区别：后者面向流事件的展示做字符串化
    与截断；落盘场景（子代理 transcript 的 ``tool_call`` 行）需要完整参数
    供过程回放，故单独提供本函数。嵌套递归与循环结构防护复用
    ``_scrub_value`` 的深度封顶（``MAX_SCRUB_DEPTH``）。
    """
    return _scrub_value(value, 1)


def _resolve_preview_path(raw: str, workspace_root: Optional[str]) -> Optional[Path]:
    """把工具参数里的路径解析为可读路径；相对路径挂在 workspace 下。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw)
    if not path.is_absolute() and workspace_root:
        path = Path(workspace_root) / path
    return path


def _read_text_capped(path: Path) -> Optional[str]:
    """读取现文件内容（截到 ``_DIFF_READ_MAX_BYTES``）；不存在/不可读返回 None。"""
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as fh:
            data = fh.read(_DIFF_READ_MAX_BYTES)
        return data.decode("utf-8", errors="replace")
    except OSError:
        return None


def _unified_diff(label: str, before: str, after: str) -> str:
    """单文件 unified diff；无差异返回空串。"""
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile="a/" + label,
            tofile="b/" + label,
        )
    )


def _collect_diff_sections(
    tool_name: str,
    args: Dict[str, Any],
    workspace_root: Optional[str],
) -> List[str]:
    """按工具语义收集各文件的 diff 片段（只读，不落盘）。"""
    sections: List[str] = []

    def _edit_section(raw_path: str, old: str, new: str, replace_all: bool) -> None:
        path = _resolve_preview_path(raw_path, workspace_root)
        if path is None:
            return
        current = _read_text_capped(path)
        if current is None:
            return
        after = current.replace(old, new) if replace_all else current.replace(old, new, 1)
        diff = _unified_diff(raw_path, current, after)
        if diff:
            sections.append(diff)

    if tool_name == "write_file":
        path = _resolve_preview_path(str(args.get("path") or ""), workspace_root)
        content = args.get("content")
        if path is None or not isinstance(content, str):
            return sections
        current = _read_text_capped(path)
        diff = _unified_diff(str(args.get("path")), current or "", content)
        if diff:
            sections.append(diff)
    elif tool_name == "edit_file":
        raw_path = args.get("file_path")
        old, new = args.get("old_string"), args.get("new_string")
        if isinstance(raw_path, str) and isinstance(old, str) and isinstance(new, str):
            _edit_section(raw_path, old, new, False)
    elif tool_name == "apply_patch":
        patches = args.get("patches")
        if isinstance(patches, list):
            for patch in patches:
                if not isinstance(patch, dict):
                    continue
                raw_path = patch.get("file_path")
                old, new = patch.get("old_string"), patch.get("new_string")
                if not isinstance(raw_path, str) or not isinstance(old, str) or not isinstance(new, str):
                    continue
                replace_all = bool(patch.get("replace_all"))
                _edit_section(raw_path, old, new, replace_all)
    return sections


def build_diff_preview(
    tool_name: str,
    args: Optional[Dict[str, Any]],
    workspace_root: Optional[str] = None,
) -> Optional[str]:
    """为写类工具生成将写入内容的 unified diff（U15 审批透明化）。

    - ``write_file``: 现文件（不存在视为空）vs ``args["content"]``
    - ``edit_file``: 现文件 vs ``old_string→new_string`` 替换一次后的结果
    - ``apply_patch``: 逐条 ``{file_path, old_string, new_string, replace_all?}``
      与 edit 同语义，多文件 diff 顺序拼接

    任何一步失败（参数缺失/路径不可读/编码异常）→ ``None``，审批回退展示
    ``args_summary``，绝不阻塞审批流。**本函数只读，不落盘**。
    """
    if not isinstance(args, dict) or tool_name not in _DIFF_PREVIEW_TOOLS:
        return None
    try:
        sections = _collect_diff_sections(tool_name, args, workspace_root)
    except Exception:  # noqa: BLE001 — 预览是尽力而为, 不阻塞审批
        logger.debug("diff 预览生成失败: tool=%s", tool_name, exc_info=True)
        return None
    if not sections:
        return None
    preview = "\n".join(sections)
    if len(preview) > DIFF_PREVIEW_MAX_CHARS:
        preview = preview[:DIFF_PREVIEW_MAX_CHARS] + "\n…(diff 已截断)"
    return preview


def summarize_tool_args(args: Optional[Dict[str, Any]]) -> str:
    """把工具参数压成可展示的 JSON 字符串。

    - 键名匹配 key/token/password/secret/credential/auth 的值 → ``"***"``，
      **递归进入嵌套 dict/list**（深度封顶 ``MAX_SCRUB_DEPTH``）——顶层
      脱敏挡不住 ``{"config": {"api_key": ...}}`` 这类嵌套泄漏。
    - 其余值字符串化后截断到 ``ARG_VALUE_MAX_CHARS``
    - 整体再兜底截断到 ``ARG_SUMMARY_MAX_CHARS``，防止极端参数撑爆流事件
      （上限调高是为让用户能读全中长命令，审批不该靠"猜被截断的部分"）
    """
    if not args:
        return "{}"
    clean: Dict[str, Any] = {}
    for key, value in args.items():
        key_str = str(key)
        if _SECRET_KEY_RE.search(key_str):
            clean[key_str] = "***"
            continue
        scrubbed = _scrub_value(value, 1)
        if isinstance(scrubbed, str):
            text = scrubbed
        else:
            try:
                text = json.dumps(scrubbed, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                text = str(scrubbed)
        if len(text) > ARG_VALUE_MAX_CHARS:
            text = text[:ARG_VALUE_MAX_CHARS] + "…(已截断)"
        clean[key_str] = text
    summary = json.dumps(clean, ensure_ascii=False)
    if len(summary) > ARG_SUMMARY_MAX_CHARS:
        summary = summary[:ARG_SUMMARY_MAX_CHARS] + "…(已截断)"
    return summary


@dataclass(frozen=True)
class ApprovalAnswer:
    """审批应答（不可变）。

    Attributes:
        approved:    用户是否批准。
        remember:    是否把该决定持久化为规则（精确工具名 allow/deny）。
        answered_by: 应答来源——``"gui"`` / ``"timeout"`` / ``"default-deny"``
                     / ``"no_channel"``（P2-U 审批租约：无可投递通道立即
                     fail-closed）/ ``"lease_released"``（P2-U 租约释放撤销）。
        reason:      拒绝时用户附带的文字反馈（对标 ZCode freeText；批准/
                     超时/默认拒绝路径为空串）。agent 拒绝分支把它拼进
                     reason，模型可据此调整方案而非盲目重放。
    """

    approved: bool
    remember: bool
    answered_by: str
    reason: str = ""


@dataclass(frozen=True)
class ApprovalRequest:
    """一次待审批的工具调用（不可变）。

    Attributes:
        request_id:   UUID，前端应答时回传。
        tool_name:    工具名（remember 时作为规则的精确 pattern）。
        args_summary: 已脱敏 + 截断的参数 JSON 字符串。
        risk:         风险等级（bash 校验结果或 "safe"）。
        message:      展示给用户的完整原因（来自 PermissionDecision.reason）。
        created_at:   创建时间（epoch 秒）。
        diff_preview: 写类工具的将写入内容 unified diff（U15）；
                      None = 无法生成（非写类工具 / 读取失败），回退 args_summary。
        plugin_name:  R95 插件工具的权威插件名（来自 bridge 已发布
                      记录）；None = 非插件工具或无法权威反查，
                      前端不提供整插件记住范围。
    """

    request_id: str
    tool_name: str
    args_summary: str
    risk: str
    message: str
    created_at: float
    diff_preview: Optional[str] = None
    target_path: Optional[str] = None
    plugin_name: Optional[str] = None
    #: 2026-12-06：触发审批的工具调用 id（agent 循环传入 tc.id）。
    #: 前端据此把「等待审批」精确挂到对应工具卡上；旧调用方不传时为
    #: None，to_dict 省略该键（向后兼容）。
    tool_call_id: Optional[str] = None
    #: R105：create() 时从 ToolExecutionContext 捕获的会话 id。
    #: 服务端内部字段（不进 to_dict）：应答侧 HTTP 任务没有工具
    #: 执行上下文，「仅本次会话记住」靠它定位会话规则存储；
    #: 捕获不到时为 None，会话记住随之降级为不记住。
    session_id: Optional[str] = None
    #: 2026-12-18：自动收口时间戳（epoch 秒，= created_at + timeout_secs）——
    #: 统一 pending interaction 倒计时用；旧调用方不传时 None，to_dict 省略。
    expires_at: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        """流事件 / REST 响应共用的 JSON 形态。"""
        payload: Dict[str, Any] = {
            "request_id": self.request_id,
            "tool_name": self.tool_name,
            "args_summary": self.args_summary,
            "risk": self.risk,
            "message": self.message,
            "created_at": self.created_at,
        }
        if self.diff_preview:
            payload["diff_preview"] = self.diff_preview
        if self.target_path:
            payload["target_path"] = self.target_path
        if self.plugin_name:
            payload["plugin_name"] = self.plugin_name
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        # 2026-12-18：倒计时截止（仅提供 timeout_secs 时；旧契约不变）
        if self.expires_at is not None:
            payload["expires_at"] = self.expires_at
        return payload

    @classmethod
    def create(
        cls,
        tool_name: str,
        args: Optional[Dict[str, Any]],
        risk: str,
        message: str,
<<<<<<< HEAD
        workspace_root: Optional[str] = None,
        plugin_name: Optional[str] = None,
        tool_call_id: Optional[str] = None,
=======
        workspace_root: str | None = None,
        plugin_name: str | None = None,
        tool_call_id: str | None = None,
>>>>>>> origin/main
        timeout_secs: Optional[float] = None,
    ) -> ApprovalRequest:
        """工厂：生成 UUID + 时间戳 + 脱敏参数摘要 + 写类工具 diff 预览。

        ``timeout_secs``（2026-12-18）：提供时计算 ``expires_at = created_at +
        timeout_secs`` 供前端统一 pending interaction 倒计时（缺省 None 不进
        to_dict，旧契约不变）。
        """
        now = time.time()
        return cls(
            request_id=str(uuid.uuid4()),
            tool_name=tool_name,
            args_summary=summarize_tool_args(args),
            risk=risk,
            message=message,
            created_at=now,
            diff_preview=build_diff_preview(tool_name, args, workspace_root),
            target_path=extract_target_path(args),
            plugin_name=plugin_name or None,
            tool_call_id=tool_call_id or None,
            session_id=_current_session_id(),
            expires_at=(
                now + float(timeout_secs) if timeout_secs is not None else None
            ),
        )


#: C2 (2026-09-09): 审批 run/task 归属解析器 —— 由编排层在启动时经
#: ``set_approval_context_resolver`` 注册（依赖反转）。services 层不得直接
#: import orchestration（六边形 import 契约），故经此回调解耦；未注册时
#: run/task 归属为空（主会话审批本就无编排归属）。
ApprovalContextResolver = Callable[[str], Tuple[Optional[str], Optional[str]]]
_approval_context_resolver: Optional[ApprovalContextResolver] = None


def set_approval_context_resolver(resolver: ApprovalContextResolver) -> None:
    """注册 run/task 归属解析器（backend.main 启动时调用一次）。"""
    global _approval_context_resolver
    _approval_context_resolver = resolver


def _current_session_id() -> Optional[str]:
    """当前工具执行上下文的 chat session id；无上下文返回 None。

    惰性导入 context 模块并全吞异常：会话归因是增强信息
    （审计落库与 R105 会话规则都用它），绝不因上下文读
    取失败阻塞审批流。
    """
    try:
        from backend.tools.context import current_tool_context

        ctx = current_tool_context()
        return ctx.session_id if ctx is not None else None
    except Exception:  # noqa: BLE001 — 上下文缺失降级
        return None


class ApprovalNotifyLease:
    """审批通知租约（P2-U，2026-12-16；对标 hermes ``NotifyLease``）。

    子代理 / 后台任务在派发时取得租约，保证其审批请求始终有可投递通道：

    - ``deliverable()`` 不可投递（父会话 SSE 流已结束 / 被取消）→
      ``ApprovalGate.request`` 立即 fail-closed（``answered_by="no_channel"``），
      不再空挂到 300s 超时；
    - ``release()``（任务结束 / 取消 / 异常）→ 立即以
      ``answered_by="lease_released"`` 拒绝该租约名下挂起请求，避免幽灵等待。

    并发模型与 gate 相同：等待/绑定在单事件循环线程内；``release()`` 可能
    由 FastAPI 线程池的取消路由（``cancel_run`` / ``cancel_task``）调用 ——
    跨线程时经 ``loop.call_soon_threadsafe`` 在循环线程内收口 future，且
    ``active`` 标志立即置 False（``deliverable()`` 立即为假）。
    """

    def __init__(self, key: str, deliverable: Callable[[], bool]) -> None:
        self.key = key
        self._deliverable_cb = deliverable
        self._active = True
        # request_id → Future（由 ApprovalGate.request 绑定/解绑）
        self._pending: Dict[str, asyncio.Future[ApprovalAnswer]] = {}
        # 绑定 future 时捕获的事件循环（跨线程 release 的线程安全桥）。
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def active(self) -> bool:
        return self._active

    def deliverable(self) -> bool:
        """租约存活且通道可投递才为 True（回调异常按不可投递处理）。"""
        if not self._active:
            return False
        try:
            return bool(self._deliverable_cb())
        except Exception:  # noqa: BLE001 — 通道探测失败按不可投递 fail-closed
            return False

    def release(self) -> int:
        """撤销租约并立即拒绝名下挂起请求；返回被撤销的请求数（线程安全）。

        跨线程调用（不在绑定 future 的事件循环线程内）时经
        ``loop.call_soon_threadsafe`` 在循环线程内收口 future，返回当时
        挂起数（尽力而为）；``active`` 标志立即置 False。
        """
        self._active = False
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and running is not loop:
            if loop.is_closed():
                return 0
            try:
                loop.call_soon_threadsafe(self._drain_released)
            except Exception:  # noqa: BLE001 — 循环关闭竞态，尽力而为
                return 0
            return len(self._pending)
        return self._drain_released()

    def _drain_released(self) -> int:
        released = 0
        for future in list(self._pending.values()):
            if not future.done():
                future.set_result(
                    ApprovalAnswer(
                        approved=False,
                        remember=False,
                        answered_by="lease_released",
                    )
                )
                released += 1
        self._pending.clear()
        return released

    def _bind(
        self, request_id: str, future: asyncio.Future[ApprovalAnswer]
    ) -> None:
        # 评审 LOW：先捕获事件循环再判 active/写入 —— 避免跨线程 release 在
        # _loop 尚未捕获时走非循环线程 set_result；写入后二次确认 active，
        # 绑定瞬间被 release 的竞态立即以 lease_released 收口。
        with contextlib.suppress(RuntimeError):
            self._loop = asyncio.get_running_loop()
        if self._active:
            self._pending[request_id] = future
            if not self._active:
                self._pending.pop(request_id, None)
                if not future.done():
                    future.set_result(
                        ApprovalAnswer(
                            approved=False,
                            remember=False,
                            answered_by="lease_released",
                        )
                    )
            return
        # 已撤销租约上的迟到绑定：立即以 lease_released 收口（不挂起）。
        if not future.done():
            future.set_result(
                ApprovalAnswer(
                    approved=False,
                    remember=False,
                    answered_by="lease_released",
                )
            )

    def _unbind(self, request_id: str) -> None:
        self._pending.pop(request_id, None)

    def pending_count(self) -> int:
        return len(self._pending)


class ApprovalGate:
    """挂起 / 解析待审批请求的闸口。"""

    def __init__(self) -> None:
        self._pending: Dict[str, Tuple[ApprovalRequest, asyncio.Future[ApprovalAnswer]]] = {}

    async def request(
        self,
        req: ApprovalRequest,
        timeout: float = DEFAULT_APPROVAL_TIMEOUT_S,
        lease: Optional[ApprovalNotifyLease] = None,
    ) -> ApprovalAnswer:
        """注册 req 并等待应答；超时返回 default-deny。

        调用方（agent 循环）负责在 await 本方法**之前**把 permission_request
        事件推入流，否则前端无从知晓该请求。

        ``lease``（P2-U，2026-12-16）：审批通知租约 —— 不可投递时立即
        fail-closed（no_channel）不再空等；等待中租约释放则由 ``release``
        以 lease_released 收口。
        """
        registered_ms = int(time.time() * 1000)
        if lease is not None and not lease.deliverable():
            answer = ApprovalAnswer(
                approved=False, remember=False, answered_by="no_channel"
            )
            self._record_decision(req, answer, registered_ms)
            return answer
        loop = asyncio.get_running_loop()
        future: asyncio.Future[ApprovalAnswer] = loop.create_future()
        self._pending[req.request_id] = (req, future)
        watcher: Optional[asyncio.Task[None]] = None
        if lease is not None:
            lease._bind(req.request_id, future)  # noqa: SLF001 — 同域协作
            if not future.done():
                # P2-U：等待中轮询可投递性 —— 父流结束/取消（不可投递）时
                # ≤LEASE_WATCH_INTERVAL_S 以 no_channel 收口，不再空挂 300s。
                watcher = asyncio.ensure_future(
                    self._watch_lease(lease, future)
                )
        try:
            answer = await asyncio.wait_for(future, timeout=timeout)
        # noqa 说明: py3.8 (Win7 LTS) 下 asyncio.TimeoutError 是
        # concurrent.futures.TimeoutError, 与内建 TimeoutError 不同源;
        # 必须捕获 asyncio.TimeoutError 才能在两个版本上都 default-deny。
        except asyncio.TimeoutError:  # noqa: UP041
            logger.info("审批请求超时 default-deny: request_id=%s tool=%s", req.request_id, req.tool_name)
            answer = ApprovalAnswer(approved=False, remember=False, answered_by="timeout")
        except asyncio.CancelledError:
            # 评审 LOW：外层取消（中断竞争取消等待 / 任务取消）也记审计 ——
            # 此前 CancelledError 越过 _record_decision 导致 interrupted 无审计。
            cancelled_answer = ApprovalAnswer(
                approved=False, remember=False, answered_by="interrupted"
            )
            self._record_decision(req, cancelled_answer, registered_ms)
            raise
        finally:
            if watcher is not None and not watcher.done():
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
            self._pending.pop(req.request_id, None)
            if lease is not None:
                lease._unbind(req.request_id)  # noqa: SLF001 — 同域协作
        # C2 (2026-09-09): 决策落库（gui 批准/拒绝 + 超时 default-deny）。
        self._record_decision(req, answer, registered_ms)
        return answer

    @staticmethod
    async def _watch_lease(
        lease: ApprovalNotifyLease,
        future: asyncio.Future[ApprovalAnswer],
    ) -> None:
        """等待中轮询租约可投递性：不可投递 → future 立即 no_channel 收口。"""
        while not future.done():
            if not lease.deliverable():
                if not future.done():
                    future.set_result(
                        ApprovalAnswer(
                            approved=False,
                            remember=False,
                            answered_by="no_channel",
                        )
                    )
                return
            await asyncio.sleep(LEASE_WATCH_INTERVAL_S)

    @staticmethod
    def _record_decision(
        req: ApprovalRequest, answer: ApprovalAnswer, registered_ms: int
    ) -> None:
        """C2 (2026-09-09): 审批决策落库，全吞降级 —— 审计是增强能力，
        绝不因持久化失败阻塞审批流。会话经 ToolExecutionContext 归因；
        run/task 经活动 dispatcher 注册表归因（子代理审批，尽力而为——
        路由侧 resolve_approval 弹出映射的时序竞争下允许归属为空）。"""
        try:
            from backend.data.approval_decision_repo import (
                ApprovalDecisionRepository,
            )

            session_id: Optional[str] = None
            run_id: Optional[str] = None
            task_id: Optional[str] = None
            # R105：优先用请求创建时捕获的会话归属（应答落库时点
            # 的上下文未必还是原会话），捕获不到才现查兜底。
            session_id = req.session_id or _current_session_id()
            resolver = _approval_context_resolver
            if resolver is not None:
                try:
                    run_id, task_id = resolver(req.request_id)
                except Exception:  # noqa: BLE001 — 编排归属降级
                    run_id = task_id = None
            ApprovalDecisionRepository().append(
                tool_name=req.tool_name,
                approved=answer.approved,
                answered_by=answer.answered_by,
                request_id=req.request_id,
                session_id=session_id,
                run_id=run_id,
                task_id=task_id,
                args_summary=req.args_summary,
                risk=req.risk,
                created_at=registered_ms,
            )
        except Exception as exc:  # noqa: BLE001 — 降级铁律
            logger.debug(
                "审批决策落库失败（忽略）request=%s: %s", req.request_id, exc
            )

    def answer(
        self, request_id: str, approved: bool, remember: bool = False, reason: str = ""
    ) -> bool:
        """解析一个挂起的请求。

        Args:
            reason: 拒绝时用户附带的文字反馈（可为空；对标 ZCode freeText）。

        Returns:
            True 表示成功解析；False 表示 id 未知 / 已过期 / 已解析。
        """
        entry = self._pending.get(request_id)
        if entry is None:
            return False
        _req, future = entry
        if future.done():
            return False
        future.set_result(
            ApprovalAnswer(
                approved=approved, remember=remember, answered_by="gui", reason=reason
            )
        )
        return True

    def pending(self) -> List[ApprovalRequest]:
        """当前所有挂起请求（快照，按注册顺序）。"""
        return [req for req, future in self._pending.values() if not future.done()]

    def get_request(self, request_id: str) -> Optional[ApprovalRequest]:
        """按 id 查挂起请求；未知返回 None。"""
        entry = self._pending.get(request_id)
        return entry[0] if entry is not None else None

    def clear(self) -> None:
        """清空所有挂起请求（测试 / 关闭时用；未解析的 Future 保持挂起由 GC 回收）。"""
        self._pending.clear()


# ---------------------------------------------------------------------------
# 单例装配（与 backend.services.scheduler 相同模式）
# ---------------------------------------------------------------------------

_global_gate: Optional[ApprovalGate] = None


def init_permission_gate() -> ApprovalGate:
    """初始化全局 gate（main.py lifespan 启动时调用一次）。"""
    global _global_gate
    _global_gate = ApprovalGate()
    return _global_gate


def get_permission_gate() -> Optional[ApprovalGate]:
    """取全局 gate；未初始化返回 None（调用方 default-deny）。"""
    return _global_gate


def reset_permission_gate() -> None:
    """重置全局 gate（仅供测试隔离使用）。"""
    global _global_gate
    _global_gate = None


__all__ = [
    "ApprovalAnswer",
    "ApprovalRequest",
    "ApprovalGate",
    "ApprovalNotifyLease",
    "DEFAULT_APPROVAL_TIMEOUT_S",
    "ARG_VALUE_MAX_CHARS",
    "ARG_SUMMARY_MAX_CHARS",
    "DIFF_PREVIEW_MAX_CHARS",
    "MAX_SCRUB_DEPTH",
    "summarize_tool_args",
    "build_diff_preview",
    "init_permission_gate",
    "get_permission_gate",
    "reset_permission_gate",
]
