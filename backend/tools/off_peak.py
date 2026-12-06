"""LLM 闲时任务入队工具（TEC v2 G3）。

把既有的 ``OffPeakService``（闲时任务排队 + idle level 调度）暴露给 LLM——
此前该能力只能经 REST API 由前端 UI 消费。用户在对话里表达"等闲下来再
把这段代码重构一下"时 LLM 可直接入队，idle 时自动执行。

- ``enqueue_off_peak``    创建闲时任务（WRITE_LOCAL，审批）

设计约束（详见 ``docs/plans/2026-12-04_task-system-next-optimization.md``）：

1. **复用 ``OffPeakService``，不另起调度器** —— 与 UI 创建的闲时任务落在同一
   SQLite 表，前端 OffPeakTasks 页立即可见、可取消。单一调度事实源。
2. **目标会话恒绑定 ``ToolExecutionContext.session_id``** —— 不要求 LLM 传
   session_id，避免幻觉 id 把任务注入错会话；显式传入必须等于当前会话。
3. **QUEUED 上限 5 / owner session** —— 防模型刷队列。超限返回 ``queue_full``
   错误，提示用户等待当前队列消化。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional, Tuple

from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    MAX_QUEUED_PER_SESSION,
    OffPeakQueueFullError,
    is_off_peak_turn,
)
from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.context import current_tool_context

logger = logging.getLogger(__name__)

ServiceGetter = Callable[[], Optional[Any]]

NO_CONTEXT_ERROR = (
    "无法确定目标会话：当前没有工具执行上下文（session_id 缺失）。"
    "请在具体的对话会话中调用本工具，或显式传入 session_id。"
)
NO_SERVICE_ERROR = "闲时任务服务未初始化，无法执行本操作。"


def _default_service_getter() -> Optional[Any]:
    """Return no service unless the application composition root injects one."""
    return None


def _resolve_session_id(explicit: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """解析目标会话，返回 ``(session_id, error)``（二者互斥）。

    会话恒绑定到当前 ``ToolExecutionContext``：无上下文即失败。显式传入的
    ``session_id`` **必须等于**当前会话 —— 跨会话创建闲时任务会让被 prompt
    injection 操纵的模型把任务注入他人会话，故一律拒绝。
    """
    ctx = current_tool_context()
    ctx_session = (ctx.session_id or None) if ctx is not None else None
    if ctx_session is None:
        return None, NO_CONTEXT_ERROR
    explicit = (explicit or "").strip()
    if explicit and explicit != ctx_session:
        return None, (
            "拒绝跨会话操作：显式 session_id 与当前会话不一致。"
            "闲时任务只能在当前会话内创建。"
        )
    return ctx_session, None


class EnqueueOffPeakTool(BaseTool):
    """创建闲时任务：在 agent 空闲时自动执行指定的 prompt。"""

    risk: RiskClass = RiskClass.WRITE_LOCAL

    def __init__(
        self,
        policy: Optional[ToolPolicy] = None,
        service_getter: Optional[ServiceGetter] = None,
    ) -> None:
        super().__init__(policy=policy)
        self._service_getter: ServiceGetter = service_getter or _default_service_getter

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="enqueue_off_peak",
            description=(
                "把'闲时执行'任务入队：当 agent 空闲（deep idle 或 short idle）时"
                "自动 dispatch 执行指定的 prompt。适用于非紧急但值得做的后台任务，"
                "如代码重构、文档整理、依赖清理等。任务创建后出现在前端的闲时任务"
                "列表中，用户可查看或取消。注意：每个会话同时最多 5 个排队任务。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "任务标题（不超过 80 字符），用于在任务列表中识别。",
                    },
                    "prompt": {
                        "type": "string",
                        "description": (
                            "任务执行内容：agent 空闲时将执行的完整指令。"
                            "应包含足够的上下文，因为执行时不在当前对话中。"
                        ),
                    },
                    "idle_level": {
                        "type": "string",
                        "enum": ["short", "deep"],
                        "description": (
                            "要求的空闲级别。'short' = 短时间空闲（如 30 秒无输入），"
                            "'deep' = 长时间空闲（如 5 分钟无输入）。默认 'deep'。"
                        ),
                    },
                    "resume_session": {
                        "type": "boolean",
                        "description": (
                            "是否恢复当前会话上下文执行（保留对话历史）。"
                            "默认 false —— 在新会话中独立执行。"
                        ),
                    },
                    "priority": {
                        "type": "integer",
                        "minimum": -10,
                        "maximum": 10,
                        "description": (
                            "调度优先级（-10..10，越大越先执行；默认 0）。"
                            "同会话同标题任务重复提交时以最新优先级为准。"
                        ),
                    },
                    "session_id": {
                        "type": "string",
                        "description": (
                            "（可选）目标会话 ID。必须等于当前会话，否则拒绝。"
                            "通常不需要传，工具会自动使用当前会话。"
                        ),
                    },
                },
                "required": ["title", "prompt"],
            },
        )

    def execute(  # noqa: PLR0911 — 参数校验多出口
        self,
        title: str = "",
        prompt: str = "",
        idle_level: str = "deep",
        resume_session: bool = False,
        session_id: Optional[str] = None,
        priority: int = 0,
        **kwargs: Any,
    ) -> ToolResult:
        # O5：闲时执行轮内禁止递归创建闲时任务（配额绕过/无限派生）。
        if is_off_peak_turn():
            return ToolResult(
                success=False,
                error="闲时任务执行轮内禁止再创建闲时任务（避免递归派生）。",
            )
        if not isinstance(title, str) or not title.strip():
            return ToolResult(success=False, error="title 必须是非空字符串。")
        if not isinstance(prompt, str) or not prompt.strip():
            return ToolResult(success=False, error="prompt 必须是非空字符串。")
        if len(title) > 80:
            return ToolResult(success=False, error="title 过长（上限 80 字符）。")
        if len(prompt) > 4000:
            return ToolResult(success=False, error="prompt 过长（上限 4000 字符）。")
        if idle_level not in ("short", "deep"):
            return ToolResult(
                success=False, error="idle_level 必须是 'short' 或 'deep'。"
            )
        if (
            isinstance(priority, bool)
            or not isinstance(priority, int)
            or not -10 <= priority <= 10
        ):
            return ToolResult(
                success=False, error="priority 必须是 -10 到 10 的整数。"
            )

        resolved_session, session_error = _resolve_session_id(session_id)
        if session_error is not None:
            return ToolResult(success=False, error=session_error)

        if resolved_session is None:
            return ToolResult(success=False, error=NO_CONTEXT_ERROR)

        service = self._service_getter()
        if service is None:
            return ToolResult(success=False, error=NO_SERVICE_ERROR)

        # QUEUED 上限检查与创建在同一事务内完成（O4），并发提交不会绕过上限。
        try:
            idle_level_enum = (
                IdleLevel.SHORT if idle_level == "short" else IdleLevel.DEEP
            )
            task = service.create_task(
                session_id=resolved_session,
                title=title.strip(),
                prompt=prompt.strip(),
                idle_level_required=idle_level_enum,
                resume_session=bool(resume_session),
                priority=priority,
                enforce_queue_limit=True,
            )
        except OffPeakQueueFullError:
            return ToolResult(
                success=False,
                error=(
                    f"闲时任务队列已满（当前会话最多 {MAX_QUEUED_PER_SESSION} 个"
                    "排队任务）。请等待当前队列消化后再试，或取消不需要的任务。"
                ),
            )
        except Exception as exc:  # noqa: BLE001 — 工具边界，异常不穿透
            logger.exception("enqueue_off_peak 执行异常: %s", exc)
            return ToolResult(
                success=False,
                error="创建闲时任务失败：内部错误，请查看后端日志。",
            )

        idle_desc = "short idle (30s)" if idle_level == "short" else "deep idle (5min)"
        resume_desc = "恢复当前会话" if resume_session else "新会话独立执行"
        return ToolResult(
            success=True,
            content={
                "task_id": task.task_id,
                "title": task.title,
                "status": task.status.value,
                "idle_level": idle_level,
                "resume_session": resume_session,
                "priority": priority,
                "session_id": task.session_id,
                "result_session_id": getattr(task, "result_session_id", None),
                "next_retry_at": (
                    task.next_retry_at.isoformat()
                    if getattr(task, "next_retry_at", None)
                    else None
                ),
                "created_at": task.created_at.isoformat() if task.created_at else None,
                "summary": (
                    f"已创建闲时任务 {task.task_id}（{task.title}）：{idle_desc} 时执行，"
                    f"模式 {resume_desc}，目标会话 {task.session_id}。"
                ),
            },
        )
