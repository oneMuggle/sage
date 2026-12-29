"""Session Search Tool - 跨会话历史对话检索 (Round 2, 对标 hermes session search)

让 agent 能检索历史对话原文并自行综合回答（"上次我们怎么解决那个
构建报错"）—— 记忆库只存抽取后的条目，本工具补上原始对话的检索入口。
READ 级零副作用，无需审批。

v2 (2026-12): 新增 ``include_summaries`` 参数（默认 True），在消息级
FTS 检索之外同时召回 ``session_summaries`` 表中的跨会话摘要，对标
deepseek-harness session-projections 的摘要级检索。两者互补：摘要级
召回"相关会话"，消息级召回"具体对话"。
"""

from __future__ import annotations

import threading
from typing import Any, List, Optional

from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.context import current_tool_context

#: 子代理预算版 session_search 每次 run 的调用次数上限
SUBAGENT_SESSION_SEARCH_MAX_CALLS = 3


class SessionSearchTool(BaseTool):
    """跨会话检索历史对话原文（FTS5 全文索引 + LIKE 回退）"""

    def __init__(
        self,
        index: Any = None,
        policy: Optional[Any] = None,
        *,
        max_calls: Optional[int] = None,
        forbid_current_session: bool = False,
    ) -> None:
        super().__init__(policy=policy)
        self.index = index  # MessageSearchIndex；None 时 execute 惰性取全局单例
        self._max_calls = max_calls
        self._forbid_current_session = forbid_current_session
        self._calls_used = 0
        self._budget_lock = threading.Lock()

    def _get_index(self) -> Any:
        if self.index is not None:
            return self.index
        from backend.data.message_search import get_message_search_index

        return get_message_search_index()

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="session_search",
            description=(
                "搜索历史对话原文（跨所有会话）。用于回忆之前讨论过的"
                "问题、方案、结论 —— 例如'上次我们怎么解决那个构建报错'。"
                "返回带会话归属的消息摘要，可配合 session_read 工具深入上下文。"
                "默认同时返回匹配的跨会话摘要（include_summaries）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "搜索关键词（支持中英文）",
                    },
                    "session_id": {
                        "type": "string",
                        "description": "可选，限定在指定会话内搜索",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回数量 (默认 10, 上限 50)",
                    },
                    "include_summaries": {
                        "type": "boolean",
                        "description": (
                            "是否同时返回跨会话摘要匹配（默认 true）。"
                            "摘要级召回'相关会话结论'，消息级召回'具体对话'。"
                        ),
                    },
                },
                "required": ["query"],
            },
        )

    @staticmethod
    def _clamp_limit(limit: Any) -> int:
        """``[1, 50]`` clamp, 缺省 10"""
        try:
            n = int(limit) if limit is not None else 10
        except (TypeError, ValueError):
            return 10
        return max(1, min(n, 50))

    def execute(  # noqa: PLR0911 — 逐参数/权限/预算校验的早返回链
        self,
        query: str,
        session_id: Optional[str] = None,
        limit: Any = 10,
        include_summaries: Any = True,
        **kwargs: Any,
    ) -> ToolResult:
        """检索历史对话原文

        Args:
            query: 搜索关键词
            session_id: 可选会话过滤
            limit: 返回数量
            include_summaries: 是否同时召回跨会话摘要（默认 True）
        """
        if not query or not str(query).strip():
            return ToolResult(success=False, error="query 不能为空")
        current_session: Optional[str] = None
        if self._forbid_current_session:
            ctx = current_tool_context()
            raw_current = getattr(ctx, "session_id", None) if ctx is not None else None
            current_session = str(raw_current) if raw_current else None
            if not current_session:
                # review H2 同款 fail-closed：上下文缺失无法确认目标不是父会话
                return ToolResult(
                    success=False,
                    error=(
                        "子代理上下文缺少当前会话标识，session_search 按 "
                        "fail-closed 拒绝"
                    ),
                    error_info={"code": "session_search_context_missing"},
                )
            if session_id and str(session_id) == current_session:
                return ToolResult(
                    success=False,
                    error=(
                        "session_search 在子代理中不得检索当前会话原文（内容已在"
                        "上下文中）；请检索其他会话"
                    ),
                    error_info={"code": "session_search_current_session_forbidden"},
                )
        reserved = False
        if self._max_calls is not None:
            with self._budget_lock:
                if self._calls_used >= self._max_calls:
                    return ToolResult(
                        success=False,
                        error=(
                            f"session_search 调用次数已达子代理预算上限"
                            f"（{self._max_calls} 次）"
                        ),
                        error_info={"code": "session_search_budget_exhausted"},
                    )
                self._calls_used += 1
                reserved = True
        try:
            index = self._get_index()
            results = index.search(
                str(query).strip(),
                session_id=session_id or None,
                limit=self._clamp_limit(limit),
            )
        except Exception as exc:  # noqa: BLE001 — 检索失败回传 LLM 可读错误
            if reserved:
                with self._budget_lock:
                    self._calls_used -= 1
            return ToolResult(success=False, error=f"会话搜索失败: {exc}")

        summaries: List[dict] = []
        if _as_bool(include_summaries):
            try:
                summaries = self._search_summaries(str(query).strip())
            except Exception:  # noqa: BLE001 — 摘要检索失败不应阻断主结果
                summaries = []

        filtered_current = 0
        if self._forbid_current_session and current_session:
            # 子代理模式：从消息命中与摘要里剔除当前父会话的内容（review M3）
            kept: List[dict] = []
            for item in results:
                if str(item.get("session_id") or "") == current_session:
                    filtered_current += 1
                else:
                    kept.append(item)
            results = kept
            kept_summaries: List[dict] = []
            for item in summaries:
                if str(item.get("session_id") or "") == current_session:
                    filtered_current += 1
                else:
                    kept_summaries.append(item)
            summaries = kept_summaries

        if not results and not summaries:
            content: dict = {
                "query": query,
                "matches": [],
                "summaries": [],
                "total": 0,
            }
            if filtered_current:
                content["filtered_current_session"] = filtered_current
            return ToolResult(success=True, content=content)

        content = {
            "query": query,
            "matches": results,
            "summaries": summaries,
            "total": len(results),
        }
        if filtered_current:
            content["filtered_current_session"] = filtered_current
        return ToolResult(success=True, content=content)

    @staticmethod
    def _search_summaries(query: str, limit: int = 5) -> List[dict]:
        """跨会话摘要级检索 — 调用 ``search_summaries`` 辅助函数。

        失败时静默返回空列表：摘要检索不应阻断主消息检索结果。
        """
        try:
            from backend.data.database import get_database
            from backend.memory.summary import search_summaries

            db = get_database()
            rows = search_summaries(db, query, limit=limit)
            return [
                {
                    "id": r.id,
                    "session_id": r.session_id,
                    "content": r.content,
                    "created_at_ms": r.created_at_ms,
                }
                for r in rows
            ]
        except Exception:  # noqa: BLE001 — 摘要检索失败不应阻断主结果
            return []


def build_subagent_session_search_tool(policy: Optional[Any] = None) -> SessionSearchTool:
    """子代理预算版 session_search（每次 run 最多 3 次调用、禁读当前父会话）。"""
    return SessionSearchTool(
        policy=policy,
        max_calls=SUBAGENT_SESSION_SEARCH_MAX_CALLS,
        forbid_current_session=True,
    )


def _as_bool(value: Any) -> bool:
    """宽松布尔转换 — LLM 可能传字符串 'true'/'false'、整数 1/0 或 None。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "on"}
    if isinstance(value, (int, float)):  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
        return bool(value)
    return True  # 缺省行为 = 开启摘要召回
