"""意图检测器（LLM 分类：exploring / converging，配 4 项收敛判据信号）。

每 3 轮对话由 ResearchIdeationAgent 调用一次，判断用户是继续探索还是已收敛。
判据（对标 ARS Socratic convergence criteria）：rq_clear / falsification_ready /
direction_settled / scope_bounded，≥3 项为真即判收敛；LLM 未返回 signals 时
回退旧的 intent 字符串语义。
单向棘轮：exploring → converging 可以转换，converging → exploring 不会发生。
"""

from __future__ import annotations

import json
import logging
from typing import Any, List

from backend.core.legacy.llm_client import LLMClient, LLMResponse
from backend.research_ideation.models import IdeationTurn, UserIntent

log = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "你是一个研究意图分类器。根据最近的对话，判断用户当前处于哪种状态，"
    "并按 4 项收敛判据打分：\n"
    "- exploring：仍在探索，尚未确定具体方向\n"
    "- converging：已有明确方向，正在收敛到具体研究问题\n\n"
    "收敛判据（signals，各 true/false）：\n"
    "- rq_clear：研究问题已具体、可检验（而非模糊兴趣）\n"
    "- falsification_ready：已有可证伪的预期（最小实验 / 指标 / 预期方向）\n"
    "- direction_settled：用户的方向与排除方向已明确\n"
    "- scope_bounded：研究范围边界清晰（不贪大求全）\n\n"
    '只输出一个 JSON 对象，格式：{"intent": "exploring 或 converging", '
    '"signals": {"rq_clear": true, "falsification_ready": true, '
    '"direction_settled": true, "scope_bounded": true}}\n'
    "不要输出其他内容。"
)

_SIGNAL_KEYS = (
    "rq_clear",
    "falsification_ready",
    "direction_settled",
    "scope_bounded",
)
_CONVERGE_MIN_SIGNALS = 3


def _as_bool(value: Any) -> bool:
    """LLM 可能把布尔写成字符串（"true"/"false"），按语义还原。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


async def detect_intent(
    llm_client: LLMClient,
    turns: List[IdeationTurn],
    current_status: UserIntent,
) -> UserIntent:
    """基于最近对话与 4 项收敛判据判断用户意图。

    Args:
        llm_client: 用于调 LLM 的客户端
        turns: 当前全部对话轮次
        current_status: 当前状态（用于棘轮约束）

    Returns:
        新的 UserIntent（可能保持 current_status，也可能升级）
    """
    recent = turns[-6:]
    conversation_text = "\n".join(
        f"{'用户' if t.role == 'user' else '导师'}: {t.content}" for t in recent
    )

    response: LLMResponse = await llm_client.chat(
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": conversation_text},
        ]
    )

    try:
        parsed = json.loads(response.content.strip())
    except (json.JSONDecodeError, AttributeError):
        log.warning("intent detector failed to parse LLM response: %r", response.content)
        return current_status
    if not isinstance(parsed, dict):
        return current_status

    signals = parsed.get("signals")
    if isinstance(signals, dict) and signals:
        met = sum(1 for key in _SIGNAL_KEYS if _as_bool(signals.get(key, False)))
        detected_converging = met >= _CONVERGE_MIN_SIGNALS
    else:
        detected_converging = parsed.get("intent", "") == "converging"

    if detected_converging and current_status == UserIntent.EXPLORING:
        return UserIntent.CONVERGING
    return current_status
