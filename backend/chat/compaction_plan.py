"""压缩切点规划（P1）。

把"保留最近 N 条"升级为"保留最近 N 条 + token 预算 + 锚点"：
- token 预算：从尾部向前累计估算，找到保留区起点；
- 锚点：最近一条 user / assistant 消息永远留在保留段，避免摘要吃掉
  当前活跃指令；
- ``keep_recent`` 仍是消息条数地板（预算允许时至少保留这么多条）。
"""

from __future__ import annotations

import os
from typing import Optional, Sequence

from backend.chat.compaction_support import MessageLike, msg_role
from backend.chat.token_estimator import estimate_messages_tokens

DEFAULT_KEEP_RECENT_TOKENS = 12_000
MIN_KEEP_RECENT_TOKENS = 2_000
MAX_KEEP_RECENT_TOKENS = 20_000
ENV_KEEP_RECENT_TOKENS = "SAGE_COMPACT_KEEP_RECENT_TOKENS"


def resolve_keep_recent_tokens(threshold: Optional[int] = None) -> int:
    """保留预算：env > 阈值/5（夹在 [2k, 20k]）> 默认 12k。

    小阈值（测试/小窗口）下 2k 地板可能吞掉整段历史，导致永远无可压缩
    前缀；因此下限同时不超过阈值的三分之一。
    """
    raw = os.environ.get(ENV_KEEP_RECENT_TOKENS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    if threshold and threshold > 0:
        preferred = min(threshold // 5, MAX_KEEP_RECENT_TOKENS)
        floor = min(MIN_KEEP_RECENT_TOKENS, max(1, threshold // 3))
        return max(floor, preferred)
    return DEFAULT_KEEP_RECENT_TOKENS


def _tail_token_cut(messages: Sequence[MessageLike], keep_tokens: int) -> int:
    used = 0
    index = len(messages)
    for i in range(len(messages) - 1, -1, -1):
        used += estimate_messages_tokens([messages[i]])
        if used > keep_tokens:
            break
        index = i
    return index


def _last_role_index(messages: Sequence[MessageLike], role: str) -> Optional[int]:
    for i in range(len(messages) - 1, -1, -1):
        if msg_role(messages[i]) == role:
            return i
    return None


def plan_compaction_cut(
    messages: Sequence[MessageLike],
    keep_recent: int,
    keep_recent_tokens: Optional[int] = None,
) -> int:
    """返回期望切点下标（未做 tool-pairing 平衡），0 表示不压缩。"""
    total = len(messages)
    if total <= 0:
        return 0
    cut = total - max(0, int(keep_recent))
    if keep_recent_tokens and keep_recent_tokens > 0:
        cut = min(cut, _tail_token_cut(messages, int(keep_recent_tokens)))
    for role in ("user", "assistant"):
        anchor = _last_role_index(messages, role)
        if anchor is not None and cut > anchor:
            cut = anchor
    return max(0, min(cut, total))


__all__ = [
    "DEFAULT_KEEP_RECENT_TOKENS",
    "ENV_KEEP_RECENT_TOKENS",
    "plan_compaction_cut",
    "resolve_keep_recent_tokens",
]
