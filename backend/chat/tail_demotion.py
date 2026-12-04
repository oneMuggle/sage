"""M2(v6)：Tail 工具结果降级（Tail Demotion）。

对标 ``hermes-agent`` 的 tail demotion 能力：对保留的最近消息（tail）中
超过 6 轮的旧工具结果，替换为单行恢复提示，在保留 recoverable 引用的同时
大幅减少 token 占用。

设计选择
--------
**只处理 tail 区**：压缩后保留的最近 N 条消息中，工具结果可能仍然很大。
对这些旧工具结果降级，让 LLM 看到"[工具输出已折叠]"而非完整内容，但
保留前 80 字符作为预览，让模型知道工具做了什么。

**不破坏 tool pairing**：只替换 ``role=tool`` 消息的 content，不替换
``role=assistant`` 的 tool_calls。OpenAI API 要求每条 tool 消息必须对应
一条 assistant tool_call —— 降级后配对关系仍然成立。

**轮次计算**：从消息列表末尾向前数，每条 assistant 消息算一轮。工具结果
的"年龄"= 当前轮次 - 该工具结果所在轮次。超过 6 轮视为"旧"。

降级格式
--------
```
[tool_name 输出已折叠 — 原始 1,234 字符。完整内容在会话历史中]
```
或当无法解析 tool_name 时：
```
[工具输出已折叠 — 原始 1,234 字符。完整内容在会话历史中]
```
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from backend.chat.compaction_support import MessageLike, msg_content, msg_field, msg_role
from backend.chat.token_estimator import estimate_messages_tokens

logger = logging.getLogger(__name__)

#: 默认降级配置
DEFAULT_STALE_ROUNDS_THRESHOLD = 6
DEFAULT_KEEP_HEAD_CHARS = 80
DEFAULT_RECOVERY_HINT = "[工具输出已折叠。如需完整内容，可用 read_spill 读取溢出存档，或用 session_search 检索历史对话]"


@dataclass(frozen=True)
class DemotionConfig:
    """工具结果降级配置。

    Attributes:
        stale_rounds_threshold: 超过多少轮视为"旧"工具结果。
        keep_head_chars: 保留原始内容的前 N 个字符作为预览。
        recovery_hint: 降级后的恢复提示模板。
    """

    stale_rounds_threshold: int = DEFAULT_STALE_ROUNDS_THRESHOLD
    keep_head_chars: int = DEFAULT_KEEP_HEAD_CHARS
    recovery_hint: str = DEFAULT_RECOVERY_HINT


def _count_rounds_from_tail(messages: Sequence[MessageLike]) -> List[int]:
    """从消息列表末尾向前数，每条消息所在的轮次。

    轮次定义：从 0 开始，每条 assistant 消息算一轮。user/tool 消息不算轮次，
    但继承当前轮次编号。

    Returns:
        与 messages 等长的列表，第 i 个元素 = messages[i] 所在的轮次
        （0 = 最近一轮，数字越大越旧）。
    """
    rounds = [0] * len(messages)
    current_round = 0
    for i in range(len(messages) - 1, -1, -1):
        role = msg_role(messages[i])
        if role == "assistant":
            current_round += 1
        rounds[i] = current_round
    return rounds


def _extract_tool_name(msg: MessageLike) -> str:
    """尝试从 tool 消息中提取工具名称。

    优先从 tool_call_id 推导（格式通常是 "tool_name_call_xxx"），
    失败时返回空串。
    """
    tool_call_id = str(msg_field(msg, "tool_call_id") or "")
    if not tool_call_id:
        return ""
    # tool_call_id 格式："{tool_name}_call_{uuid}" 或 "{tool_name}_{uuid}"
    # 取第一个下划线前的部分作为工具名
    parts = tool_call_id.split("_")
    if len(parts) >= 2:
        return parts[0]
    return ""


def _format_demoted_content(
    original_content: str,
    tool_name: str,
    config: DemotionConfig,
) -> str:
    """格式化降级后的工具结果内容。

    保留前 keep_head_chars 个字符作为预览，后接恢复提示。
    """
    char_count = len(original_content)
    preview = original_content[: config.keep_head_chars]
    if char_count > config.keep_head_chars:
        preview += "..."

    if tool_name:
        return (
            f"[{tool_name} 输出已折叠 — 原始 {char_count} 字符。"
            f"预览：{preview}。{config.recovery_hint}]"
        )
    return (
        f"[工具输出已折叠 — 原始 {char_count} 字符。"
        f"预览：{preview}。{config.recovery_hint}]"
    )


def demote_stale_tail_tools(
    messages: Sequence[MessageLike],
    tail_start: int,
    current_round: int,
    config: Optional[DemotionConfig] = None,
) -> Tuple[List[MessageLike], int]:
    """对 tail 区中过期工具结果做降级。

    Args:
        messages: 完整消息列表（可以是 ORM 对象或 dict）。
        tail_start: tail 区起始索引（之前的消息不动）。
        current_round: 当前轮次（从 0 计数）。
        config: 降级配置。None 时使用默认配置。

    Returns:
        ``(new_messages, saved_tokens)``：
        - new_messages: 降级后的消息列表（与输入等长，tail_start 之前的消息不变）。
        - saved_tokens: 降级节省的 token 数（估算）。

    Note:
        只处理 ``role=tool`` 且距当前轮次 > stale_rounds_threshold 的消息。
        其他消息原样保留。
    """
    if config is None:
        config = DemotionConfig()

    if tail_start < 0 or tail_start >= len(messages):
        return list(messages), 0

    # 计算每条消息的轮次
    rounds = _count_rounds_from_tail(messages)

    new_messages = list(messages)
    saved_tokens = 0
    demoted_count = 0

    for i in range(tail_start, len(messages)):
        msg = messages[i]
        role = msg_role(msg)
        if role != "tool":
            continue

        msg_round = rounds[i]
        age = current_round - msg_round
        if age <= config.stale_rounds_threshold:
            continue

        # 降级这条工具结果
        original_content = msg_content(msg)
        if not original_content or len(original_content) < config.keep_head_chars * 2:
            # 内容太短，降级收益不大，跳过
            continue

        tool_name = _extract_tool_name(msg)
        demoted_content = _format_demoted_content(original_content, tool_name, config)

        # 创建新消息（不修改原对象）
        if isinstance(msg, dict):
            new_msg = dict(msg)
            new_msg["content"] = demoted_content
        else:
            # ORM 对象 —— 不能直接修改，创建浅拷贝
            try:
                new_msg = type(msg)(**{**msg.__dict__, "content": demoted_content})
            except Exception:
                logger.debug(
                    "tail demotion: 无法创建消息副本（idx=%d），跳过", i
                )
                continue

        # 估算节省的 token
        original_tokens = estimate_messages_tokens([msg])
        demoted_tokens = estimate_messages_tokens([new_msg])
        saved = max(0, original_tokens - demoted_tokens)

        new_messages[i] = new_msg
        saved_tokens += saved
        demoted_count += 1

    if saved_tokens > 0:
        logger.info(
            "tail demotion: 降级 %d 条旧工具结果，节省 ~%d tokens",
            demoted_count,
            saved_tokens,
        )

    return new_messages, saved_tokens


__all__ = [
    "DEFAULT_KEEP_HEAD_CHARS",
    "DEFAULT_RECOVERY_HINT",
    "DEFAULT_STALE_ROUNDS_THRESHOLD",
    "DemotionConfig",
    "demote_stale_tail_tools",
]
