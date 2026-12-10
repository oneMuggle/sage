"""溢出恢复（overflow_recovery）与 per-model 压缩策略单元测试 (v2)。

覆盖：
- ``aggressive_prune`` 裁剪工具结果但保留头尾，不动普通消息；
- ``shadow_oldest`` 从最旧端 shadow，保留 system 提示词；
- ``compact_for_overflow`` 返回的报告字段自洽；
- ``compact_policy_for`` 的精确/前缀匹配与兜底；
- ``ContextPipeline`` 接受 policy 时覆盖 threshold_ratio / retain_ratio。
"""

from __future__ import annotations

from typing import Any, Dict, List

from backend.chat.context_pipeline import ContextPipeline
from backend.chat.overflow_recovery import (
    aggressive_prune,
    compact_for_overflow,
    contains_media,
    request_digest,
    shadow_oldest,
)
from backend.chat.token_estimator import estimate_messages_tokens
from backend.model_catalog.context import (
    DEFAULT_COMPACT_POLICY,
    MODEL_COMPACT_POLICIES,
    CompactPolicy,
    compact_policy_for,
)


def _tool_msg(tool_id: str, chars: int) -> Dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": tool_id,
        "content": "A" * chars,
    }


# ── aggressive_prune ─────────────────────────────────────────────────────────


def test_aggressive_prune_truncates_long_tool_results():
    msgs = [_tool_msg("t1", 10000)]
    pruned, saved = aggressive_prune(msgs)
    assert len(pruned) == 1
    assert len(pruned[0]["content"]) < 10000
    assert saved > 0


def test_aggressive_prune_keeps_head_and_tail():
    msgs = [_tool_msg("t1", 10000)]
    pruned, _ = aggressive_prune(msgs)
    content = pruned[0]["content"]
    assert content.startswith("A" * 100)
    assert content.endswith("A" * 100)


def test_aggressive_prune_leaves_short_tool_results_untouched():
    msgs = [_tool_msg("t1", 50)]
    pruned, saved = aggressive_prune(msgs)
    assert pruned[0]["content"] == "A" * 50
    assert saved == 0


def test_aggressive_prune_does_not_mutate_input():
    msgs = [_tool_msg("t1", 10000)]
    original = msgs[0]["content"]
    aggressive_prune(msgs)
    assert msgs[0]["content"] == original


def test_aggressive_prune_leaves_non_tool_messages_alone():
    msgs = [{"role": "user", "content": "B" * 10000}]
    pruned, saved = aggressive_prune(msgs)
    assert pruned[0]["content"] == "B" * 10000
    assert saved == 0


# ── shadow_oldest ────────────────────────────────────────────────────────────


def test_shadow_oldest_drops_oldest_messages():
    msgs = [{"role": "system", "content": "sys"}] + [
        {"role": "user", "content": f"msg-{i}"} for i in range(20)
    ]
    result, shadowed = shadow_oldest(msgs, effective_window=100000)
    assert shadowed > 0
    assert result[0]["role"] == "system"
    assert result[0]["content"] == "sys"
    assert len(result) < len(msgs)


def test_shadow_oldest_keeps_system_prompt():
    msgs = [{"role": "system", "content": "sys"}] + [
        {"role": "user", "content": "x"} for _ in range(10)
    ]
    result, _ = shadow_oldest(msgs, effective_window=1000)
    assert result[0]["role"] == "system"


def test_shadow_oldest_noop_when_window_unknown():
    msgs = [{"role": "user", "content": "x"} for _ in range(20)]
    result, shadowed = shadow_oldest(msgs, effective_window=0)
    assert shadowed == 0
    assert len(result) == len(msgs)


def test_shadow_oldest_noop_when_too_few_messages():
    msgs = [{"role": "user", "content": "x"} for _ in range(3)]
    result, shadowed = shadow_oldest(msgs, effective_window=1000)
    assert shadowed == 0
    assert len(result) == len(msgs)


def test_shadow_oldest_never_splits_tool_pairs():
    """tool_call ↔ tool 配对不能被切开。"""
    msgs: List[Dict[str, Any]] = [{"role": "system", "content": "sys"}]
    for i in range(10):
        msgs.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call-{i}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            }
        )
        msgs.append({"role": "tool", "tool_call_id": f"call-{i}", "content": "result"})
    result, shadowed = shadow_oldest(msgs, effective_window=100)
    assert shadowed > 0
    # 每个 tool 消息都必须有对应的 assistant(tool_calls) 在其之前
    seen_calls = set()
    for msg in result:
        if msg.get("role") == "assistant":
            for tc in msg.get("tool_calls") or []:
                seen_calls.add(tc["id"])
        elif msg.get("role") == "tool":
            assert msg["tool_call_id"] in seen_calls


# ── compact_for_overflow ─────────────────────────────────────────────────────


def test_compact_for_overflow_reduces_tokens():
    msgs = [{"role": "system", "content": "sys"}] + [
        {"role": "user", "content": "A" * 3000} for _ in range(20)
    ]
    before = estimate_messages_tokens(msgs)
    result, report = compact_for_overflow(msgs, effective_window=8000)
    after = estimate_messages_tokens(result)
    assert after < before
    assert report["final_tokens"] == after
    assert report["pressure_after"] < 1.0


def test_compact_for_overflow_report_fields():
    msgs = [{"role": "user", "content": "A" * 3000} for _ in range(20)]
    _, report = compact_for_overflow(msgs, effective_window=8000)
    assert set(report.keys()) == {
        "pruned_saved_tokens",
        "shadowed_messages",
        "final_tokens",
        "pressure_after",
    }
    assert report["pruned_saved_tokens"] >= 0
    assert report["shadowed_messages"] >= 0
    assert report["final_tokens"] >= 0
    assert report["pressure_after"] >= 0.0


def test_compact_for_overflow_empty_input():
    result, report = compact_for_overflow([], effective_window=8000)
    assert result == []
    assert report["final_tokens"] == 0


def test_compact_for_overflow_does_not_mutate_input():
    msgs = [{"role": "user", "content": "A" * 3000} for _ in range(20)]
    snapshot = [dict(m) for m in msgs]
    compact_for_overflow(msgs, effective_window=8000)
    assert msgs == snapshot


# ── per-model 压缩策略 ───────────────────────────────────────────────────────


def test_compact_policy_for_exact_match():
    policy = compact_policy_for("gpt-4o")
    assert policy == MODEL_COMPACT_POLICIES["gpt-4o"]


def test_compact_policy_for_prefix_match():
    """未精确命中的模型走最长前缀匹配。"""
    policy = compact_policy_for("claude-sonnet-4-20250514")
    assert policy == MODEL_COMPACT_POLICIES["claude-sonnet-4"]


def test_compact_policy_for_unknown_falls_back():
    assert compact_policy_for("some-unknown-model") == DEFAULT_COMPACT_POLICY
    assert compact_policy_for(None) == DEFAULT_COMPACT_POLICY
    assert compact_policy_for("") == DEFAULT_COMPACT_POLICY


def test_compact_policy_prefers_longest_prefix():
    """gpt-4o 精确命中优先于 gpt-4 前缀。"""
    assert compact_policy_for("gpt-4o") != MODEL_COMPACT_POLICIES["gpt-4"]


def test_compact_policy_is_frozen():
    policy = CompactPolicy()
    try:
        policy.threshold_ratio = 0.5  # type: ignore[misc]
    except Exception:
        return
    raise AssertionError("CompactPolicy 应为 frozen dataclass")


# ── ContextPipeline + policy ─────────────────────────────────────────────────


def test_pipeline_policy_overrides_threshold_and_retain():
    policy = CompactPolicy(threshold_ratio=0.5, retain_ratio=0.05)
    pipeline = ContextPipeline(context_window=32000, policy=policy)
    assert pipeline.threshold_ratio == 0.5
    assert pipeline.retain_ratio == 0.05


def test_pipeline_without_policy_uses_defaults():
    pipeline = ContextPipeline(context_window=32000)
    assert pipeline.threshold_ratio == 0.8
    assert pipeline.retain_ratio == 0.16


def test_pipeline_explicit_ratio_wins_without_policy():
    pipeline = ContextPipeline(context_window=32000, threshold_ratio=0.9)
    assert pipeline.threshold_ratio == 0.9


def test_pipeline_policy_wins_over_explicit_ratio():
    """policy 是 per-model 覆盖，优先于同名显式入参。"""
    policy = CompactPolicy(threshold_ratio=0.5, retain_ratio=0.05)
    pipeline = ContextPipeline(context_window=32000, threshold_ratio=0.9, policy=policy)
    assert pipeline.threshold_ratio == 0.5


def test_pipeline_overflow_recovery_method():
    pipeline = ContextPipeline(context_window=8000)
    msgs = [{"role": "system", "content": "sys"}] + [
        {"role": "user", "content": "A" * 3000} for _ in range(20)
    ]
    result, report = pipeline.overflow_recovery(msgs)
    assert report["final_tokens"] < estimate_messages_tokens(msgs)
    assert len(result) < len(msgs)


# ── P1-B: 请求 payload 摘要（字节相同重发拒绝） ─────────────────────────────


def test_request_digest_stable_for_equivalent_payloads():
    messages = [{"role": "user", "content": "hi"}]
    assert request_digest(messages) == request_digest([dict(messages[0])])


def test_request_digest_sensitive_to_messages():
    assert request_digest([{"role": "user", "content": "hi"}]) != request_digest(
        [{"role": "user", "content": "bye"}]
    )


def test_request_digest_sensitive_to_tools():
    messages = [{"role": "user", "content": "hi"}]
    assert request_digest(messages) != request_digest(
        messages, tools=[{"name": "read_file"}]
    )


def test_request_digest_ignores_tool_dict_order():
    messages = [{"role": "user", "content": "hi"}]
    assert request_digest(
        messages, tools=[{"a": 1, "b": 2}]
    ) == request_digest(messages, tools=[{"b": 2, "a": 1}])


# ── P2-A: 媒体探测 ──────────────────────────────────────────────────────────


def test_contains_media_plain_text_false():
    assert not contains_media([{"role": "user", "content": "hi"}])


def test_contains_media_detects_openai_anthropic_and_video():
    assert contains_media(
        [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}]
    )
    assert contains_media(
        [{"role": "user", "content": [{"type": "image", "source": {}}]}]
    )
    assert contains_media(
        [{"role": "user", "content": [{"type": "video", "video_url": {}}]}]
    )
