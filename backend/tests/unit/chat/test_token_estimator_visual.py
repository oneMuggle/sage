"""P0: 视觉 token 维度化计价（媒体块不再固定 1000/块）。"""

from __future__ import annotations

import base64
import struct

from backend.chat.token_estimator import (
    MEDIA_PART_TOKENS,
    estimate_image_tokens_from_data_url,
    estimate_media_part_tokens,
    estimate_messages_tokens,
    image_dimensions_from_data_url,
)


def _png(width: int, height: int) -> str:
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
    )
    return "data:image/png;base64," + base64.b64encode(payload).decode()


def _gif(width: int, height: int) -> str:
    payload = b"GIF89a" + struct.pack("<HH", width, height)
    return "data:image/gif;base64," + base64.b64encode(payload).decode()


def _jpeg(width: int, height: int) -> str:
    payload = (
        b"\xff\xd8"
        + b"\xff\xc0\x00\x11\x08"
        + struct.pack(">HH", height, width)
        + b"\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    )
    return "data:image/jpeg;base64," + base64.b64encode(payload).decode()


# ── 尺寸解析 ─────────────────────────────────────────────────────────────────


def test_png_dimensions_parsed():
    assert image_dimensions_from_data_url(_png(1000, 1000)) == (1000, 1000)


def test_gif_dimensions_parsed():
    assert image_dimensions_from_data_url(_gif(320, 200)) == (320, 200)


def test_jpeg_dimensions_parsed():
    assert image_dimensions_from_data_url(_jpeg(1920, 1080)) == (1920, 1080)


# ── 计价 ─────────────────────────────────────────────────────────────────────


def test_png_token_estimate():
    # 1_000_000 / 750 = 1333.33 → ceil 1334
    assert estimate_image_tokens_from_data_url(_png(1000, 1000)) == 1334


def test_small_image_hits_floor():
    assert estimate_image_tokens_from_data_url(_gif(100, 100)) == 85


def test_huge_image_hits_cap():
    assert estimate_image_tokens_from_data_url(_png(5000, 5000)) == 4784


def test_invalid_url_falls_back_to_fixed_cost():
    assert (
        estimate_image_tokens_from_data_url("https://example.com/a.png")
        == MEDIA_PART_TOKENS
    )
    assert (
        estimate_image_tokens_from_data_url("data:image/png;base64,not-base64!!!")
        == MEDIA_PART_TOKENS
    )


def test_video_part_stays_fixed_cost():
    message = {
        "role": "user",
        "content": [{"type": "video", "video_url": {"url": _png(1000, 1000)}}],
    }
    assert estimate_messages_tokens([message]) >= MEDIA_PART_TOKENS


# ── 与消息级估算的集成 ───────────────────────────────────────────────────────


def test_estimate_messages_tokens_uses_image_dimensions():
    message = {
        "role": "user",
        "content": [
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": _png(1000, 1000)}},
        ],
    }
    total = estimate_messages_tokens([message])
    assert total >= 1334
    # 若仍按固定 1000 计，总量会明显偏小
    assert total > MEDIA_PART_TOKENS


def test_anthropic_base64_source_supported():
    b64 = base64.b64encode(
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", 1000, 1000)
    ).decode()
    message = {
        "role": "user",
        "content": [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": b64,
                },
            }
        ],
    }
    assert estimate_messages_tokens([message]) >= 1334


# ── 媒体 part 计价助手（P2-F：breakdown 与管线门控复用同一口径） ──────────────


def test_estimate_media_part_tokens_dimension_aware_cap():
    part = {"type": "image_url", "image_url": {"url": _png(2000, 2000)}}

    assert estimate_media_part_tokens(part) == 4784


def test_estimate_media_part_tokens_small_image_floor_free():
    part = {"type": "image_url", "image_url": {"url": _gif(320, 200)}}

    assert estimate_media_part_tokens(part) == 86  # (320*200+749)//750


def test_estimate_media_part_tokens_unparseable_falls_back():
    part = {"type": "image_url", "image_url": {"url": "https://x/y.png"}}

    assert estimate_media_part_tokens(part) == MEDIA_PART_TOKENS


def test_estimate_media_part_tokens_anthropic_base64_shape():
    data = base64.b64encode(
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", 2000, 2000)
    ).decode()
    part = {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": data},
    }

    assert estimate_media_part_tokens(part) == 4784


def test_estimate_media_part_tokens_input_image_shape():
    part = {"type": "input_image", "url": _png(1000, 1000)}

    assert estimate_media_part_tokens(part) == 1334


def test_estimate_media_part_tokens_non_media_and_video():
    assert estimate_media_part_tokens({"type": "text", "text": "hi"}) == 0
    assert estimate_media_part_tokens({"type": "video"}) == MEDIA_PART_TOKENS
