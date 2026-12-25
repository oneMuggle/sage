"""§251: chat NDJSON 流 delta 合批单元测试。

覆盖 backend/api/chat_stream_batching.py：
- 纯函数：merge_delta_event（content/reasoning/tool_call 合并、各类 barrier）、
  delta_payload_chars；
- 异步生成器 iter_batched_events：窗口合并 / barrier / max_chars 即时 flush /
  SENTINEL flush 收尾 / 窗口超时 flush / idle + producer done 收尾；
- 语义等价：交错 delta + 非 delta 序列经合批后，渲染语义（累计正文/推理、
  草稿工具参数、非 delta 事件序列、barrier 前缀一致）与原序列逐项等价。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Tuple

import pytest

from backend.api.chat_stream_batching import (
    CHAT_STREAM_BATCH_MAX_CHARS,
    CHAT_STREAM_BATCH_WINDOW_MS,
    delta_payload_chars,
    iter_batched_events,
    merge_delta_event,
)

pytestmark = pytest.mark.unit

SENTINEL: Any = object()


def _content(text: str, iteration: int = 0, **extra: Any) -> Dict[str, Any]:
    event: Dict[str, Any] = {
        "state": "content_delta",
        "iteration": iteration,
        "step_index": 0,
        "content": text,
    }
    event.update(extra)
    return event


def _reasoning(text: str, state: str = "reasoning_delta", iteration: int = 0) -> Dict[str, Any]:
    return {"state": state, "iteration": iteration, "step_index": 0, "reasoning": text}


def _tool_delta(
    index: int,
    arguments_delta: str,
    *,
    id: str = "",
    name: str = "",
    iteration: int = 0,
) -> Dict[str, Any]:
    return {
        "state": "tool_call_delta",
        "iteration": iteration,
        "step_index": 0,
        "tool_call_delta": {
            "index": index,
            "id": id,
            "name": name,
            "arguments_delta": arguments_delta,
        },
    }


def _other(state: str, **extra: Any) -> Dict[str, Any]:
    event: Dict[str, Any] = {"state": state, "iteration": 0, "step_index": 0}
    event.update(extra)
    return event


async def _collect(
    queue: asyncio.Queue[Any],
    is_done=lambda: False,
    **kwargs: Any,
) -> List[Any]:
    out: List[Any] = []
    async for event in iter_batched_events(queue, is_done, sentinel=SENTINEL, **kwargs):
        out.append(event)
    return out


# =============================================================================
# 纯函数：merge_delta_event / delta_payload_chars
# =============================================================================


def test_constants_within_design_range():
    assert 16 <= CHAT_STREAM_BATCH_WINDOW_MS <= 30
    assert CHAT_STREAM_BATCH_MAX_CHARS == 4096


def test_merge_content_delta_concatenates_without_mutating_inputs():
    first = _content("你", agent_id="writer")
    second = _content("好", agent_id="writer")
    merged = merge_delta_event(first, second)
    assert merged == _content("你好", agent_id="writer")
    # 不修改输入
    assert first["content"] == "你"
    assert second["content"] == "好"
    assert merged is not first


def test_merge_reasoning_delta_and_reasoning_states_concatenate():
    merged = merge_delta_event(
        _reasoning("想", "reasoning_delta"), _reasoning("一想", "reasoning_delta")
    )
    assert merged is not None
    assert merged["reasoning"] == "想一想"
    merged_plain = merge_delta_event(_reasoning("A", "reasoning"), _reasoning("B", "reasoning"))
    assert merged_plain is not None
    assert merged_plain["reasoning"] == "AB"
    # 跨 state 不合并
    assert merge_delta_event(_reasoning("A", "reasoning_delta"), _reasoning("B", "reasoning")) is None


def test_merge_barriers_on_structure_differences():
    # 不同 iteration / step_index / agent_id / 额外键都不合并
    assert merge_delta_event(_content("a"), _content("b", iteration=1)) is None
    assert merge_delta_event(_content("a"), _content("b", step_index=1)) is None
    assert merge_delta_event(_content("a", agent_id="x"), _content("b", agent_id="y")) is None
    assert merge_delta_event(_content("a"), _content("b", extra="new")) is None
    # 不同增量种类不合并
    assert merge_delta_event(_content("a"), _reasoning("b")) is None


def test_merge_rejects_non_delta_and_malformed_events():
    assert merge_delta_event(None, _other("thinking")) is None
    assert merge_delta_event(None, "not-a-dict") is None
    assert merge_delta_event(None, {"iteration": 0}) is None
    assert merge_delta_event(None, {"state": "content_delta", "iteration": 0, "content": 123}) is None
    assert merge_delta_event(None, {"state": "tool_call_delta", "iteration": 0}) is None


def test_merge_tool_call_delta_same_index_and_id_name_fill():
    first = _tool_delta(0, '{"q":', id="t1", name="search")
    second = _tool_delta(0, '"x"}', id="", name="")
    merged = merge_delta_event(first, second)
    assert merged is not None
    delta = merged["tool_call_delta"]
    assert delta["arguments_delta"] == '{"q":"x"}'
    assert delta["id"] == "t1"
    assert delta["name"] == "search"
    # 首 chunk 无 id/name、后续 chunk 增补（渲染端 applyToolCallArgsDelta 同语义）
    late = merge_delta_event(_tool_delta(0, "{"), _tool_delta(0, "}", id="t2", name="fetch"))
    assert late is not None
    assert late["tool_call_delta"]["id"] == "t2"
    assert late["tool_call_delta"]["name"] == "fetch"
    # 不修改输入
    assert first["tool_call_delta"]["arguments_delta"] == '{"q":'


def test_merge_tool_call_delta_barriers():
    # 不同 index 不合并
    assert merge_delta_event(_tool_delta(0, "a"), _tool_delta(1, "b")) is None
    # 额外键不一致不合并
    a = _tool_delta(0, "a")
    b = _tool_delta(0, "b")
    b["tool_call_delta"]["agentId"] = "x"
    assert merge_delta_event(a, b) is None
    # tool_call_delta 与 content_delta 不合并
    assert merge_delta_event(_tool_delta(0, "a"), _content("b")) is None


def test_merge_tool_call_delta_rejects_non_string_fields():
    # 非 str 的 id/name/arguments_delta 属畸形载荷 → barrier 原样发出
    bad_args = _tool_delta(0, "a")
    bad_args["tool_call_delta"]["arguments_delta"] = 123
    assert merge_delta_event(bad_args, _tool_delta(0, "b")) is None
    bad_id = _tool_delta(0, "a")
    bad_id["tool_call_delta"]["id"] = 7
    assert merge_delta_event(bad_id, _tool_delta(0, "b", id="t1")) is None


def test_delta_payload_chars_counts_payloads():
    assert delta_payload_chars(_content("你好")) == 2
    assert delta_payload_chars(_reasoning("想法")) == 2
    assert delta_payload_chars(_tool_delta(0, '{"a":1}')) == 7
    assert delta_payload_chars(_other("thinking")) == 0
    assert delta_payload_chars({"state": "content_delta", "content": None}) == 0


# =============================================================================
# 异步生成器：iter_batched_events
# =============================================================================


@pytest.mark.asyncio()
async def test_batches_consecutive_content_deltas_within_window():
    queue: asyncio.Queue = asyncio.Queue()
    for piece in ("你", "好", "！"):
        queue.put_nowait(_content(piece))
    queue.put_nowait(SENTINEL)
    out = await _collect(queue, window_ms=5_000)
    assert out == [_content("你好！")]


@pytest.mark.asyncio()
async def test_barrier_flushes_pending_before_non_delta_event():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("a"))
    queue.put_nowait(_content("b"))
    queue.put_nowait(_other("acting", tool_call={"function": {"name": "search"}}))
    queue.put_nowait(_content("c"))
    queue.put_nowait(SENTINEL)
    out = await _collect(queue, window_ms=5_000)
    assert [e["state"] for e in out] == ["content_delta", "acting", "content_delta"]
    assert out[0]["content"] == "ab"
    assert out[2]["content"] == "c"


@pytest.mark.asyncio()
async def test_delta_after_barrier_becomes_next_batch_start():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("a"))
    # state 切换触发 barrier：content 先 flush；随后的 reasoning_delta 作为
    # 下一批首条，与紧随其后的同形增量合并（而不是逐条发出）
    queue.put_nowait(_reasoning("想"))
    queue.put_nowait(_reasoning("一想"))
    queue.put_nowait(SENTINEL)
    out = await _collect(queue, window_ms=5_000)
    assert [e["state"] for e in out] == ["content_delta", "reasoning_delta"]
    assert out[0]["content"] == "a"
    assert out[1]["reasoning"] == "想一想"


@pytest.mark.asyncio()
async def test_iteration_switch_is_a_barrier():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("a", iteration=0))
    queue.put_nowait(_content("b", iteration=1))
    queue.put_nowait(SENTINEL)
    out = await _collect(queue, window_ms=5_000)
    assert [e["iteration"] for e in out] == [0, 1]
    assert [e["content"] for e in out] == ["a", "b"]


@pytest.mark.asyncio()
async def test_max_chars_flushes_immediately():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("abc"))
    queue.put_nowait(_content("def"))
    queue.put_nowait(SENTINEL)
    # window 很大也不会把两条合并：首条即达 max_chars=3 立即 flush
    out = await _collect(queue, window_ms=1000, max_chars=3)
    assert [e["content"] for e in out] == ["abc", "def"]


@pytest.mark.asyncio()
async def test_sentinel_flushes_pending_without_waiting_for_window():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("x"))
    queue.put_nowait(SENTINEL)

    async def run() -> List[Any]:
        return await _collect(queue, window_ms=5_000)

    # 窗口 5s，但 SENTINEL 已在队列 → 必须立即 flush 结束
    out = await asyncio.wait_for(run(), timeout=1.0)
    assert out == [_content("x")]


@pytest.mark.asyncio()
async def test_window_timeout_flushes_without_sentinel():
    """窗口超时 flush：SENTINEL 尚未到达时，窗口到期也必须先把待发增量发出。"""
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("x"))
    agen = iter_batched_events(
        queue, lambda: False, sentinel=SENTINEL, window_ms=20, idle_timeout_s=5.0
    )
    # 队列已空且无 SENTINEL：唯一能让 __anext__ 返回的就是窗口超时 flush
    first = await asyncio.wait_for(agen.__anext__(), timeout=1.0)
    assert first == _content("x")
    queue.put_nowait(SENTINEL)
    rest = [event async for event in agen]
    assert rest == []


@pytest.mark.asyncio()
async def test_ends_when_producer_done_and_idle():
    queue: asyncio.Queue = asyncio.Queue()
    out = await asyncio.wait_for(
        _collect(queue, is_done=lambda: True, idle_timeout_s=0.01),
        timeout=1.0,
    )
    assert out == []


@pytest.mark.asyncio()
async def test_pending_flushes_then_ends_without_sentinel_when_producer_done():
    """pending 存在、producer 已 done 且无 SENTINEL：窗口 flush 后空闲收敛退出。"""
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("x"))
    out = await asyncio.wait_for(
        _collect(queue, is_done=lambda: True, window_ms=10, idle_timeout_s=0.02),
        timeout=1.0,
    )
    assert out == [_content("x")]


@pytest.mark.asyncio()
async def test_generator_merges_tool_call_deltas_with_barrier_to_content():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content("前"))
    queue.put_nowait(_tool_delta(0, '{"q":', id="t1", name="search"))
    queue.put_nowait(_tool_delta(0, '"x"}'))
    queue.put_nowait(_content("后"))
    queue.put_nowait(SENTINEL)
    out = await _collect(queue, window_ms=5_000)
    assert [e["state"] for e in out] == ["content_delta", "tool_call_delta", "content_delta"]
    assert out[1]["tool_call_delta"]["arguments_delta"] == '{"q":"x"}'
    assert out[1]["tool_call_delta"]["id"] == "t1"
    assert [out[0]["content"], out[2]["content"]] == ["前", "后"]


@pytest.mark.asyncio()
async def test_max_chars_counts_tool_arguments_for_immediate_flush():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_tool_delta(0, '{"a":1}'))  # 7 字符 ≥ 5 → 立即 flush
    queue.put_nowait(_tool_delta(0, "2"))
    queue.put_nowait(SENTINEL)
    out = await _collect(queue, window_ms=5_000, max_chars=5)
    assert [e["tool_call_delta"]["arguments_delta"] for e in out] == ['{"a":1}', "2"]


@pytest.mark.asyncio()
async def test_empty_content_delta_merges_with_following_text():
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(_content(""))
    queue.put_nowait(_content("a"))
    queue.put_nowait(SENTINEL)
    out = await _collect(queue, window_ms=5_000)
    assert out == [_content("a")]


def _simulate_renderer_semantics(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """按渲染端 useChat/applyToolCallArgsDelta 语义折叠事件序列。"""
    content_parts: List[str] = []
    reasoning_parts: List[str] = []
    drafts: Dict[str, Dict[str, Any]] = {}
    non_delta: List[Dict[str, Any]] = []
    prefix_content: List[Tuple[int, int]] = []
    prefix_reasoning: List[Tuple[int, int]] = []
    content_len = 0
    reasoning_len = 0
    for event in events:
        state = event.get("state")
        if state == "content_delta":
            piece = event.get("content") or ""
            content_parts.append(piece)
            content_len += len(piece)
        elif state in ("reasoning_delta", "reasoning"):
            piece = event.get("reasoning") or ""
            reasoning_parts.append(piece)
            reasoning_len += len(piece)
        elif state == "tool_call_delta":
            delta = event.get("tool_call_delta") or {}
            key = f"{event.get('iteration', 0)}:{delta.get('index', 0)}"
            current = drafts.setdefault(key, {"id": "", "name": "", "args": ""})
            current["id"] = current["id"] or delta.get("id") or ""
            current["name"] = current["name"] or delta.get("name") or ""
            current["args"] += delta.get("arguments_delta") or ""
        else:
            non_delta.append(event)
            # barrier 顺序性质：到达该非增量事件时已累积的正文 / 推理长度
            prefix_content.append((len(non_delta), content_len))
            prefix_reasoning.append((len(non_delta), reasoning_len))
    return {
        "content": "".join(content_parts),
        "reasoning": "".join(reasoning_parts),
        "drafts": drafts,
        "non_delta": non_delta,
        "prefix_content": prefix_content,
        "prefix_reasoning": prefix_reasoning,
    }


@pytest.mark.asyncio()
async def test_semantic_equivalence_on_interleaved_sequence():
    """交错 delta + 非 delta 序列：合批前后渲染语义逐项等价。"""
    original: List[Dict[str, Any]] = [
        _other("thinking"),
        _content("答"),
        _content("案"),
        _reasoning("想"),
        _reasoning("一想"),
        _other("acting", tool_call={"function": {"name": "search"}}),
        _tool_delta(0, '{"q":', id="t1", name="search"),
        _tool_delta(0, '"x"}'),
        _other("observing", tool_result={"content": "ok"}),
        _content("是"),
        _content(" 2"),
        _content("更多", agent_id="writer"),
        _reasoning("收", "reasoning"),
        _other("done", content="答案是 2 更多"),
    ]
    queue: asyncio.Queue = asyncio.Queue()
    for event in original:
        queue.put_nowait(event)
    queue.put_nowait(SENTINEL)

    batched = await _collect(queue, window_ms=5_000)

    # 合批确实减少事件数，且非增量事件逐项原样保留
    assert len(batched) < len(original)
    assert _simulate_renderer_semantics(batched) == _simulate_renderer_semantics(original)

    # 相邻事件均不可再合并（最大合批）
    for prev, nxt in zip(batched, batched[1:]):  # noqa: B905 — py3.8 兼容（两侧等长）
        assert merge_delta_event(prev, nxt) is None

    # done 在最后且载荷不变
    assert batched[-1] == original[-1]
    assert json.dumps(batched[0], ensure_ascii=False)  # 事件可 JSON 序列化（NDJSON 前提）
