"""P1-A: 摘要输入采样细化（老 user 优先 + 单行预算裁剪）。"""

from __future__ import annotations

from backend.chat.compaction import sample_messages_for_summary


def _msg(role, content):
    return {"role": role, "content": content}


def test_short_input_unchanged():
    msgs = [_msg("user", "m{}".format(i)) for i in range(5)]
    lines, omitted = sample_messages_for_summary(msgs, 10_000)
    assert omitted == 0
    assert len(lines) == 5


def test_middle_band_prefers_user_messages():
    """中段均匀采样容易吞掉稀疏的用户意图；P1-A 起优先保留老 user 行。"""
    msgs = []
    for i in range(60):
        if i == 30:
            msgs.append(_msg("user", "USER-INTENT-42 keep me"))
        else:
            msgs.append(_msg("assistant", "a{:03d} ".format(i) + "x" * 1100))
    lines, omitted = sample_messages_for_summary(msgs, max_chars=6000)
    assert omitted > 0
    assert any("USER-INTENT-42" in line for line in lines)


def test_overlong_line_fitted_with_tail():
    """装不下单行时按"头 60% + 尾 40%"裁剪，尾部诊断信息不丢。"""
    msgs = [_msg("user", "start")]
    msgs.append(_msg("assistant", "h" * 5000 + "TAIL-MARKER-XYZ"))
    msgs.extend(_msg("user", "u{}".format(i)) for i in range(20))
    lines, _omitted = sample_messages_for_summary(msgs, max_chars=500)
    assert any("…" in line for line in lines)
    assert any("TAIL-MARKER-XYZ" in line for line in lines)


def test_total_chars_bounded():
    msgs = [_msg("user", "m{:03d} ".format(i) + "x" * 900) for i in range(80)]
    lines, _omitted = sample_messages_for_summary(msgs, max_chars=8000)
    assert sum(len(line) for line in lines) <= 8000 + 500
