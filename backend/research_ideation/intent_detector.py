"""意图检测器（LLM 分类：exploring / converging）。

每 3 轮对话由 ResearchIdeationAgent 调用一次，判断用户是继续探索还是已收敛。
单向棘轮：exploring → converging 可以转换，converging → exploring 不会发生。
"""

from __future__ import annotations

import json
import logging
from typing import List

from backend.core.legacy.llm_client import LLMClient, LLMResponse
from backend.research_ideation.models import IdeationTurn, UserIntent

log = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "你是一个研究意图分类器。根据最近的对话，判断用户当前处于哪种状态：\n"
    "- exploring：仍在探索，尚未确定具体方向\n"
    "- converging：已有明确方向，正在收敛到具体研究问题\n\n"
    "只输出一个 JSON 对象，格式：{\"intent\": \"exploring\" 或 \"converging\"}\n"
    "不要输出其他内容。"
)


async def detect_intent(
    llm_client: LLMClient,
    turns: List[IdeationTurn],
    current_status: UserIntent,
) -> UserIntent:
    """基于最近对话判断用户意图。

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
        detected = parsed.get("intent", "")
    except (json.JSONDecodeError, AttributeError):
        log.warning("intent detector failed to parse LLM response: %r", response.content)
        return current_status

    if detected == "converging" and current_status == UserIntent.EXPLORING:
        return UserIntent.CONVERGING
    return current_status
