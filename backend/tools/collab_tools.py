# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""子代理协作工具（Agent Hive P0，2026-12-26）。

- ``ask_peer``：向同 run 另一子任务提问并等待回答（``async def execute`` →
  ``tool_dispatch`` 协程路径，可被中断取消）；
- ``answer_peer``：回答发给自己的对等提问；
- ``task_block``：自报阻塞（typed block：dependency / needs_input /
  capability / transient）；
- ``escalate``：升级提问（需父代理/用户裁决，每任务有界次数）。

这些工具**仅**在 ``SubagentRunner`` 构造 child 后经 :func:`wire_child_collab`
动态注册（不进 ``tool_bundles`` / ``ALL_BUILTIN_TOOL_NAMES`` —— 与
``send_message`` 同款按运行期动态注册）；风险类沿用默认 ``RiskClass.READ``
（进程内消息/观测，不落盘不改工作区，与 ``ReportTool`` 同口径）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional

from backend.orchestration.agent_collab import (
    BLOCK_KINDS,
    PEER_ANSWER_MAX_CHARS,
    PEER_QUESTION_MAX_CHARS,
)
from backend.tools.base import BaseTool, ToolResult, ToolSchema

logger = logging.getLogger(__name__)

#: 协作工具名（白名单追加 / 探测用）。
COLLAB_TOOL_NAMES = ("ask_peer", "answer_peer", "task_block", "escalate")

#: 协作约定指令（仅当协作工具成功接线后追加到子代理 user 内容）。
COLLAB_DIRECTIVE = (
    "\n\n协作约定：你可以用 ask_peer 向同批其他子代理提问（澄清分工/共享发现），"
    "对方会在下一迭代边界收到并用 answer_peer 回答；遇到无法推进的阻塞用 "
    "task_block(kind, reason) 上报；需要父代理/用户裁决时用 escalate(question)。"
    "消息第一行先写结论，再写细节。"
)

_QUESTION_MAX_CHARS = PEER_QUESTION_MAX_CHARS
_ANSWER_MAX_CHARS = PEER_ANSWER_MAX_CHARS
_REASON_MAX_CHARS = 500


def _to_tool_result(result: Any) -> ToolResult:
    """把 messenger 返回 dict 映射为 ToolResult（error 键 → success=False）。"""
    if isinstance(result, dict) and result.get("success"):
        return ToolResult(success=True, content=result)
    if isinstance(result, dict):
        return ToolResult(success=False, error=str(result.get("error", "未知错误")))
    return ToolResult(success=False, error="未知错误")


class AskPeerTool(BaseTool):
    """对等提问：向同 run 另一子任务提问并等待回答（async 工具）。"""

    def __init__(self, messenger: Any, task_id: str) -> None:
        super().__init__()
        self._messenger = messenger
        self._task_id = task_id

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="ask_peer",
            description=(
                "向同批另一子代理提问并等待其回答（同 run 内子任务直接通信）。"
                "to_task_id 取自名册；等待有超时（默认 30s，上限 120s），超时返回 "
                "pending —— 若对方之后回答，会自动以消息注入你的上下文。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "to_task_id": {
                        "type": "string",
                        "description": "目标子任务编号（如 t2，见同批子代理名册）",
                    },
                    "question": {
                        "type": "string",
                        "maxLength": _QUESTION_MAX_CHARS,
                        "description": f"问题内容（≤{_QUESTION_MAX_CHARS} 字符）",
                    },
                    "timeout_secs": {
                        "type": "integer",
                        "description": "可选：等待回答秒数（默认 30，上限 120）",
                    },
                },
                "required": ["to_task_id", "question"],
            },
        )

    async def execute(self, **kwargs: Any) -> ToolResult:  # noqa: PLR0911
        to_task = str(kwargs.get("to_task_id") or "").strip()
        if not to_task:
            return ToolResult(success=False, error="to_task_id 不可为空")
        question = kwargs.get("question")
        if not isinstance(question, str) or not question.strip():
            return ToolResult(success=False, error="question 不可为空")
        timeout_raw = kwargs.get("timeout_secs")
        timeout_s: Optional[float] = None
        if timeout_raw is not None:
            try:
                timeout_s = float(timeout_raw)
            except (TypeError, ValueError):
                timeout_s = None
        try:
            result = await self._messenger.ask_peer(
                self._task_id, to_task, question, timeout_s=timeout_s
            )
        except Exception as exc:  # noqa: BLE001 — 错误回传子代理决策
            return ToolResult(success=False, error=f"ask_peer 失败: {exc}")
        return _to_tool_result(result)


class AnswerPeerTool(BaseTool):
    """回答一条发给自己的对等提问（迟到回答自动注入提问方上下文）。"""

    def __init__(self, messenger: Any, task_id: str) -> None:
        super().__init__()
        self._messenger = messenger
        self._task_id = task_id

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="answer_peer",
            description=(
                "回答同批子代理发给你的对等提问。ask_id 取自提问文本"
                "（ask_id=paN）；回答第一行先写结论，再写细节。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "ask_id": {
                        "type": "string",
                        "description": "提问编号（读自提问文本的 ask_id=...）",
                    },
                    "answer": {
                        "type": "string",
                        "maxLength": _ANSWER_MAX_CHARS,
                        "description": f"回答内容（≤{_ANSWER_MAX_CHARS} 字符）",
                    },
                },
                "required": ["ask_id", "answer"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        ask_id = str(kwargs.get("ask_id") or "").strip()
        answer = kwargs.get("answer")
        if not ask_id:
            return ToolResult(success=False, error="ask_id 不可为空")
        if not isinstance(answer, str) or not answer.strip():
            return ToolResult(success=False, error="answer 不可为空")
        try:
            result = self._messenger.answer_peer(self._task_id, ask_id, answer)
        except Exception as exc:  # noqa: BLE001 — 错误回传子代理决策
            return ToolResult(success=False, error=f"answer_peer 失败: {exc}")
        return _to_tool_result(result)


class TaskBlockTool(BaseTool):
    """自报阻塞（typed block）→ 父代理系统通知 + 观测事件。"""

    def __init__(self, messenger: Any, task_id: str) -> None:
        super().__init__()
        self._messenger = messenger
        self._task_id = task_id

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="task_block",
            description=(
                "上报当前任务无法推进的阻塞（不会终止任务，仅通知父代理处置）。"
                "kind：dependency=上游依赖缺失 / needs_input=缺信息待澄清 / "
                "capability=缺工具或权限 / transient=暂时性故障。"
                "同一原因重复上报会自动升级为需人工/重规划处置。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(BLOCK_KINDS)},
                    "reason": {
                        "type": "string",
                        "maxLength": _REASON_MAX_CHARS,
                        "description": "阻塞原因（一句话，≤500 字符）",
                    },
                },
                "required": ["kind", "reason"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        kind = kwargs.get("kind")
        reason = kwargs.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            return ToolResult(success=False, error="reason 不可为空")
        try:
            result = self._messenger.block_task(
                self._task_id, str(kind or ""), reason
            )
        except Exception as exc:  # noqa: BLE001 — 错误回传子代理决策
            return ToolResult(success=False, error=f"task_block 失败: {exc}")
        return _to_tool_result(result)


class EscalateTool(BaseTool):
    """升级提问：需要父代理/用户裁决的事项（每任务有界次数）。"""

    def __init__(self, messenger: Any, task_id: str) -> None:
        super().__init__()
        self._messenger = messenger
        self._task_id = task_id

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="escalate",
            description=(
                "把需要父代理或用户裁决的问题升级上报（如范围取舍、优先方案选择）。"
                "可附候选 options；父代理会向用户确认后用 send_message 回告你。"
                "请继续其余可推进的工作，不要停等。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "maxLength": _REASON_MAX_CHARS,
                        "description": "需要裁决的问题（一句话，≤500 字符）",
                    },
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 5,
                        "description": "可选：候选选项（≤5 个）",
                    },
                },
                "required": ["question"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        question = kwargs.get("question")
        if not isinstance(question, str) or not question.strip():
            return ToolResult(success=False, error="question 不可为空")
        raw_options = kwargs.get("options")
        options = (
            [str(o) for o in raw_options if isinstance(o, (str, int, float))]  # noqa: UP038 - Py3.8 requires tuple form
            if isinstance(raw_options, list)
            else None
        )
        try:
            result = self._messenger.escalate_task(
                self._task_id, question, options
            )
        except Exception as exc:  # noqa: BLE001 — 错误回传子代理决策
            return ToolResult(success=False, error=f"escalate 失败: {exc}")
        return _to_tool_result(result)


# ---------------------------------------------------------------------------
# 接线
# ---------------------------------------------------------------------------


def ensure_tools_visible(child: Any, names: Iterable[str]) -> bool:
    """让子代理 profile 工具白名单包含 ``names``；返回是否全部可见。

    照 ``subagent_messaging.ensure_report_tool_visible`` 的通用版：仅当
    child 的真实注册表能 get 到全部工具时才补白名单（测试桩/只读换装
    注册表无这些工具 → 返回 False，不改 profile 零感知）。
    """
    wanted = list(names)
    registry = getattr(child, "tool_registry", None)
    getter = getattr(registry, "get", None)
    if not callable(getter):
        return False
    try:
        if any(getter(name) is None for name in wanted):
            return False
    except Exception:  # noqa: BLE001 — 不可探测的注册表按不可见处理
        return False
    profile = getattr(child, "profile", None)
    if isinstance(profile, dict):
        tools = profile.get("tools")
        if tools is not None:
            missing = [name for name in wanted if name not in tools]
            if missing:
                try:
                    child.profile = {
                        **profile,
                        "tools": [*list(tools), *missing],
                    }
                except Exception:  # noqa: BLE001 — profile 不可写时退回不补
                    return False
    return True


def wire_child_collab(  # noqa: PLR0911 — 逐条早退可读性更好
    child: Any,
    user_content: str,
    messenger: Any,
    task_id: Optional[str],
) -> str:
    """子代理协作接线（report 可见性 + Hive 协作工具 + 指令 + 名册）。

    1. 原 ``ensure_report_tool_visible`` 语义原样保留（report 可见才追加
       ``REPORT_DIRECTIVE``）；
    2. ``messenger`` 非空且 child 有可注册的 tool_registry 时注册 4 个协作
       工具并补 profile 白名单，再追加 ``COLLAB_DIRECTIVE`` 与同批名册。
    任何一步失败只 debug 降级，绝不抛错阻塞子代理执行。
    """
    from backend.orchestration.subagent_messaging import (
        REPORT_DIRECTIVE,
        ensure_report_tool_visible,
    )

    if ensure_report_tool_visible(child):
        user_content += REPORT_DIRECTIVE
    if messenger is None or not task_id:
        return user_content
    registry = getattr(child, "tool_registry", None)
    register = getattr(registry, "register", None)
    if not callable(register):
        return user_content
    try:
        for tool in (
            AskPeerTool(messenger, task_id),
            AnswerPeerTool(messenger, task_id),
            TaskBlockTool(messenger, task_id),
            EscalateTool(messenger, task_id),
        ):
            register(tool)
    except Exception as exc:  # noqa: BLE001 — 注册失败退回无协作工具
        logger.debug("协作工具注册失败（跳过）: %s", exc)
        return user_content
    if not ensure_tools_visible(child, COLLAB_TOOL_NAMES):
        return user_content
    user_content += COLLAB_DIRECTIVE
    roster_getter = getattr(messenger, "peer_roster_text", None)
    if callable(roster_getter):
        try:
            roster = roster_getter(task_id)
        except Exception as exc:  # noqa: BLE001 — 名册是增强，绝不阻塞
            logger.debug("协作名册生成失败（跳过）: %s", exc)
            roster = ""
        if isinstance(roster, str) and roster.strip():
            user_content += "\n\n" + roster.strip()
    return user_content


__all__ = [
    "AskPeerTool",
    "AnswerPeerTool",
    "COLLAB_DIRECTIVE",
    "COLLAB_TOOL_NAMES",
    "EscalateTool",
    "TaskBlockTool",
    "ensure_tools_visible",
    "wire_child_collab",
]
