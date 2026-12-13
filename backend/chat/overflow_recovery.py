"""溢出恢复（Overflow Recovery）。

当 provider 返回 CONTEXT_OVERFLOW 错误（HTTP 400/413 命中溢出特征串）时，
在重试前自动执行激进压缩，让消息列表 fit 进上下文窗口。

策略（对标 deepseek-harness compaction-basic overflow recovery）：
1. 激进工具结果剪枝（head 256 + tail 128 chars，比正常 pruning 更激进）
2. 从最旧消息开始逐条 shadow，直到压力降至 target_pressure
3. 保留最近 retain_ratio 比例的原文（比正常压缩更少）
4. tool-pairing 安全：不在 tool_call/tool 对中间切割

本模块对消息列表保持**纯函数**语义：输入 list → 输出新 list，不修改原始对象。
落盘由调用方（API 路由层）负责。
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.chat.token_estimator import estimate_messages_tokens
from backend.chat.tool_pairing import find_balanced_cut

logger = logging.getLogger(__name__)

#: 溢出恢复时的激进剪枝参数（比 microcompact 的常规剪枝更激进）
_OVERFLOW_PRUNE_HEAD_CHARS = 256
_OVERFLOW_PRUNE_TAIL_CHARS = 128
_OVERFLOW_PRUNE_SENTINEL = "[溢出恢复：工具结果已大幅缩减]"

#: 媒体块类型（与 token_estimator / strip_media_for_retry 同口径）
_MEDIA_PART_TYPES = frozenset(("image", "image_url", "input_image", "video"))

#: P2-E: 纯媒体消息被剥离后的文本占位（避免空 content 被 provider 拒绝）
_MEDIA_STRIP_PLACEHOLDER = "[媒体内容已在溢出恢复中移除]"

#: 目标压力：恢复后希望降到窗口的此比例
_OVERFLOW_TARGET_PRESSURE = 0.60

#: 保留最近消息的最小比例（比正常 DEFAULT_RETAIN_RATIO=0.16 更少）
_OVERFLOW_RETAIN_RATIO = 0.10

#: 绝对保留的最近消息条数（无论如何不 shadow 这些）
_OVERFLOW_MIN_KEEP_RECENT = 4


def _is_tool_result(msg: Dict[str, Any]) -> bool:
    """判断消息是否为工具结果（role=tool 或 assistant 含 tool_calls）。"""
    role = msg.get("role", "")
    if role == "tool":
        return True
    if role == "assistant" and msg.get("tool_calls"):
        return True
    return False


def request_digest(
    messages: Sequence[Any], tools: Optional[Sequence[Any]] = None
) -> str:
    """请求 payload 的稳定摘要（P1-B：字节相同重发拒绝）。

    对消息与工具声明做规范化 JSON 序列化后取 sha256。仅用于比较两次请求
    是否完全相同——不落库、不写日志，避免任何内容外泄。
    """
    payload = {"messages": list(messages), "tools": list(tools or [])}
    blob = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(blob.encode("utf-8", errors="replace")).hexdigest()


def _prune_tool_result(msg: Dict[str, Any]) -> Dict[str, Any]:
    """对工具结果消息做激进剪枝，返回新 dict（不修改原对象）。"""
    content = msg.get("content", "")
    if not isinstance(content, str):
        return dict(msg)
    total_len = len(content)
    cutoff = _OVERFLOW_PRUNE_HEAD_CHARS + _OVERFLOW_PRUNE_TAIL_CHARS + 64
    if total_len <= cutoff:
        return dict(msg)
    head = content[:_OVERFLOW_PRUNE_HEAD_CHARS]
    tail = content[-_OVERFLOW_PRUNE_TAIL_CHARS:]
    omitted = total_len - _OVERFLOW_PRUNE_HEAD_CHARS - _OVERFLOW_PRUNE_TAIL_CHARS
    new_content = (
        f"{head}\n{_OVERFLOW_PRUNE_SENTINEL}\n"
        f"…（省略 {omitted} 字符）…\n{tail}"
    )
    result = dict(msg)
    result["content"] = new_content
    return result


def aggressive_prune(
    messages: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int]:
    """对所有工具结果消息做激进剪枝。

    Returns:
        (新消息列表, 估算节省 token 数)
    """
    before_tokens = estimate_messages_tokens(messages)
    pruned: List[Dict[str, Any]] = []
    for msg in messages:
        if _is_tool_result(msg):
            pruned.append(_prune_tool_result(msg))
        else:
            pruned.append(dict(msg))
    after_tokens = estimate_messages_tokens(pruned)
    saved = max(0, before_tokens - after_tokens)
    return pruned, saved


def shadow_oldest(
    messages: Sequence[Dict[str, Any]],
    effective_window: int,
    target_pressure: float = _OVERFLOW_TARGET_PRESSURE,
    retain_ratio: float = _OVERFLOW_RETAIN_RATIO,
    min_keep_recent: int = _OVERFLOW_MIN_KEEP_RECENT,
) -> Tuple[List[Dict[str, Any]], int]:
    """从最旧消息开始逐条 shadow，直到压力降至 target_pressure。

    使用 ``find_balanced_cut`` 确保切割点不在 tool_call/tool 对中间。
    system 消息（系统提示词）始终保留。

    Returns:
        (新消息列表, shadow 的消息条数)
    """
    if effective_window <= 0:
        return list(messages), 0

    # 分离 leading system 消息和 body
    leading: List[Dict[str, Any]] = []
    body: List[Dict[str, Any]] = []
    found_body = False
    for msg in messages:
        if not found_body and msg.get("role") == "system":
            leading.append(msg)
        else:
            found_body = True
            body.append(msg)

    if not body:
        return list(messages), 0

    n = len(body)
    if n <= min_keep_recent:
        return list(messages), 0

    # 期望保留的最小条数（从尾部数）
    min_retain = max(min_keep_recent, int(n * retain_ratio))
    min_cut_from = n - min_retain
    if min_cut_from <= 0:
        return list(messages), 0

    # 用 find_balanced_cut 找安全切割点
    actual_cut = find_balanced_cut(body, min_cut_from)
    if actual_cut <= 0:
        return list(messages), 0

    retained_body = body[actual_cut:]
    shadowed_count = actual_cut

    # 注入续接说明
    notice: Dict[str, Any] = {
        "role": "user",
        "content": "[上下文溢出恢复：早期消息已被压缩，保留最近对话]",
    }
    return leading + [notice] + retained_body, shadowed_count


def compact_for_overflow(
    messages: Sequence[Dict[str, Any]],
    effective_window: int,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """溢出恢复入口：先激进剪枝，再 shadow 最旧消息。

    Args:
        messages: 当前消息列表（不修改）
        effective_window: 有效上下文窗口大小（token 数）

    Returns:
        (压缩后消息列表, 恢复报告 dict)

    报告结构::

        {
            "pruned_saved_tokens": 1200,   # 剪枝节省的估算 token
            "shadowed_messages": 8,         # shadow 的消息条数
            "final_tokens": 18000,          # 压缩后估算 token
            "pressure_after": 0.56,         # 压缩后压力
        }
    """
    if not messages:
        return [], {
            "pruned_saved_tokens": 0,
            "shadowed_messages": 0,
            "final_tokens": 0,
            "pressure_after": 0.0,
        }

    # Phase 1: 激进剪枝
    pruned, pruned_saved = aggressive_prune(messages)
    logger.info(
        "overflow recovery: aggressive_prune saved ~%d tokens (%d messages)",
        pruned_saved,
        len(messages),
    )

    # Phase 2: shadow 最旧消息
    result, shadowed_count = shadow_oldest(pruned, effective_window)
    final_tokens = estimate_messages_tokens(result)
    pressure_after = (final_tokens / effective_window) if effective_window > 0 else 0.0

    logger.info(
        "overflow recovery: shadowed %d messages, final ~%d tokens, pressure=%.2f",
        shadowed_count,
        final_tokens,
        pressure_after,
    )

    report = {
        "pruned_saved_tokens": pruned_saved,
        "shadowed_messages": shadowed_count,
        "final_tokens": final_tokens,
        "pressure_after": pressure_after,
    }
    return result, report


def usage_prompt_tokens(usage: Optional[Dict[str, Any]]) -> int:
    """从 provider usage 字典提取"本次输入实际占用的 token 数"（v7 P0-4a）。

    口径优先级：
    - OpenAI 系：``prompt_tokens``（已含缓存命中部分）
    - Anthropic 原生 / 兼容网关：``input_tokens`` + ``cache_read_input_tokens``
      （Anthropic 的 input_tokens 不含缓存读取部分）
    - DeepSeek：``prompt_tokens``（其 usage 同时给出 prompt_cache_hit_tokens，
      已包含在 prompt_tokens 中，不再重复相加）

    静默溢出检测用它回答"provider 认为这次输入到底多大"——某些上游在
    接近/超过窗口时仍返回成功（静默截断），只看本地估算会漏判。
    """
    if not isinstance(usage, dict):
        return 0
    prompt = usage.get("prompt_tokens")
    if isinstance(prompt, (int, float)) and prompt > 0:  # noqa: UP038 — py38 运行期 isinstance 不支持 X | Y
        return int(prompt)
    input_tokens = usage.get("input_tokens")
    cache_read = usage.get("cache_read_input_tokens")
    total = 0
    if isinstance(input_tokens, (int, float)) and input_tokens > 0:  # noqa: UP038 — py38 运行期 isinstance 不支持 X | Y
        total += int(input_tokens)
    if isinstance(cache_read, (int, float)) and cache_read > 0:  # noqa: UP038 — py38 运行期 isinstance 不支持 X | Y
        total += int(cache_read)
    return total


def contains_media(messages: Sequence[Dict[str, Any]]) -> bool:
    """消息列表是否包含图片/视频块（P2-A：溢出时优先剥离媒体）。

    只探测 content 数组中的媒体块；字符串内容/非 dict 条目一律跳过。
    """
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") in _MEDIA_PART_TYPES:
                return True
    return False


def strip_media_for_retry(
    messages: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """移除消息列表中的所有媒体块（图片/视频），保留文本（v7 P0-5）。

    用于溢出恢复重试前降低请求体积。媒体块是上下文窗口的重量级消耗
    （单张图片 ~1000 token），移除后可能让原本超限的请求 fit 进窗口。

    Args:
        messages: 消息列表（不修改原列表）

    Returns:
        新消息列表，媒体块已移除
    """
    if not messages:
        return []

    media_types = _MEDIA_PART_TYPES
    result: List[Dict[str, Any]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            result.append(msg)
            continue

        content = msg.get("content")
        if not isinstance(content, list):
            # 字符串内容或其他格式，原样保留
            result.append(dict(msg))
            continue

        # 过滤掉媒体块
        filtered_parts = [
            part for part in content
            if not (isinstance(part, dict) and part.get("type") in media_types)
        ]
        if content and not filtered_parts:
            # P2-E: 纯媒体消息剥离后保留文本占位 —— 空 content 列表会被
            # 部分 provider 拒绝（400），也让模型知道媒体曾存在。
            filtered_parts = [
                {"type": "text", "text": _MEDIA_STRIP_PLACEHOLDER}
            ]

        new_msg = dict(msg)
        new_msg["content"] = filtered_parts
        result.append(new_msg)

    return result

