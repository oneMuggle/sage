"""Tool 配对平衡 (M2，上下文管理优化方案)。

保证任何截断/压缩操作都不会破坏 ``assistant(tool_calls) <-> tool`` 配对。

问题背景
--------
OpenAI 兼容 API 要求：每条 ``role="tool"`` 消息必须对应一条更早的
``assistant`` 消息里的 tool_call（按 ``tool_call_id`` 匹配）。若截断把
assistant 的 tool_calls 丢掉、却留下 tool 结果，API 直接 400。

参考实现：``deepseek-harness`` 的 ``packages/compaction/compaction/src/tool-pairing.ts``。

算法
----
在候选切割点 ``cut``（保留 ``messages[cut:]``）上，配对平衡当且仅当：

1. **无悬挂调用** ---- ``messages[:cut]`` 中发出的 tool_call 全部在
   ``messages[:cut]`` 内收到结果；
2. **无孤儿结果** ---- ``messages[cut:]`` 中的 tool 结果，其对应调用也在
   ``messages[cut:]`` 内。

不满足时把切割点向前（更早）移动，直到平衡。整段都无法平衡时返回 0
（宁可不截断，也不产出结构非法的请求）。

标识策略
--------
优先用 ``tool_call_id`` 精确匹配；当调用或结果缺失 id（部分上游只写
``role="tool"`` 不写 id）时降级为计数配对（发出数 - 收到数）。
"""

from __future__ import annotations

import logging
from typing import Any, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)


def _get(msg: Any, key: str) -> Any:
    """读取 dict / 对象的字段，兼容两种消息形态。"""
    if isinstance(msg, dict):
        return msg.get(key)
    return getattr(msg, key, None)


def _call_ids(msg: Any) -> Set[str]:
    """提取消息发出的 tool_call id 集合。"""
    calls = _get(msg, "tool_calls")
    if not calls:
        return set()
    ids: Set[str] = set()
    for call in calls:
        if isinstance(call, dict):
            cid = call.get("id")
        else:
            cid = getattr(call, "id", None)
        if cid:
            ids.add(str(cid))
    return ids


def _result_id(msg: Any) -> Optional[str]:
    """提取 tool 结果消息对应的 call id。"""
    rid = _get(msg, "tool_call_id")
    return str(rid) if rid else None


def _has_calls(msg: Any) -> bool:
    return bool(_get(msg, "tool_calls"))


def _is_tool_result(msg: Any) -> bool:
    if _get(msg, "role") == "tool":
        return True
    return _result_id(msg) is not None


def _use_id_matching(messages: Sequence[Any]) -> bool:
    """判断能否用 id 精确配对。

    要求：所有发出 tool_call 的消息都有 id，且所有 tool 结果消息都有 id。
    否则退化为计数配对。
    """
    for msg in messages:
        if _has_calls(msg) and not _call_ids(msg):
            return False
        if _is_tool_result(msg) and not _result_id(msg):
            return False
    return True


def _prefix_sets(messages: Sequence[Any]) -> Tuple[List[Set[str]], List[Set[str]]]:
    """计算前缀集合：``calls_prefix[i]`` = 前 i 条消息发出的 call id 并集。"""
    calls_prefix: List[Set[str]] = [set()]
    results_prefix: List[Set[str]] = [set()]
    for msg in messages:
        calls_prefix.append(calls_prefix[-1] | _call_ids(msg))
        rid = _result_id(msg)
        results_prefix.append(results_prefix[-1] | ({rid} if rid else set()))
    return calls_prefix, results_prefix


def _count_pending(messages: Sequence[Any], cut: int) -> int:
    """计数配对：``messages[:cut]`` 中未收到结果的 tool_call 数。"""
    pending = 0
    for msg in messages[:cut]:
        if _has_calls(msg):
            pending += len(_get(msg, "tool_calls") or [])
        elif _is_tool_result(msg):
            pending -= 1
    return pending


def find_balanced_cut(messages: Sequence[Any], min_keep_from: int) -> int:
    """找到配对平衡的切割点。

    Args:
        messages: 消息序列（dict 或对象）
        min_keep_from: 期望的最早保留位置（含）。返回值 ``>= min_keep_from``
            仅当该位置本身平衡；否则向前回退到最近平衡点。

    Returns:
        平衡切割点（``messages[cut:]`` 是自洽的保留区）。
        整段无法平衡时返回 ``0``（等于不截断）。
    """
    n = len(messages)
    if min_keep_from <= 0:
        return 0
    if min_keep_from >= n:
        return n

    if _use_id_matching(messages):
        calls_prefix, results_prefix = _prefix_sets(messages)
        all_calls = calls_prefix[n]
        all_results = results_prefix[n]

        def balanced(cut: int) -> bool:
            # 1. 无悬挂调用：cut 之前发出的调用必须在 cut 之前收到结果
            if calls_prefix[cut] - results_prefix[cut]:
                return False
            # 2. 无孤儿结果：cut 之后的结果，其调用必须在 cut 之后
            late_results = all_results - results_prefix[cut]
            early_calls = all_calls - calls_prefix[cut]
            if late_results - early_calls:
                return False
            return True
    else:

        def balanced(cut: int) -> bool:
            return _count_pending(messages, cut) == 0

    for cut in range(min_keep_from, 0, -1):
        if balanced(cut):
            return cut
    logger.debug("tool pairing: no balanced cut found, disabling truncation")
    return 0


def is_balanced(messages: Sequence[Any]) -> bool:
    """整段消息是否配对平衡（无悬挂调用、无孤儿结果）。"""
    return find_balanced_cut(messages, 0) == 0 and _count_pending(messages, len(messages)) == 0


def count_unpaired(messages: Sequence[Any]) -> int:
    """统计未配对的 tool 调用数（诊断用）。"""
    if _use_id_matching(messages):
        calls, results = _prefix_sets(messages)
        return len(calls[len(messages)] - results[len(messages)])
    return max(0, _count_pending(messages, len(messages)))


__all__ = [
    "count_unpaired",
    "find_balanced_cut",
    "is_balanced",
]
