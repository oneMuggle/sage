"""P2-C: surface_ops —— append/replace 折叠与 replace op 构建。"""

from __future__ import annotations

import json

import pytest

from backend.chat.surface_ops import (
    active_message_ids,
    build_replace_op,
    fold_surface,
)


def _append(seq, mid, role="user", content="hello", **extra):
    payload = {"id": mid, "role": role, "content": content}
    payload.update(extra)
    return {
        "seq": seq,
        "type": "message.appended",
        "payload": payload,
        "surface_op": None,
    }


def _replace(seq, mid, op, content="summary"):
    return {
        "seq": seq,
        "type": "message.appended",
        "payload": {"id": mid, "role": "assistant", "content": content},
        "surface_op": op,
    }


def test_fold_appends_only():
    fold = fold_surface([_append(1, "a"), _append(2, "b")])
    assert fold.nodes == (1, 2)
    assert fold.shadowed == ()


def test_single_replace_shadows_range():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        _append(3, "c"),
        _append(4, "d"),
        _replace(
            5, "s", {"op": "replace", "start_seq": 2, "end_seq": 3, "shadowed_seqs": [2, 3]}
        ),
    ]
    fold = fold_surface(events)
    assert fold.nodes == (1, 5, 4)
    assert fold.shadowed == (2, 3)
    assert active_message_ids(events) == ["a", "s", "d"]


def test_sequential_replace_uses_positions():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        _append(3, "c"),
        _replace(
            4, "s1", {"op": "replace", "start_seq": 1, "end_seq": 2, "shadowed_seqs": [1, 2]}
        ),
        _append(5, "d"),
        # 当前 surface = [s1(4), c(3), d(5)]；遮蔽前缀 [s1, c]：
        # 端点按位置解析，start_seq(4) > end_seq(3) 合法。
        _replace(
            6, "s2", {"op": "replace", "start_seq": 4, "end_seq": 3, "shadowed_seqs": [4, 3]}
        ),
    ]
    fold = fold_surface(events)
    assert fold.nodes == (6, 5)
    assert active_message_ids(events) == ["s2", "d"]


def test_replace_endpoint_missing_raises():
    events = [
        _append(1, "a"),
        _replace(
            2, "s", {"op": "replace", "start_seq": 9, "end_seq": 9, "shadowed_seqs": [9]}
        ),
    ]
    with pytest.raises(ValueError, match="端点不在当前 surface"):
        fold_surface(events)


def test_replace_shadow_mismatch_raises():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        _replace(
            3, "s", {"op": "replace", "start_seq": 1, "end_seq": 2, "shadowed_seqs": [1]}
        ),
    ]
    with pytest.raises(ValueError, match="shadowed_seqs"):
        fold_surface(events)


def test_build_replace_op_contiguous():
    events = [_append(1, "a"), _append(2, "b"), _append(3, "c")]
    op = build_replace_op(events, ["a", "b"])
    assert op is not None
    assert op["op"] == "replace"
    assert op["start_seq"] == 1
    assert op["end_seq"] == 2
    assert op["shadowed_seqs"] == [1, 2]
    assert op["shadowed_token_count"] > 0


def test_build_replace_op_non_contiguous_returns_none():
    events = [_append(1, "a"), _append(2, "b"), _append(3, "c")]
    assert build_replace_op(events, ["a", "c"]) is None


def test_build_replace_op_unknown_id_returns_none():
    assert build_replace_op([_append(1, "a")], ["a", "zzz"]) is None


def test_build_replace_op_accounts_prior_replacement():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        _append(3, "c"),
        _replace(
            4, "s1", {"op": "replace", "start_seq": 1, "end_seq": 2, "shadowed_seqs": [1, 2]}
        ),
        _append(5, "d"),
    ]
    # 当前 surface = [s1(4), c(3), d(5)]；第二次压缩遮蔽前缀 [s1, c]。
    # 注意 start_seq(4) > end_seq(3)：replace 端点按 surface 位置解析，
    # 不假设 seq 数值单调（DSH 语义）。
    op = build_replace_op(events, ["s1", "c"])
    assert op is not None
    assert op["shadowed_seqs"] == [4, 3]
    assert op["start_seq"] == 4
    assert op["end_seq"] == 3


def test_fold_accepts_json_string_op():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        {
            "seq": 3,
            "type": "message.appended",
            "payload": {"id": "s", "role": "assistant", "content": "x"},
            "surface_op": json.dumps(
                {"op": "replace", "start_seq": 1, "end_seq": 2, "shadowed_seqs": [1, 2]}
            ),
        },
    ]
    assert fold_surface(events).nodes == (3,)
