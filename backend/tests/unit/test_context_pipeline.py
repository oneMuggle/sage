"""ContextPipeline 单元测试 (M1，上下文管理优化方案)。

覆盖：
- ``budget_tokens`` 作为压力分母（与调用方预算门控同口径）；
- 窗口/预算未知时不做压力门控，仍跑确定性压缩层；
- ``preserve_structure=True`` 时只做保结构原地压缩（不增删消息）；
- ``sliding_window`` 保留开头 system 消息、切割点 tool-pairing 平衡；
- ``CompressionReport`` 字段自洽。
"""

from __future__ import annotations

from typing import Any, Dict, List

from backend.chat.context_pipeline import ContextPipeline
from backend.chat.token_estimator import estimate_messages_tokens
from backend.chat.tool_pairing import count_unpaired


def _paired_history(
    pairs: int,
    tool_name: str = "read_file",
    tool_chars: int = 5000,
) -> List[Dict[str, Any]]:
    """system + N 组 assistant(tool_calls)/tool + user。"""
    messages: List[Dict[str, Any]] = [{"role": "system", "content": "system prompt"}]
    for i in range(pairs):
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_{i}",
                        "type": "function",
                        "function": {"name": tool_name, "arguments": "{}"},
                    }
                ],
            }
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": f"call_{i}",
                "content": "y" * tool_chars,
            }
        )
    messages.append({"role": "user", "content": "继续"})
    return messages


def _roles(messages: List[Dict[str, Any]]) -> List[str]:
    return [str(m.get("role")) for m in messages]


# ── 压力分母 ────────────────────────────────────────────────────────────────


def test_budget_tokens_is_the_pressure_denominator():
    """budget_tokens 给定时，压力按预算算，不按完整模型窗口算。"""
    messages = _paired_history(8)

    # 只看窗口（1M）→ 压力极低 → 早退，一层都不跑
    window_only = ContextPipeline(context_window=1_000_000)
    _, report = window_only.prepare(messages)
    assert report.layers_applied == []
    assert report.final_tokens == report.initial_tokens

    # 给定预算 → 压力按预算算 → 触发压缩
    with_budget = ContextPipeline(
        context_window=1_000_000, budget_tokens=1_000, threshold_ratio=1.0
    )
    _, report = with_budget.prepare(messages)
    assert report.budget_tokens == 1_000
    assert report.layers_applied
    assert report.pressure_before == report.initial_tokens / 1_000
    assert report.pressure_before > 1.0


def test_unknown_window_still_runs_deterministic_layers():
    """窗口与预算都未知时不做压力门控 —— 确定性压缩层照跑。"""
    pipeline = ContextPipeline(context_window=0, budget_tokens=0)
    messages = _paired_history(8)

    _, report = pipeline.prepare(messages)

    assert report.layers_applied
    assert report.final_tokens < report.initial_tokens
    # 未知窗口 → 压力无从计算，报告里给 0
    assert report.pressure_before == 0.0
    assert report.pressure_after == 0.0


def test_large_budget_short_circuits_without_touching_messages():
    """压力远低于阈值 → 直接返回，消息原样。"""
    messages = _paired_history(4)
    snapshot = [dict(m) for m in messages]

    pipeline = ContextPipeline(context_window=10_000_000, budget_tokens=10_000_000)
    out, report = pipeline.prepare(messages)

    assert report.layers_applied == []
    assert out == snapshot


# ── 保结构压缩 ──────────────────────────────────────────────────────────────


def test_preserve_structure_keeps_message_count_order_and_roles():
    """preserve_structure=True：条数/顺序/role 不变，绝不删消息。"""
    messages = _paired_history(8)
    before_roles = _roles(messages)
    before_len = len(messages)

    pipeline = ContextPipeline(context_window=32_000, budget_tokens=100, threshold_ratio=1.0)
    out, report = pipeline.prepare(messages, preserve_structure=True)

    assert len(out) == before_len
    assert _roles(out) == before_roles
    assert "sliding_window" not in report.layers_applied
    assert report.final_tokens < report.initial_tokens


def test_preserve_structure_skips_sliding_window_but_keeps_compression():
    """不开 preserve_structure 时 sliding_window 会删消息 —— 差异可观测。"""
    messages = _paired_history(8)

    pipeline = ContextPipeline(context_window=32_000, budget_tokens=100, threshold_ratio=1.0)
    with_window, report = pipeline.prepare(messages)

    assert "sliding_window" in report.layers_applied
    assert len(with_window) < len(messages)


# ── sliding_window ─────────────────────────────────────────────────────────


def test_sliding_window_preserves_leading_system_message():
    """滑动窗口不得丢掉开头的 system 消息（系统提示词）。"""
    messages = _paired_history(8)

    pipeline = ContextPipeline(context_window=32_000, budget_tokens=100, threshold_ratio=1.0)
    out, _ = pipeline.prepare(messages)

    assert out[0]["role"] == "system"
    assert out[0]["content"] == "system prompt"


def test_sliding_window_result_is_tool_pairing_balanced():
    """切割后不得出现悬挂 tool_call / 孤儿 tool 结果。"""
    messages = _paired_history(8)

    pipeline = ContextPipeline(context_window=32_000, budget_tokens=100, threshold_ratio=1.0)
    out, _ = pipeline.prepare(messages)

    assert count_unpaired(out) == 0


def test_sliding_window_inserts_truncation_notice():
    """截断时插入续接说明，让模型知道开头不完整。"""
    messages = _paired_history(8)

    pipeline = ContextPipeline(context_window=32_000, budget_tokens=100, threshold_ratio=1.0)
    out, _ = pipeline.prepare(messages)

    assert any(
        "[上下文已截断" in str(m.get("content", "")) for m in out if isinstance(m, dict)
    )


# ── 压缩报告 ───────────────────────────────────────────────────────────────


def test_report_fields_are_self_consistent():
    """报告的层列表与逐层节省量必须对得上。"""
    messages = _paired_history(8)
    initial = estimate_messages_tokens(messages)

    pipeline = ContextPipeline(context_window=32_000, budget_tokens=100, threshold_ratio=1.0)
    _, report = pipeline.prepare(messages)

    assert report.initial_tokens == initial
    assert report.total_saved == max(0, report.initial_tokens - report.final_tokens)
    assert set(report.layer_savings) <= set(report.layers_applied)
    assert all(value >= 0 for value in report.layer_savings.values())
