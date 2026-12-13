"""P2-E：上下文管线 image_demotion 层测试（压力/暖缓存门控与层记录）。"""

from __future__ import annotations

import base64
import struct

import pytest

from backend.chat.context_pipeline import ContextPipeline

pytestmark = pytest.mark.unit

_ENV_NAMES = (
    "SAGE_IMAGE_DEMOTION",
    "SAGE_IMAGE_DEMOTION_KEEP_RECENT",
    "SAGE_IMAGE_DEMOTION_THRESHOLD",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _big_png() -> str:
    """2000x2000 PNG → 单张估算 ~4784 tokens（命中上限）。"""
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


def _messages_with_images(count: int) -> list:
    return [{"role": "user", "content": [_image_part() for _ in range(count)]}]


def _image_count(messages) -> int:
    total = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            total += sum(
                1
                for part in content
                if isinstance(part, dict) and part.get("type") == "image_url"
            )
    return total


def _placeholder_count(messages) -> int:
    total = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            total += sum(
                1
                for part in content
                if isinstance(part, dict)
                and part.get("type") == "text"
                and str(part.get("text") or "").startswith("[早期图片已省略")
            )
    return total


def test_cold_cache_demotes_between_trigger_and_threshold():
    """压力 0.765（≥0.70 触发线、<0.80 压缩阈值）时冷缓存即降级。"""
    pipeline = ContextPipeline(context_window=25000)
    messages = _messages_with_images(4)

    out, report = pipeline.prepare(messages)

    assert "image_demotion" in report.layers_applied
    assert report.layer_savings["image_demotion"] > 0
    assert _image_count(out) == 2
    assert _placeholder_count(out) == 2


def test_warm_cache_skips_below_warm_threshold():
    """暖缓存 + 压力 <0.85 时跳过（小回收不值得改写缓存前缀）。"""
    pipeline = ContextPipeline(context_window=25000)
    messages = _messages_with_images(4)

    out, report = pipeline.prepare(messages, cache_warm=True)

    assert "image_demotion" not in report.layers_applied
    assert _image_count(out) == 4
    assert _placeholder_count(out) == 0


def test_warm_cache_demotes_at_high_pressure():
    pipeline = ContextPipeline(context_window=20000)
    messages = _messages_with_images(4)

    out, report = pipeline.prepare(messages, cache_warm=True)

    assert "image_demotion" in report.layers_applied
    assert _image_count(out) == 2


def test_below_trigger_no_demotion():
    pipeline = ContextPipeline(context_window=100000)
    messages = _messages_with_images(4)

    _out, report = pipeline.prepare(messages)

    assert "image_demotion" not in report.layers_applied


def test_env_disabled_skips_demotion(monkeypatch):
    monkeypatch.setenv("SAGE_IMAGE_DEMOTION", "0")
    pipeline = ContextPipeline(context_window=25000)
    messages = _messages_with_images(4)

    out, report = pipeline.prepare(messages)

    assert "image_demotion" not in report.layers_applied
    assert _image_count(out) == 4


def test_env_keep_recent_override(monkeypatch):
    monkeypatch.setenv("SAGE_IMAGE_DEMOTION_KEEP_RECENT", "1")
    pipeline = ContextPipeline(context_window=25000)
    messages = _messages_with_images(4)

    out, report = pipeline.prepare(messages)

    assert "image_demotion" in report.layers_applied
    assert _image_count(out) == 1


def test_preserve_structure_still_demotes():
    pipeline = ContextPipeline(context_window=25000)
    messages = _messages_with_images(4)

    out, report = pipeline.prepare(messages, preserve_structure=True)

    assert "image_demotion" in report.layers_applied
    assert len(out) == 1
    assert _image_count(out) == 2


def test_no_images_no_layer():
    pipeline = ContextPipeline(context_window=1000)
    messages = [
        {"role": "user", "content": "纯文本" * 200},
        {"role": "assistant", "content": "回复" * 200},
    ]

    _out, report = pipeline.prepare(messages)

    assert "image_demotion" not in report.layers_applied


def test_second_prepare_is_idempotent():
    pipeline = ContextPipeline(context_window=25000)
    messages = _messages_with_images(4)

    pipeline.prepare(messages)
    out, report = pipeline.prepare(messages)

    assert "image_demotion" not in report.layers_applied
    assert _image_count(out) == 2
    assert _placeholder_count(out) == 2
