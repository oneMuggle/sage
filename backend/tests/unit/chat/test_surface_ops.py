"""P2-C: surface_ops —— append/replace 折叠与 replace op 构建。"""

from __future__ import annotations

import json

import pytest

from backend.chat.surface_ops import (
    active_message_ids,
    build_replace_op,
    fold_surface,
    ordered_appended_events,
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


# ==================== ordered_appended_events（v8 投影排序） ====================


def _ids(events):
    return [e["payload"]["id"] for e in events]


def test_ordered_appended_events_fast_path_without_replace():
    events = [
        _append(1, "a"),
        {"seq": 2, "type": "compaction.performed", "payload": {"deleted_ids": []}},
        _append(3, "b"),
    ]

    ordered, used_fold = ordered_appended_events(events)

    assert used_fold is False
    # 原始事件对象原样返回（不是副本），顺序即输入顺序
    assert ordered == [events[0], events[2]]
    assert ordered[0] is events[0]


def test_ordered_appended_events_single_replace_inserts_at_shadow_position():
    first = _append(1, "a")
    second = _append(2, "b")
    third = _append(3, "c")
    fourth = _append(4, "d")
    continuation = _replace(
        5, "s", {"op": "replace", "start_seq": 2, "end_seq": 3, "shadowed_seqs": [2, 3]}
    )

    ordered, used_fold = ordered_appended_events(
        [first, second, third, fourth, continuation]
    )

    assert used_fold is True
    assert _ids(ordered) == ["a", "s", "d"]
    assert ordered[1] is continuation


def test_ordered_appended_events_two_replaces_start_seq_after_end_seq():
    events = [
        _append(1, "sys"),
        _append(2, "u1"),
        _append(3, "a1"),
        _append(4, "u2"),
        {"seq": 5, "type": "compaction.performed", "payload": {"deleted_ids": ["u1", "a1"]}},
        _replace(
            6,
            "s1",
            {"op": "replace", "start_seq": 2, "end_seq": 3, "shadowed_seqs": [2, 3]},
        ),
        _append(7, "u3"),
        _append(8, "a2"),
        {"seq": 9, "type": "compaction.performed", "payload": {"deleted_ids": ["s1", "u2"]}},
        _replace(
            10,
            "s2",
            {"op": "replace", "start_seq": 6, "end_seq": 4, "shadowed_seqs": [6, 4]},
        ),
        _append(11, "u4"),
    ]

    ordered, used_fold = ordered_appended_events(events)

    assert used_fold is True
    assert _ids(ordered) == ["sys", "s2", "u3", "a2", "u4"]


def test_ordered_appended_events_missing_endpoint_raises():
    events = [
        _append(1, "a"),
        _replace(
            2, "s", {"op": "replace", "start_seq": 1, "end_seq": 99, "shadowed_seqs": [1]}
        ),
    ]

    with pytest.raises(ValueError, match="端点"):
        ordered_appended_events(events)


def test_ordered_appended_events_duplicate_seq_raises():
    events = [
        _append(1, "a"),
        _append(1, "b"),
        _replace(
            2, "s", {"op": "replace", "start_seq": 1, "end_seq": 1, "shadowed_seqs": [1]}
        ),
    ]

    with pytest.raises(ValueError, match="重复"):
        ordered_appended_events(events)


def test_ordered_appended_events_missing_seq_with_replace_raises():
    events = [
        {"type": "message.appended", "payload": {"id": "a"}, "surface_op": None},
        _replace(
            2, "s", {"op": "replace", "start_seq": 1, "end_seq": 1, "shadowed_seqs": [1]}
        ),
    ]

    with pytest.raises(ValueError, match="seq"):
        ordered_appended_events(events)


def test_ordered_appended_events_accepts_json_string_replace_op():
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

    ordered, used_fold = ordered_appended_events(events)

    assert used_fold is True
    assert _ids(ordered) == ["s"]


# ==================== message.deleted 消费（v8 rewind parity） ====================


def _deleted(seq, mid):
    return {
        "seq": seq,
        "type": "message.deleted",
        "payload": {"id": mid, "reason": "answer_version_archive"},
        "surface_op": None,
    }


def test_fold_removes_deleted_nodes():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        _append(3, "c"),
        _deleted(4, "b"),
    ]

    fold = fold_surface(events)

    assert fold.nodes == (1, 3)
    assert active_message_ids(events) == ["a", "c"]


def test_fold_delete_of_shadowed_node_is_noop():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        _append(3, "c"),
        _replace(
            4, "s", {"op": "replace", "start_seq": 2, "end_seq": 2, "shadowed_seqs": [2]}
        ),
        _deleted(5, "b"),
    ]

    assert fold_surface(events).nodes == (1, 4, 3)


def test_fold_replacement_node_can_be_deleted():
    events = [
        _append(1, "a"),
        _append(2, "b"),
        _replace(
            3, "s", {"op": "replace", "start_seq": 1, "end_seq": 2, "shadowed_seqs": [1, 2]}
        ),
        _deleted(4, "s"),
    ]

    assert fold_surface(events).nodes == ()


def test_build_replace_op_ignores_deleted_nodes():
    """归档删除的死节点不阻断前缀连续性：跨死节点的 [u1, r0] 可折叠。"""
    events = [
        _append(1, "u1"),
        _append(2, "a0"),
        _append(3, "a1"),
        _append(4, "r0"),
        _deleted(5, "a0"),
        _deleted(6, "a1"),
    ]

    op = build_replace_op(events, ["u1", "r0"])

    assert op is not None
    assert op["shadowed_seqs"] == [1, 4]


def test_no_delete_events_behavior_unchanged():
    events = [_append(1, "a"), _append(2, "b")]

    assert fold_surface(events).nodes == (1, 2)
