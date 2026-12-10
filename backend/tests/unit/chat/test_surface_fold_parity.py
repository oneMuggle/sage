"""P2-C: surface fold 对拍。

两条契约：

1. **实现对拍**：seq 空间的 ``fold_surface`` 与 id 空间的独立模型完全一致
   （append/replace 的位置语义）。
2. **DB 位置契约**：续接消息应出现在被遮蔽前缀的位置（messages 表按
   ``created_at = first_kept - 1ms`` 排序即此语义）。

已知分歧（本批不改）：``event_projection.events_to_history`` 按**事件追加
顺序**输出——续接事件在保留尾之后——与 messages 表排序不同。surface 账本
正是为消除这类"模型看到什么"的分歧打地基；投影切换留待 v8 后续步骤。
"""

from __future__ import annotations

from backend.chat.surface_ops import active_message_ids, build_replace_op
from backend.data.session_event_repo import (
    EVENT_COMPACTION_PERFORMED,
    EVENT_MESSAGE_APPENDED,
)


def _append(seq, mid, role="user", content="hello"):
    return {
        "seq": seq,
        "type": EVENT_MESSAGE_APPENDED,
        "payload": {"id": mid, "role": role, "content": content},
        "surface_op": None,
    }


def _continuation(seq, mid, op):
    return {
        "seq": seq,
        "type": EVENT_MESSAGE_APPENDED,
        "payload": {"id": mid, "role": "assistant", "content": "summary"},
        "surface_op": op,
    }


def _compaction(seq, deleted_ids):
    return {
        "seq": seq,
        "type": EVENT_COMPACTION_PERFORMED,
        "payload": {"deleted_ids": list(deleted_ids)},
        "surface_op": None,
    }


def _id_space_model(events):
    """独立的 id 空间折叠模型（逐事件维护活跃列表）。"""
    id_by_seq = {
        event["seq"]: str(event["payload"].get("id"))
        for event in events
        if event["type"] == EVENT_MESSAGE_APPENDED
    }
    active = []
    for event in events:
        if event["type"] != EVENT_MESSAGE_APPENDED:
            continue
        mid = id_by_seq[event["seq"]]
        op = event.get("surface_op") or {}
        if op.get("op") == "replace":
            shadowed_ids = [id_by_seq[seq] for seq in op["shadowed_seqs"]]
            start = active.index(shadowed_ids[0])
            for sid in shadowed_ids:
                active.remove(sid)
            active.insert(start, mid)
        else:
            active.append(mid)
    return active


def _log():
    events = [
        _append(1, "sys", role="system"),
        _append(2, "u1"),
        _append(3, "a1", role="assistant"),
        _append(4, "u2"),
    ]
    # 第一次压缩：遮蔽段首的 u1, a1
    events.append(_compaction(5, ["u1", "a1"]))
    op1 = build_replace_op(events, ["u1", "a1"])
    assert op1 is not None
    events.append(_continuation(6, "s1", op1))
    events.append(_append(7, "u3"))
    events.append(_append(8, "a2", role="assistant"))
    # 第二次压缩：遮蔽当前 surface 前缀 s1, u2
    events.append(_compaction(9, ["s1", "u2"]))
    op2 = build_replace_op(events, ["s1", "u2"])
    assert op2 is not None
    events.append(_continuation(10, "s2", op2))
    events.append(_append(11, "u4"))
    return events


def test_fold_matches_id_space_model():
    events = _log()
    assert active_message_ids(events) == _id_space_model(events)


def test_continuation_sits_at_shadowed_prefix_position():
    """DB 契约：续接消息位于被遮蔽前缀的位置（在保留尾之前）。"""
    events = _log()
    ids = active_message_ids(events)
    assert ids == ["sys", "s2", "u3", "a2", "u4"]


def test_first_op_shadows_original_range():
    events = _log()
    ops = [event["surface_op"] for event in events if event["surface_op"]]
    assert ops[0]["shadowed_seqs"] == [2, 3]


def test_second_op_uses_surface_positions():
    events = _log()
    ops = [event["surface_op"] for event in events if event["surface_op"]]
    # 第二次压缩遮蔽 [s1(6), u2(4)]：按 surface 位置而非 seq 数值。
    assert ops[1]["shadowed_seqs"] == [6, 4]
