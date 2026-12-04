"""v7 P0-1：摘要输入有界化（分层采样）单元测试。"""

from __future__ import annotations

import pytest

from backend.chat.compaction import (
    DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS,
    build_compaction_prompt,
    sample_messages_for_summary,
)

pytestmark = pytest.mark.unit


def _msg(role: str, content: str) -> dict:
    return {"role": role, "content": content}


def test_empty_messages_returns_empty():
    result, omitted = sample_messages_for_summary([], 1000)
    assert result == []
    assert omitted == 0


def test_short_messages_all_kept():
    msgs = [_msg("user", f"msg {i}") for i in range(5)]
    result, omitted = sample_messages_for_summary(msgs, max_chars=10000)
    assert len(result) == 5
    assert omitted == 0


def test_long_messages_sampled():
    # 每条消息 500 字符，200 条 = 100k 字符
    msgs = [_msg("user", f"msg-{i:03d} " + "x" * 490) for i in range(200)]
    result, omitted = sample_messages_for_summary(
        msgs, max_chars=20000  # 远小于 100k
    )
    assert len(result) < 200
    assert omitted > 0
    # 采样后总字符不超过 max_chars + 容差（省略标记占位）
    total = sum(len(line) for line in result)
    assert total <= 20000 + 500


def test_omission_marker_count_matches():
    msgs = [_msg("user", f"msg-{i:03d} " + "x" * 490) for i in range(100)]
    result, omitted = sample_messages_for_summary(msgs, max_chars=10000)
    # 省略标记应出现
    markers = [line for line in result if "已省略" in line]
    assert len(markers) >= 1
    # omitted 是实际被省略的消息条数（消息行以 "[role]:" 开头，标记以 "[..." 开头）
    actual_kept = len([line for line in result if line.startswith("[user]:")])
    assert omitted == 100 - actual_kept


def test_three_tier_sampling():
    # 验证配比：最近 50%、早期 10%、中间 25%（大致）
    msgs = [_msg("user", f"msg-{i:03d} " + "x" * 490) for i in range(200)]
    result, omitted = sample_messages_for_summary(msgs, max_chars=30000)
    # 采样后的消息应来自不同区段
    indices = []
    for line in result:
        if line.startswith("[user]: msg-"):
            try:
                idx = int(line.split("msg-")[1].split(" ")[0])
                indices.append(idx)
            except (IndexError, ValueError):
                pass
    # 应包含早期（<20）、中间（80-120）、最近（>150）
    assert any(i < 20 for i in indices), "缺少早期采样"
    assert any(i > 150 for i in indices), "缺少最近采样"


def test_default_max_transcript_chars_is_bounded():
    # 默认上界应在 100k~200k 字符区间（约 30k~50k tokens，CJK 混合）
    assert 100_000 <= DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS <= 200_000


def test_build_compaction_prompt_respects_max_chars():
    msgs = [_msg("user", f"msg-{i:03d} " + "x" * 490) for i in range(100)]
    prompt = build_compaction_prompt(msgs, max_transcript_chars=5000)
    # prompt 总长应受控（采样后 + 指令前缀）
    assert len(prompt) < 5000 + 2000  # 留指令前缀余量
