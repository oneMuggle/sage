"""P2-F：管线层门控统一使用维度化估算（媒体密集会话不被误判低压力）。"""

from __future__ import annotations

import base64
import struct

import pytest

from backend.chat.context_pipeline import ContextPipeline
from backend.chat.token_estimator import estimate_messages_tokens

pytestmark = pytest.mark.unit


def _big_png() -> str:
    """2000x2000 PNG → 单张估算 4784 tokens。"""
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", 2000, 2000)
        + b"\x08\x02\x00\x00\x00"
    )
    return "data:image/png;base64," + base64.b64encode(payload).decode()


def _image_part() -> dict:
    return {"type": "image_url", "image_url": {"url": _big_png()}}


def _media_heavy_messages() -> list:
    """前 2 条长文本可被 first_aid 修剪；最近 6 条在保护区，末条带 2 张大图。"""
    messages = [
        {"role": "user", "content": "a" * 5000},
        {"role": "assistant", "content": "b" * 5000},
    ]
    for i in range(5):
        messages.append(
            {"role": "user" if i % 2 == 0 else "assistant", "content": "k" * 100}
        )
    messages.append(
        {
            "role": "user",
            "content": [{"type": "text", "text": "c" * 200}, _image_part(), _image_part()],
        }
    )
    return messages


def test_media_heavy_session_not_misjudged_by_text_estimator():
    """图片占大头、文本很短：microcompact 后若用文本口径会误判低压力提前返回。"""
    pipeline = ContextPipeline(context_window=15000)
    messages = _media_heavy_messages()
    initial = estimate_messages_tokens(messages)

    out, report = pipeline.prepare(messages, preserve_structure=True)

    # 权威口径：final 与消息实际估算一致（旧实现会报 ~3k 文本口径）
    assert report.initial_tokens == initial
    assert report.final_tokens == estimate_messages_tokens(out)
    # 未被误判为低压力：first_aid 照常执行（否则 layers_applied 为空）
    assert "first_aid" in report.layers_applied
    assert report.layer_savings["first_aid"] > 0


def test_media_gating_preserve_structure_keeps_message_count():
    pipeline = ContextPipeline(context_window=15000)
    messages = _media_heavy_messages()
    count = len(messages)

    out, report = pipeline.prepare(messages, preserve_structure=True)

    assert len(out) == count
    assert "sliding_window" not in report.layers_applied
    assert report.final_tokens == estimate_messages_tokens(out)


def test_text_only_session_golden_values_unchanged():
    pipeline = ContextPipeline(context_window=12000)
    messages = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 5000}
        for i in range(8)
    ]
    initial = estimate_messages_tokens(messages)

    out, report = pipeline.prepare(messages)

    assert report.initial_tokens == initial
    assert report.final_tokens == estimate_messages_tokens(out)
    assert "first_aid" in report.layers_applied
    # 文本口径与旧实现数值一致：节省 = 权威前后差（first_aid 后已跌破阈值）
    assert report.layer_savings["first_aid"] == report.initial_tokens - report.final_tokens


def test_media_heavy_sliding_window_runs_when_still_over_threshold():
    """媒体+长文本仍超阈值时 sliding_window 照常裁消息（不因媒体误判而跳过）。"""
    pipeline = ContextPipeline(context_window=9000)
    messages = [
        {"role": "user", "content": "q" * 9000},
        {"role": "assistant", "content": "r" * 9000},
        {"role": "user", "content": "s" * 9000},
        {"role": "user", "content": [{"type": "text", "text": "t"}, _image_part(), _image_part()]},
        {"role": "assistant", "content": "u" * 9000},
        {"role": "user", "content": "v" * 9000},
        {"role": "assistant", "content": "w" * 9000},
        {"role": "user", "content": "x" * 9000},
    ]

    out, report = pipeline.prepare(messages)

    assert report.final_tokens == estimate_messages_tokens(out)
    assert report.final_tokens < report.initial_tokens
    assert "sliding_window" in report.layers_applied or len(out) < len(messages)
