# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""LLM 目标立项提案工具（v56 ``goal_draft``）。

对话侧入口：用户与 AI 多轮沟通敲定目标/约束/计划后，模型调用 ``goal_draft``
生成结构化「立项提案」（契约五字段 + 检查点 + 质量门禁 + 预算 + 时窗 +
验收模式），落 ``goal_proposals`` 表并在聊天中渲染提案卡；用户点击
「确认立项」（``POST /goals/proposals/{id}/confirm``）才真正创建 Goal。

设计约束：
- **草稿不落目标**：工具只创建提案，不创建 Goal —— 无人值守长任务必须
  经用户显式确认后才立项（与 deepseek tool-goal 的 human attestation /
  dsh-Go one-use consent 同向）。
- **会话恒绑定当前 ToolExecutionContext.session_id**（同 schedule_tool）：
  跨会话显式传参一律拒绝（防 prompt injection 借模型之手读写他人会话）。
- **闲时轮禁止递归**：off-peak 执行轮内拒绝创建提案（防无人值守自我派生）。

风险级别：WRITE_LOCAL（落提案行；提案仍需用户确认才建目标）。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, Optional

from backend.domain.off_peak import is_off_peak_turn
from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.context import current_tool_context

logger = logging.getLogger(__name__)

#: 提案 ID 形态（渲染端兜底提取同一约定）。
PROPOSAL_ID_PATTERN = r"goalprop_[0-9a-f]{12}"


def _default_repo_factory() -> Any:
    from backend.data.goal_proposal_repository import GoalProposalRepository

    return GoalProposalRepository()


def _resolve_context_session(explicit: Optional[str]) -> tuple:
    """解析目标会话，返回 ``(session_id, error)``（二者互斥）。

    会话恒绑定到当前工具上下文；显式传入的 ``session_id`` 必须等于当前
    会话，否则拒绝（不回显真实会话 id，防跨会话探测）。
    """
    ctx = current_tool_context()
    ctx_session = (ctx.session_id or None) if ctx is not None else None
    explicit_value = (explicit or "").strip()
    if explicit_value and ctx_session and explicit_value != ctx_session:
        return None, (
            "拒绝跨会话操作：显式 session_id 与当前会话不一致。"
            "目标提案只能在当前会话内创建。"
        )
    return ctx_session or explicit_value or None, None


def _format_proposal_summary(payload: Dict[str, Any]) -> str:
    """给 LLM 观察结果的紧凑摘要（一行一要点）。"""
    lines = [f"- 目标：{payload.get('name', '')}"]
    if payload.get("contract"):
        filled = [
            f"{k}={str(v)[:60]}"
            for k, v in payload["contract"].items()
            if str(v or "").strip()
        ]
        if filled:
            lines.append("- 契约：" + "；".join(filled))
    checkpoints = payload.get("checkpoints") or []
    if checkpoints:
        lines.append(
            "- 检查点："
            + "；".join(
                str(cp.get("description", ""))[:60] for cp in checkpoints[:5]
            )
        )
    gates = payload.get("quality_gates") or []
    if gates:
        lines.append(
            "- 质量门禁：" + "；".join(str(g.get("command", "")) for g in gates)
        )
    budget = payload.get("budget") or {}
    lines.append(
        f"- 预算：最多 {budget.get('max_rounds')} 轮 / "
        f"{budget.get('max_hours')} 小时 / {budget.get('max_tokens')} tokens"
    )
    window = payload.get("time_window") or {}
    lines.append(
        f"- 时间窗：{window.get('off_peak_start')}–{window.get('off_peak_end')}"
        f"（时区 {window.get('timezone')}）"
    )
    lines.append(
        f"- 触发模式：{payload.get('trigger_mode')}；"
        f"完成后人工验收：{'是' if payload.get('require_acceptance') else '否'}"
    )
    return "\n".join(lines)


class GoalDraftTool(BaseTool):
    """生成「闲时目标」立项提案（不创建目标，等用户确认）。"""

    risk: RiskClass = RiskClass.WRITE_LOCAL

    def __init__(
        self,
        policy: Optional[ToolPolicy] = None,
        proposal_repo_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(policy=policy)
        self.policy = policy or ToolPolicy()
        self._repo_factory = proposal_repo_factory or _default_repo_factory

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="goal_draft",
            description=(
                "为「闲时目标（自主目标）」生成立项提案：目标契约（成果/验收/约束/"
                "边界/停损）、检查点、质量门禁、预算、时间窗与验收模式。本工具只生成"
                "提案、不创建目标——提案以卡片呈现给用户，用户点击「确认立项」后才开始"
                "执行。仅当用户明确要求创建一个闲时目标时调用；常规对话不要调用。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "目标名称（≤200 字）",
                    },
                    "description": {
                        "type": "string",
                        "description": (
                            "目标描述（详细说明要完成什么；≤5000 字）"
                        ),
                    },
                    "contract": {
                        "type": "object",
                        "description": (
                            "完成契约（可整体省略；会话中与用户敲定的关键约束务必写入）"
                        ),
                        "properties": {
                            "outcome": {"type": "string", "description": "成果：要达成什么"},
                            "verification": {"type": "string", "description": "验收依据：怎么验（具体命令/证据）"},
                            "constraints": {"type": "string", "description": "约束：必须遵守（如不联网、只改某目录）"},
                            "boundaries": {"type": "string", "description": "边界：明确不可做"},
                            "stop_when": {"type": "string", "description": "停损条件：何时停止"},
                        },
                    },
                    "checkpoints": {
                        "type": "array",
                        "description": (
                            "可验证检查点（完工判定以它们为准）；每项 "
                            "{type: command|file|code|custom, description, "
                            "verification_command?（type=command 必填）, file_path?（type=file 必填）}"
                        ),
                        "items": {"type": "object"},
                    },
                    "quality_gates": {
                        "type": "array",
                        "description": (
                            "每轮执行后运行的确定性命令（如 pytest -q / ruff check .）；"
                            "每项 {command, max_attempts?, timeout_s?, description?, cwd?}"
                        ),
                        "items": {"type": "object"},
                    },
                    "budget": {
                        "type": "object",
                        "description": "执行预算 {max_rounds?, max_hours?, max_tokens?, stop_on_failure?}",
                    },
                    "time_window": {
                        "type": "object",
                        "description": "闲时时间窗 {off_peak_start?, off_peak_end?, weekends_off_peak?, timezone?}",
                    },
                    "trigger_mode": {
                        "type": "string",
                        "enum": ["immediate", "conditional"],
                        "description": "immediate=到时间窗就跑；conditional=还需满足执行条件",
                    },
                    "execution_conditions": {
                        "type": "array",
                        "description": (
                            "conditional 模式的执行条件；每项 {type: idle|time_window|"
                            "resource|no_active|manual, params}"
                        ),
                        "items": {"type": "object"},
                    },
                    "fresh_context": {
                        "type": "boolean",
                        "description": "每轮只用不可变目标 + 上轮交接（不延续会话历史）",
                    },
                    "require_acceptance": {
                        "type": "boolean",
                        "description": "完成后等待用户验收（默认 true）",
                    },
                    "session_id": {
                        "type": "string",
                        "description": "可选；必须等于当前会话（用于显式拒绝跨会话）",
                    },
                },
                "required": ["name", "description"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        if is_off_peak_turn():
            return ToolResult(
                success=False,
                error="闲时任务的执行轮内不能创建新的闲时目标提案。",
                error_info={
                    "code": "blocked",
                    "message": "off-peak turn cannot draft goals",
                    "retryable": False,
                },
            )

        session_id, session_error = _resolve_context_session(
            kwargs.get("session_id")
        )
        if session_error:
            return ToolResult(
                success=False,
                error=session_error,
                error_info={
                    "code": "permission_denied",
                    "message": session_error,
                    "retryable": False,
                },
            )

        from backend.services.goal_proposal_service import (
            build_proposal_payload,
            store_proposal,
        )

        raw: Dict[str, Any] = {
            "name": kwargs.get("name"),
            "description": kwargs.get("description"),
            "contract": kwargs.get("contract"),
            "checkpoints": kwargs.get("checkpoints"),
            "quality_gates": kwargs.get("quality_gates"),
            "budget": kwargs.get("budget"),
            "time_window": kwargs.get("time_window"),
            "trigger_mode": kwargs.get("trigger_mode") or "immediate",
            "execution_conditions": kwargs.get("execution_conditions"),
            "fresh_context": kwargs.get("fresh_context"),
            "require_acceptance": (
                bool(kwargs["require_acceptance"])
                if kwargs.get("require_acceptance") is not None
                else True  # 对话立项默认人工验收
            ),
            "session_id": session_id,
        }
        try:
            payload = build_proposal_payload(raw)
        except ValueError as exc:
            return ToolResult(
                success=False,
                error=f"提案校验失败: {exc}",
                error_info={
                    "code": "invalid_args",
                    "message": str(exc)[:300],
                    "retryable": True,
                },
            )

        try:
            repo = self._repo_factory()
            row = store_proposal(session_id, payload, proposal_repo=repo)
        except Exception as exc:  # noqa: BLE001 — 落库失败给模型可读错误
            logger.warning("goal_draft store failed: %s", exc)
            return ToolResult(
                success=False,
                error=f"提案保存失败: {exc}",
                error_info={
                    "code": "tool_error",
                    "message": str(exc)[:300],
                    "retryable": True,
                },
            )

        proposal_id = row["id"]
        summary = _format_proposal_summary(payload)
        return ToolResult(
            success=True,
            content={"proposal_id": proposal_id, "proposal": payload},
            output=(
                f"已生成目标立项提案 {proposal_id}（**尚未创建目标**）。\n"
                f"{summary}\n"
                "提案卡已展示给用户：等待用户在提案卡上点击「确认立项」后目标"
                "才会创建并进入闲时调度。确认前不要声称目标已创建或开始执行；"
                "如用户要求修改，重新调用本工具生成新提案。"
            ),
            display={
                "kind": "text",
                "summary": f"目标立项提案：{payload['name']}（待用户确认）",
            },
        )


def extract_proposal_id(result_text: Optional[str]) -> Optional[str]:
    """从工具结果文本中兜底提取提案 ID（渲染端与测试共用）。"""
    if not result_text:
        return None
    match = re.search(PROPOSAL_ID_PATTERN, result_text)
    return match.group(0) if match else None
