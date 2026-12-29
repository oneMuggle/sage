"""Session Read Tool — 分页读取指定会话的消息原文 (v2 上下文管理增量)。

让 agent 在 ``session_search`` 召回一条摘要/消息匹配后，能深入读取该
会话的完整消息历史（分页，默认最近 20 条）。与 ``session_search`` 互补：

- ``session_search``  — 跨会话 FTS 召回"相关会话"
- ``session_read``    — 单会话分页读取"具体对话"

READ 级零副作用，无需审批。底层用 ``MessageRepository.get_by_session``，
天然按时间升序（created_at ASC + compacted_at IS NULL ASC + rowid ASC）。

P5-T2（子代理权限/预算细化）：子代理只读注册表使用
:func:`build_subagent_session_read_tool` 构造的预算版实例——每次子代理
run 最多 ``SUBAGENT_SESSION_READ_MAX_CALLS`` 次调用、单次 ``limit`` 上限
``SUBAGENT_SESSION_READ_MAX_LIMIT``、返回正文合计字符预算
``SUBAGENT_SESSION_READ_MAX_CHARS``（超限截断 + omitted/hint，其后消息
省略），且禁止读取当前父会话原文（``forbid_current_session``）。
主 agent 的默认 ``SessionReadTool()`` 行为不变。
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.context import current_tool_context

#: 主 agent 默认分页大小与上限
DEFAULT_SESSION_READ_LIMIT = 20
MAX_SESSION_READ_LIMIT = 100
#: 子代理预算（每个子代理注册表实例持一份 SessionReadTool，即一次 run 的预算）
SUBAGENT_SESSION_READ_MAX_CALLS = 3
SUBAGENT_SESSION_READ_MAX_LIMIT = 30
SUBAGENT_SESSION_READ_MAX_CHARS = 16_000
#: 正文预算截断后缀
_TRUNCATED_SUFFIX = "…[已截断]"


class SessionReadTool(BaseTool):
    """分页读取指定会话的消息历史（可按子代理预算收紧）。"""

    def __init__(
        self,
        policy: Optional[Any] = None,
        *,
        max_calls: Optional[int] = None,
        max_limit: int = MAX_SESSION_READ_LIMIT,
        max_chars: Optional[int] = None,
        forbid_current_session: bool = False,
    ) -> None:
        super().__init__(policy=policy)
        self._max_calls = max_calls
        self._max_limit = max(1, int(max_limit))
        self._max_chars = max_chars
        self._forbid_current_session = forbid_current_session
        self._calls_used = 0
        self._budget_lock = threading.Lock()

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="session_read",
            description=(
                "分页读取指定会话的消息历史原文。常与 session_search "
                "配合使用：先用 session_search 找到相关会话或消息，"
                "再用本工具深入阅读该会话的完整上下文。返回按时间"
                "升序排列的消息列表，包含 role/content/时间戳。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "要读取的会话 ID",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "起始位置（默认 0，翻页用）",
                    },
                    "limit": {
                        "type": "integer",
                        "description": (
                            f"最多返回条数 (默认 {DEFAULT_SESSION_READ_LIMIT}, "
                            f"上限 {self._max_limit})"
                        ),
                    },
                },
                "required": ["session_id"],
            },
        )

    @staticmethod
    def _clamp_limit(limit: Any, max_limit: int = MAX_SESSION_READ_LIMIT) -> int:
        try:
            n = int(limit) if limit is not None else DEFAULT_SESSION_READ_LIMIT
        except (TypeError, ValueError):
            n = DEFAULT_SESSION_READ_LIMIT
        return max(1, min(n, max(1, int(max_limit))))

    @staticmethod
    def _clamp_offset(offset: Any) -> int:
        try:
            n = int(offset) if offset is not None else 0
        except (TypeError, ValueError):
            return 0
        return max(0, n)

    @staticmethod
    def _current_session_id() -> Optional[str]:
        ctx = current_tool_context()
        current = getattr(ctx, "session_id", None) if ctx is not None else None
        return str(current) if current else None

    @staticmethod
    def _message_dict(message: Any, content: str, truncated: bool) -> Dict[str, Any]:
        item: Dict[str, Any] = {
            "message_id": message.id,
            "session_id": message.session_id,
            "role": message.role,
            "content": content,
            "created_at": message.created_at,
        }
        if truncated:
            item["truncated"] = True
        return item

    def execute(
        self,
        session_id: str,
        offset: Any = 0,
        limit: Any = 20,
        **kwargs: Any,
    ) -> ToolResult:
        """读取指定会话的消息历史

        Args:
            session_id: 要读取的会话 ID
            offset: 起始位置（默认 0）
            limit: 最多返回条数（默认 20，上限 100；子代理预算版更低）
        """
        if not session_id or not str(session_id).strip():
            return ToolResult(success=False, error="session_id 不能为空")
        sid = str(session_id).strip()
        if self._forbid_current_session:
            current = self._current_session_id()
            if not current:
                # review H2 fail-closed：上下文缺失（如同步 execute 遗弃线程
                # 通路不复制 contextvars）时无法确认目标是不是父会话 → 直接
                # 拒绝，不能 fail-open 放行父会话原文。
                return ToolResult(
                    success=False,
                    error=(
                        "子代理上下文缺少当前会话标识，session_read 按 fail-closed "
                        "拒绝（无法确认目标不是父会话）"
                    ),
                    error_info={"code": "session_read_context_missing"},
                )
            if current == sid:
                return ToolResult(
                    success=False,
                    error=(
                        "session_read 在子代理中不得读取当前会话原文（内容已在"
                        "上下文中）；请读取 session_search 或上下文给出的线索会话"
                    ),
                    error_info={"code": "session_read_current_session_forbidden"},
                )
        reserved = False
        if self._max_calls is not None:
            with self._budget_lock:
                if self._calls_used >= self._max_calls:
                    return ToolResult(
                        success=False,
                        error=(
                            f"session_read 调用次数已达子代理预算上限"
                            f"（{self._max_calls} 次）"
                        ),
                        error_info={"code": "session_read_budget_exhausted"},
                    )
                # review L14：锁内「检查+占位」原子化；repo 失败回滚
                self._calls_used += 1
                reserved = True
        clamped_limit = self._clamp_limit(limit, self._max_limit)
        clamped_offset = self._clamp_offset(offset)
        try:
            from backend.data.session_repo import MessageRepository

            repo = MessageRepository()
            messages = repo.get_by_session(
                sid,
                limit=clamped_limit,
                offset=clamped_offset,
            )
        except Exception as exc:  # noqa: BLE001 — 检索失败回传 LLM 可读错误
            if reserved:
                with self._budget_lock:
                    self._calls_used -= 1
            return ToolResult(success=False, error=f"读取会话消息失败: {exc}")
        content: List[Dict[str, Any]] = []
        omitted = 0
        truncated = False
        used_chars = 0
        for message in messages:
            raw = getattr(message, "content", None)
            text = raw if isinstance(raw, str) else ("" if raw is None else str(raw))
            item_truncated = False
            if self._max_chars is not None:
                room = int(self._max_chars) - used_chars
                if room <= 0:
                    omitted += 1
                    continue
                if len(text) > room:
                    text = text[:room] + _TRUNCATED_SUFFIX
                    item_truncated = True
                    truncated = True
                    used_chars = int(self._max_chars)
                else:
                    used_chars += len(text)
            content.append(self._message_dict(message, text, item_truncated))
        result_content: Dict[str, Any] = {
            "session_id": sid,
            "offset": clamped_offset,
            "limit": clamped_limit,
            "messages": content,
            "total_returned": len(content),
        }
        if truncated or omitted:
            result_content["truncated"] = True
            result_content["omitted"] = omitted
            result_content["hint"] = (
                f"已按子代理预算截断（单次最多 {self._max_chars} 字符）；可用更小 limit 或 "
                "offset 分页读取剩余"
            )
        return ToolResult(success=True, content=result_content)


def build_subagent_session_read_tool(policy: Optional[Any] = None) -> SessionReadTool:
    """子代理预算版 session_read（每次注册表实例 = 一次子代理 run 的预算）。"""
    return SessionReadTool(
        policy=policy,
        max_calls=SUBAGENT_SESSION_READ_MAX_CALLS,
        max_limit=SUBAGENT_SESSION_READ_MAX_LIMIT,
        max_chars=SUBAGENT_SESSION_READ_MAX_CHARS,
        forbid_current_session=True,
    )


__all__ = [
    "DEFAULT_SESSION_READ_LIMIT",
    "MAX_SESSION_READ_LIMIT",
    "SUBAGENT_SESSION_READ_MAX_CALLS",
    "SUBAGENT_SESSION_READ_MAX_CHARS",
    "SUBAGENT_SESSION_READ_MAX_LIMIT",
    "SessionReadTool",
    "build_subagent_session_read_tool",
]
