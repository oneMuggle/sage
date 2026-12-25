"""§251 (2026-12-25): chat NDJSON 流 delta 合批（16–30ms 窗口 / 4KB 上限 / barrier）。

背景：§246 P0 已在渲染层做 50ms 合批（streamDeltaCoalescer），但后端
``GET /api/v1/chat/stream/{id}`` 的 attach 生成器仍每个 token chunk 写一行
NDJSON（每行经 Electron relay 一次 webContents.send）。本模块在事件生成器
出口把连续增量事件合并成更少的事件：

- 仅合并**结构完全一致**（state / iteration / step_index / agent_id 及额外键
  逐项相等）的连续增量：``content_delta``（拼 content）、``reasoning_delta`` /
  ``reasoning``（拼 reasoning）、``tool_call_delta``（同 index 拼
  arguments_delta，id / name 只在缺失侧增补 —— 对齐渲染端
  ``applyToolCallArgsDelta`` 语义）；
- 非增量 / 不可合并事件前先 flush 缓冲（**barrier**）—— 与逐条投递的事件顺序
  完全等价；
- 窗口 24ms（16–30ms 区间中值）从首条增量起算；累积载荷 ≥ 4096 字符立即 flush；
- 事件形状不变（``AgentEvent.to_dict()`` 同字段），渲染层零改动。

Python 3.8 兼容（release/win7）：``from __future__ import annotations`` + typing
泛型，不使用 3.9+ 内置泛型运行时下标。
"""
from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator, Callable, Dict, Optional, Set

#: 合批窗口（ms）。16–30ms 区间中值（ZCode 16ms / openclaw 30ms）。
CHAT_STREAM_BATCH_WINDOW_MS = 24

#: 单批增量载荷上限（content + reasoning + tool args 字符数）。超过立即 flush。
CHAT_STREAM_BATCH_MAX_CHARS = 4096

#: attach 端点空闲轮询间隔（无事件时检查 producer 是否已结束）。
CHAT_STREAM_ATTACH_IDLE_TIMEOUT_S = 1.0

_CONTENT_FIELDS: Dict[str, str] = {
    "content_delta": "content",
    "reasoning_delta": "reasoning",
    "reasoning": "reasoning",
}
_TOOL_DELTA_STATE = "tool_call_delta"
_DELTA_STATES: Set[str] = set(_CONTENT_FIELDS) | {_TOOL_DELTA_STATE}
_TOOL_DELTA_KEYS: Set[str] = {"index", "id", "name", "arguments_delta"}


def delta_payload_chars(event: Dict[str, Any]) -> int:
    """单事件的增量载荷字符数（content / reasoning / tool_call_delta.arguments_delta）。"""
    state = event.get("state")
    field = _CONTENT_FIELDS.get(state) if isinstance(state, str) else None
    if field is not None:
        value = event.get(field)
        return len(value) if isinstance(value, str) else 0
    if state == _TOOL_DELTA_STATE:
        delta = event.get("tool_call_delta")
        if isinstance(delta, dict):
            args = delta.get("arguments_delta")
            return len(args) if isinstance(args, str) else 0
    return 0


def _structurally_equal_without(
    prev: Dict[str, Any], nxt: Dict[str, Any], payload_key: str
) -> bool:
    """去掉增量载荷字段后，两事件的键集合与值逐项相等。"""
    prev_keys = set(prev) - {payload_key}
    nxt_keys = set(nxt) - {payload_key}
    if prev_keys != nxt_keys:
        return False
    return all(prev[key] == nxt[key] for key in prev_keys)


def _merge_tool_call_delta(
    prev_delta: Any, next_delta: Any
) -> Optional[Dict[str, Any]]:
    """合并两条 tool_call_delta 载荷（同 index；id/name 只增补不覆盖）。"""
    if not isinstance(prev_delta, dict) or not isinstance(next_delta, dict):
        return None
    prev_index = prev_delta.get("index")
    if prev_index is None or prev_index != next_delta.get("index"):
        return None
    prev_extra = {k: v for k, v in prev_delta.items() if k not in _TOOL_DELTA_KEYS}
    next_extra = {k: v for k, v in next_delta.items() if k not in _TOOL_DELTA_KEYS}
    if prev_extra != next_extra:
        return None
    # 畸形载荷（非 str 的 id/name/arguments_delta）不合并 → barrier 原样发出
    for key in ("id", "name", "arguments_delta"):
        for delta in (prev_delta, next_delta):
            value = delta.get(key)
            if value is not None and not isinstance(value, str):
                return None
    prev_args = prev_delta.get("arguments_delta") or ""
    next_args = next_delta.get("arguments_delta") or ""
    merged = dict(prev_delta)
    merged["arguments_delta"] = prev_args + next_args
    if not merged.get("id") and next_delta.get("id"):
        merged["id"] = next_delta["id"]
    if not merged.get("name") and next_delta.get("name"):
        merged["name"] = next_delta["name"]
    return merged


def merge_delta_event(  # noqa: PLR0911 — 结构/载荷校验分支显式早返（不可合并即 barrier），扁平更直读
    prev: Optional[Dict[str, Any]], nxt: Any
) -> Optional[Dict[str, Any]]:
    """尝试把 ``nxt`` 合并进 ``prev`` 待发增量。

    返回合并后的事件（**不修改输入**）；不可合并（非增量 / 结构不一致 /
    载荷非法）返回 ``None`` —— 调用方应先 flush ``prev`` 再把 ``nxt`` 原样
    发出（barrier），保持逐条投递的顺序语义。
    """
    if not isinstance(nxt, dict):
        return None
    state = nxt.get("state")
    if not isinstance(state, str) or state not in _DELTA_STATES:
        return None

    if state == _TOOL_DELTA_STATE:
        if not isinstance(nxt.get("tool_call_delta"), dict):
            return None
        if prev is None:
            copied = dict(nxt)
            copied["tool_call_delta"] = dict(nxt["tool_call_delta"])
            return copied
        if prev.get("state") != state:
            return None
        if not _structurally_equal_without(prev, nxt, "tool_call_delta"):
            return None
        merged_delta = _merge_tool_call_delta(
            prev.get("tool_call_delta"), nxt.get("tool_call_delta")
        )
        if merged_delta is None:
            return None
        merged = dict(prev)
        merged["tool_call_delta"] = merged_delta
        return merged

    field = _CONTENT_FIELDS[state]
    next_value = nxt.get(field)
    if not isinstance(next_value, str):
        return None
    if prev is None:
        return dict(nxt)
    if prev.get("state") != state:
        return None
    if not _structurally_equal_without(prev, nxt, field):
        return None
    merged = dict(prev)
    merged[field] = (prev.get(field) or "") + next_value
    return merged


async def iter_batched_events(
    queue: asyncio.Queue[Any],
    is_producer_done: Callable[[], bool],
    *,
    window_ms: float = CHAT_STREAM_BATCH_WINDOW_MS,
    max_chars: int = CHAT_STREAM_BATCH_MAX_CHARS,
    idle_timeout_s: float = CHAT_STREAM_ATTACH_IDLE_TIMEOUT_S,
    sentinel: Any = None,
) -> AsyncIterator[Any]:
    """从 subscriber queue 消费事件并合并连续增量（async generator）。

    - 窗口 ``window_ms`` 从首条增量起算；窗口内可合并的连续增量累积；
      累积载荷字符数 ≥ ``max_chars`` 立即 flush；
    - 不可合并 / 非增量事件：先 flush 待发增量再原样 yield（barrier）；
    - ``sentinel``（用 ``is`` 比较）：flush 待发增量后结束迭代（不 yield）；
    - 无待发增量且 queue 空闲 ``idle_timeout_s``：``is_producer_done()`` 为真则
      结束（沿用原 attach 的 1s 空闲轮询语义）。
    """
    loop = asyncio.get_running_loop()
    window_s = max(0.0, window_ms) / 1000.0
    pending: Optional[Dict[str, Any]] = None
    deadline = 0.0

    while True:
        if pending is None:
            timeout = idle_timeout_s
        else:
            timeout = deadline - loop.time()
            if timeout <= 0:
                yield pending
                pending = None
                continue
        try:
            event = await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError:  # noqa: UP041 — Py3.10 中 asyncio.TimeoutError ≠ 内置 TimeoutError
            if pending is not None:
                yield pending
                pending = None
            elif is_producer_done():
                return
            continue
        if sentinel is not None and event is sentinel:
            if pending is not None:
                yield pending
                pending = None
            return
        merged = merge_delta_event(pending, event)
        if merged is not None:
            if pending is None:
                deadline = loop.time() + window_s
            pending = merged
            if delta_payload_chars(pending) >= max_chars:
                yield pending
                pending = None
            continue
        # barrier：先 flush 待发缓冲，再处理当前事件
        if pending is not None:
            yield pending
            pending = None
        # 当前事件若是合法增量则作为下一批首条（避免它后面的同形增量被白白
        # 挡在屏障外逐条发出）
        batch_start = merge_delta_event(None, event)
        if batch_start is not None:
            if delta_payload_chars(batch_start) >= max_chars:
                yield batch_start
            else:
                deadline = loop.time() + window_s
                pending = batch_start
            continue
        yield event
