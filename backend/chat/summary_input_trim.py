# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""摘要输入裁剪阶梯（P2-B，minimax Htrim / Hall 的 sage 化）。

``compact_messages_with_prefix`` 有输入上限（默认 60k token）；超限时
此前直接退回字符串采样路径。本模块提供两级确定性裁剪，让"复用真实
前缀"的摘要路径在更长的历史上仍可用：

- ``trim_tool_results``（Htrim）：较早 70% 消息里的工具结果替换为占位，
  最近 30% 原样保留；
- ``clear_all_tool_results``（Hall）：全部工具结果替换为占位。

只影响**摘要请求的输入视图**：条数 / 顺序 / role / tool_call_id /
assistant tool_calls 全部不变，落盘与 removed_count 仍基于原始消息。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Sequence

logger = logging.getLogger(__name__)

#: 工具结果占位（明确标注，避免摘要模型把占位当成真实内容）
TRIMMED_TOOL_PLACEHOLDER = "[工具结果已在摘要输入中裁剪]"
#: Htrim 默认保留的最近消息比例
DEFAULT_RETAIN_RECENT_RATIO = 0.30


def _message_dict(msg: Any) -> Dict[str, Any]:
    """把 dict / ORM 行归一成摘要请求可用的 dict（保留工具配对字段）。"""
    if isinstance(msg, dict):
        return dict(msg)
    data: Dict[str, Any] = {
        "role": str(getattr(msg, "role", "") or ""),
        "content": getattr(msg, "content", ""),
    }
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        data["tool_calls"] = tool_calls
    tool_call_id = getattr(msg, "tool_call_id", None)
    if tool_call_id:
        data["tool_call_id"] = tool_call_id
    return data


def _is_tool_message(msg: Any) -> bool:
    role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", "")
    return str(role or "") == "tool"


def _with_placeholder(msg: Any) -> Dict[str, Any]:
    data = _message_dict(msg)
    data["content"] = TRIMMED_TOOL_PLACEHOLDER
    return data


def trim_tool_results(
    messages: Sequence[Any],
    *,
    retain_recent_ratio: float = DEFAULT_RETAIN_RECENT_RATIO,
) -> List[Dict[str, Any]]:
    """Htrim：较早部分的消息工具结果替换为占位，最近部分原样保留。"""
    total = len(messages)
    ratio = min(max(float(retain_recent_ratio), 0.0), 1.0)
    cutoff = max(0, int(total * (1.0 - ratio)))
    result: List[Dict[str, Any]] = []
    for index, msg in enumerate(messages):
        if index < cutoff and _is_tool_message(msg):
            result.append(_with_placeholder(msg))
        else:
            result.append(_message_dict(msg))
    return result


def clear_all_tool_results(messages: Sequence[Any]) -> List[Dict[str, Any]]:
    """Hall：全部工具结果内容替换为占位。"""
    result: List[Dict[str, Any]] = []
    for msg in messages:
        if _is_tool_message(msg):
            result.append(_with_placeholder(msg))
        else:
            result.append(_message_dict(msg))
    return result


def prefix_summary_candidates(
    messages: Sequence[Any], limit_tokens: int
) -> List[List[Dict[str, Any]]]:
    """P2-B: H0 → Htrim → Hall 前缀候选（仅返回 ≤ 上限的候选）。

    Returns:
        候选列表（0 或 1 个）；空列表表示原消息与两级裁剪都超过摘要
        输入上限，调用方应退回字符串采样路径。
    """
    from backend.chat.token_estimator import estimate_messages_tokens

    if limit_tokens <= 0:
        return [list(messages)]
    if estimate_messages_tokens(messages) <= limit_tokens:
        return [list(messages)]
    trimmed = trim_tool_results(messages)
    trimmed_tokens = estimate_messages_tokens(trimmed)
    if trimmed_tokens <= limit_tokens:
        logger.info(
            "摘要输入 Htrim 裁剪后复用前缀：%d → %d tok (limit %d)",
            estimate_messages_tokens(messages),
            trimmed_tokens,
            limit_tokens,
        )
        return [trimmed]
    cleared = clear_all_tool_results(messages)
    cleared_tokens = estimate_messages_tokens(cleared)
    if cleared_tokens <= limit_tokens:
        logger.info(
            "摘要输入 Hall 清理后复用前缀：%d → %d tok (limit %d)",
            estimate_messages_tokens(messages),
            cleared_tokens,
            limit_tokens,
        )
        return [cleared]
    logger.info(
        "摘要输入裁剪后仍超上限（Htrim %d / Hall %d > %d），改用字符串路径",
        trimmed_tokens,
        cleared_tokens,
        limit_tokens,
    )
    return []


__all__ = [
    "DEFAULT_RETAIN_RECENT_RATIO",
    "TRIMMED_TOOL_PLACEHOLDER",
    "clear_all_tool_results",
    "prefix_summary_candidates",
    "trim_tool_results",
]
