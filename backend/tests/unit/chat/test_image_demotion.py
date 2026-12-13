"""P2-E：选择性图片卸载纯函数测试。"""

from __future__ import annotations

import base64
import struct

import pytest

from backend.chat.image_demotion import (
    DEFAULT_KEEP_RECENT_IMAGES,
    DEFAULT_TRIGGER_RATIO,
    PLACEHOLDER_TMPL,
    demote_stale_images,
    resolve_image_demotion_config,
)


def _png(width: int = 32, height: int = 32) -> str:
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
    )
    return "data:image/png;base64," + base64.b64encode(payload).decode()


def _image_part() -> dict:
    return {"type": "image_url", "image_url": {"url": _png()}}


def _anthropic_part() -> dict:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"},
    }


def _text(text: str = "说明") -> dict:
    return {"type": "text", "text": text}


def _image_count(messages) -> int:
    total = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            total += sum(
                1
                for part in content
                if isinstance(part, dict)
                and part.get("type") in {"image", "image_url", "input_image"}
            )
    return total


def _placeholders(messages) -> int:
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


def test_keeps_newest_images_and_demotes_older():
    messages = [
        {"role": "user", "content": [_image_part(), _text("第一轮")]},
        {"role": "assistant", "content": "收到"},
        {
            "role": "user",
            "content": [_image_part(), _image_part(), _image_part(), _text("第三轮")],
        },
    ]

    demoted = demote_stale_images(messages, keep_recent=2)

    assert demoted == 2
    assert _image_count(messages) == 2
    assert _placeholders(messages) == 2
    # 最新两张保留在最后一条 user 消息里
    last_parts = messages[-1]["content"]
    assert sum(1 for p in last_parts if p.get("type") == "image_url") == 2
    # 消息条数 / 角色不变
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]


def test_placeholder_contains_keep_count():
    messages = [{"role": "user", "content": [_image_part() for _ in range(3)]}]

    demote_stale_images(messages, keep_recent=1)

    text = messages[0]["content"][0]["text"]
    assert "保留最近 1 张" in text
    assert text == PLACEHOLDER_TMPL.format(keep=1)


def test_all_media_message_keeps_non_empty_content():
    messages = [{"role": "user", "content": [_image_part(), _image_part()]}]

    demote_stale_images(messages, keep_recent=0)

    content = messages[0]["content"]
    assert content  # 不为空（避免 provider 拒绝空 content）
    assert all(p.get("type") == "text" for p in content)


def test_idempotent_second_call_is_noop():
    messages = [{"role": "user", "content": [_image_part() for _ in range(3)]}]

    assert demote_stale_images(messages, keep_recent=1) == 2
    assert demote_stale_images(messages, keep_recent=1) == 0
    assert _image_count(messages) == 1
    assert len(messages) == 1


def test_fewer_than_keep_is_noop():
    messages = [{"role": "user", "content": [_image_part()]}]

    assert demote_stale_images(messages, keep_recent=2) == 0
    assert _image_count(messages) == 1


def test_non_list_content_untouched():
    messages = [
        {"role": "user", "content": "纯文本"},
        {"role": "tool", "content": "工具结果", "tool_call_id": "t1"},
        "not-a-dict",
    ]

    assert demote_stale_images(messages, keep_recent=0) == 0
    assert messages[0]["content"] == "纯文本"


def test_anthropic_shape_part_is_demoted():
    messages = [
        {"role": "user", "content": [_anthropic_part(), _anthropic_part()]},
    ]

    assert demote_stale_images(messages, keep_recent=1) == 1
    types = [p.get("type") for p in messages[0]["content"]]
    assert types == ["text", "image"]


def test_tool_fields_untouched():
    messages = [
        {
            "role": "assistant",
            "content": [_image_part()],
            "tool_calls": [{"id": "c1"}],
        }
    ]

    demote_stale_images(messages, keep_recent=0)

    assert messages[0]["tool_calls"] == [{"id": "c1"}]


# ── env 配置 ────────────────────────────────────────────────────────────────


def test_config_defaults(monkeypatch):
    for name in (
        "SAGE_IMAGE_DEMOTION",
        "SAGE_IMAGE_DEMOTION_KEEP_RECENT",
        "SAGE_IMAGE_DEMOTION_THRESHOLD",
    ):
        monkeypatch.delenv(name, raising=False)

    enabled, keep, trigger = resolve_image_demotion_config()

    assert enabled is True
    assert keep == DEFAULT_KEEP_RECENT_IMAGES
    assert trigger == pytest.approx(DEFAULT_TRIGGER_RATIO)


def test_config_env_overrides(monkeypatch):
    monkeypatch.setenv("SAGE_IMAGE_DEMOTION", "0")
    monkeypatch.setenv("SAGE_IMAGE_DEMOTION_KEEP_RECENT", "3")
    monkeypatch.setenv("SAGE_IMAGE_DEMOTION_THRESHOLD", "0.9")

    enabled, keep, trigger = resolve_image_demotion_config()

    assert enabled is False
    assert keep == 3
    assert trigger == pytest.approx(0.9)


def test_config_invalid_values_fall_back(monkeypatch):
    monkeypatch.setenv("SAGE_IMAGE_DEMOTION_KEEP_RECENT", "-1")
    monkeypatch.setenv("SAGE_IMAGE_DEMOTION_THRESHOLD", "1.5")

    _enabled, keep, trigger = resolve_image_demotion_config()

    assert keep == DEFAULT_KEEP_RECENT_IMAGES
    assert trigger == pytest.approx(DEFAULT_TRIGGER_RATIO)
