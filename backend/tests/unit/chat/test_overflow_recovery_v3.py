"""v7 P0-5：溢出恢复扩展（媒体剥离 + 新特征串）单元测试。"""

from __future__ import annotations

import pytest

from backend.chat.overflow_recovery import strip_media_for_retry, usage_prompt_tokens

pytestmark = pytest.mark.unit


def _msg_with_image():
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "看看这张图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    }


def _msg_with_video():
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "分析视频"},
            {"type": "video", "source": {"type": "url", "url": "https://..."}},
        ],
    }


def test_strip_media_removes_image_blocks():
    msg = _msg_with_image()
    stripped = strip_media_for_retry([msg])
    assert len(stripped) == 1
    content = stripped[0]["content"]
    # 图片块被移除
    assert all(part.get("type") != "image_url" for part in content)
    # 文本块保留
    assert any(part.get("type") == "text" for part in content)


def test_strip_media_removes_video_blocks():
    msg = _msg_with_video()
    stripped = strip_media_for_retry([msg])
    content = stripped[0]["content"]
    assert all(part.get("type") != "video" for part in content)


def test_strip_media_preserves_text_only_messages():
    msg = {"role": "user", "content": "纯文本消息"}
    stripped = strip_media_for_retry([msg])
    assert stripped[0]["content"] == "纯文本消息"


def test_strip_media_multiple_messages():
    msgs = [_msg_with_image(), {"role": "user", "content": "文本"}, _msg_with_video()]
    stripped = strip_media_for_retry(msgs)
    assert len(stripped) == 3
    # 第二条纯文本不变
    assert stripped[1]["content"] == "文本"


def test_strip_media_empty_list():
    assert strip_media_for_retry([]) == []


def test_usage_prompt_tokens_openai_format():
    usage = {"prompt_tokens": 15000, "completion_tokens": 500}
    assert usage_prompt_tokens(usage) == 15000


def test_usage_prompt_tokens_anthropic_format():
    usage = {"input_tokens": 12000, "cache_read_input_tokens": 3000}
    assert usage_prompt_tokens(usage) == 15000


def test_usage_prompt_tokens_prefers_prompt_tokens():
    # OpenAI 格式优先（已含缓存命中）
    usage = {"prompt_tokens": 15000, "input_tokens": 12000}
    assert usage_prompt_tokens(usage) == 15000


def test_usage_prompt_tokens_invalid_input():
    assert usage_prompt_tokens(None) == 0
    assert usage_prompt_tokens({}) == 0
    assert usage_prompt_tokens({"prompt_tokens": -100}) == 0
    assert usage_prompt_tokens({"prompt_tokens": "not_a_number"}) == 0


def test_strip_media_only_message_gets_placeholder():
    """P2-E: 纯媒体消息剥离后保留 text 占位（避免空 content 被 provider 拒绝）。"""
    msg = {
        "role": "user",
        "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
        ],
    }

    stripped = strip_media_for_retry([msg])

    content = stripped[0]["content"]
    assert content
    assert all(part.get("type") == "text" for part in content)
    assert "媒体内容" in content[0]["text"]
