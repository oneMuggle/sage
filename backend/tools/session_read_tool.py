"""Session Read Tool — 分页读取指定会话的消息原文 (v2 上下文管理增量)。

让 agent 在 ``session_search`` 召回一条摘要/消息匹配后，能深入读取该
会话的完整消息历史（分页，默认最近 20 条）。与 ``session_search`` 互补：

- ``session_search``  — 跨会话 FTS 召回"相关会话"
- ``session_read``    — 单会话分页读取"具体对话"

READ 级零副作用，无需审批。底层用 ``MessageRepository.get_by_session``，
天然按时间升序（created_at ASC + compacted_at IS NULL ASC + rowid ASC）。
"""

from __future__ import annotations

from typing import Any

from backend.tools.base import BaseTool, ToolResult, ToolSchema


class SessionReadTool(BaseTool):
    """分页读取指定会话的消息历史"""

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
                        "description": "最多返回条数 (默认 20, 上限 100)",
                    },
                },
                "required": ["session_id"],
            },
        )

    @staticmethod
    def _clamp_limit(limit: Any) -> int:
        try:
            n = int(limit) if limit is not None else 20
        except (TypeError, ValueError):
            return 20
        return max(1, min(n, 100))

    @staticmethod
    def _clamp_offset(offset: Any) -> int:
        try:
            n = int(offset) if offset is not None else 0
        except (TypeError, ValueError):
            return 0
        return max(0, n)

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
            limit: 最多返回条数（默认 20，上限 100）
        """
        if not session_id or not str(session_id).strip():
            return ToolResult(success=False, error="session_id 不能为空")
        try:
            from backend.data.session_repo import MessageRepository

            repo = MessageRepository()
            messages = repo.get_by_session(
                str(session_id).strip(),
                limit=self._clamp_limit(limit),
                offset=self._clamp_offset(offset),
            )
        except Exception as exc:  # noqa: BLE001 — 检索失败回传 LLM 可读错误
            return ToolResult(success=False, error=f"读取会话消息失败: {exc}")

        content = [
            {
                "message_id": m.id,
                "session_id": m.session_id,
                "role": m.role,
                "content": m.content,
                "created_at": m.created_at,
            }
            for m in messages
        ]
        return ToolResult(
            success=True,
            content={
                "session_id": str(session_id).strip(),
                "offset": self._clamp_offset(offset),
                "limit": self._clamp_limit(limit),
                "messages": content,
                "total_returned": len(content),
            },
        )
