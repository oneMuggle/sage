# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""v8：事件投影消费 surface_op —— surface fold / 回退矩阵测试。

核心契约：真实压缩（P2-C 之后续接事件带 ``surface_op``）后，
``events_to_history`` 按 **surface 顺序** 输出（续接摘要位于被遮蔽前缀
位置），与 ``db_rows_to_history`` 逐条一致；任何不完整/异常事件流
（旧会话无 op、续接缺失、shadowed 不一致、重新生成删端点）自动回退
到追加序，与改造前行为逐字节一致。
"""

from __future__ import annotations

import pytest

from backend.chat.event_projection import events_to_history
from backend.chat.history_context import db_rows_to_history
from backend.data.session_event_repo import (
    EVENT_COMPACTION_PERFORMED,
    EVENT_MESSAGE_DELETED,
    SessionEventRepository,
)
from backend.data.session_repo import Message, MessageRepository
from backend.tests.conftest import ensure_session

pytestmark = pytest.mark.unit


def _msg(sid, idx, role, content, created_at, **kwargs):
    return Message(
        id=f"msg-{idx:03d}",
        session_id=sid,
        role=role,
        content=content,
        created_at=created_at,
        **kwargs,
    )


def _append(seq, mid, role="user", content="x", **payload_extra):
    payload = {"id": mid, "role": role, "content": content}
    payload.update(payload_extra)
    return {
        "seq": seq,
        "type": "message.appended",
        "payload": payload,
        "surface_op": None,
    }


def _replace(seq, mid, start, end, shadowed, role="assistant", content="[摘要]"):
    return {
        "seq": seq,
        "type": "message.appended",
        "payload": {"id": mid, "role": role, "content": content},
        "surface_op": {
            "op": "replace",
            "start_seq": start,
            "end_seq": end,
            "shadowed_seqs": shadowed,
        },
    }


def _compaction(seq, deleted, continuation_id):
    return {
        "seq": seq,
        "type": "compaction.performed",
        "payload": {"deleted_ids": deleted, "continuation_id": continuation_id},
    }


def _deleted(seq, mid):
    return {
        "seq": seq,
        "type": EVENT_MESSAGE_DELETED,
        "payload": {"id": mid},
    }


def _db_history(sid):
    rows = MessageRepository().get_by_session(sid, limit=100000)
    return db_rows_to_history(rows)


def _events(sid):
    return SessionEventRepository().get_by_session(sid)


# ==================== 真实压缩：surface 投影 ====================


def test_single_compaction_projects_continuation_before_tail(setup_test_db):
    sid = "s-v8-single"
    ensure_session(setup_test_db, sid)
    repo = MessageRepository()
    base = 1700000000000

    prefix = [_msg(sid, i, "user", f"前缀{i}", base + i) for i in (1, 2, 3)]
    for m in prefix:
        repo.save(m)
    tail = _msg(sid, 4, "assistant", "保留的尾部", base + 4)
    repo.save(tail)

    # 生产语义：续接 created_at = first_kept - 1ms（DB 排列在保留尾之前）
    continuation = _msg(sid, 5, "assistant", "[上下文已压缩] 摘要", tail.created_at - 1)
    repo.replace_prefix_with_continuation(sid, [m.id for m in prefix], continuation)

    events = _events(sid)
    surface_history = events_to_history(events)
    legacy_history = events_to_history(events, surface_fold=False)

    assert surface_history == _db_history(sid)
    assert surface_history == [
        {"role": "assistant", "content": "[上下文已压缩] 摘要"},
        {"role": "assistant", "content": "保留的尾部"},
    ]
    # 追加序仍是"尾在后"——证明表面投影确实折叠过
    assert legacy_history == [
        {"role": "assistant", "content": "保留的尾部"},
        {"role": "assistant", "content": "[上下文已压缩] 摘要"},
    ]


def test_two_compactions_surface_order_and_start_after_end(setup_test_db):
    sid = "s-v8-double"
    ensure_session(setup_test_db, sid)
    repo = MessageRepository()
    base = 1700000000000

    u1 = _msg(sid, 1, "user", "u1", base + 1)
    a1 = _msg(sid, 2, "assistant", "a1", base + 2)
    u2 = _msg(sid, 3, "user", "u2", base + 3)
    for m in (u1, a1, u2):
        repo.save(m)
    s1 = _msg(sid, 4, "assistant", "[摘要一]", u2.created_at - 1)
    repo.replace_prefix_with_continuation(sid, [u1.id, a1.id], s1)

    u3 = _msg(sid, 5, "user", "u3", base + 10)
    a2 = _msg(sid, 6, "assistant", "a2", base + 11)
    repo.save(u3)
    repo.save(a2)
    s2 = _msg(sid, 7, "assistant", "[摘要二]", u3.created_at - 1)
    repo.replace_prefix_with_continuation(sid, [s1.id, u2.id], s2)

    events = _events(sid)
    assert events_to_history(events) == _db_history(sid)
    assert events_to_history(events) == [
        {"role": "assistant", "content": "[摘要二]"},
        {"role": "user", "content": "u3"},
        {"role": "assistant", "content": "a2"},
    ]

    # 第二次 replace 按 surface 位置遮蔽 [s1(seq 更大), u2] → start_seq > end_seq
    ops = [
        e.surface_op
        for e in events
        if e.type == "message.appended" and e.surface_op is not None
    ]
    assert len(ops) == 2
    assert ops[1]["start_seq"] > ops[1]["end_seq"]


def test_separator_slicing_uses_surface_order(setup_test_db):
    """压缩发生在 separator 之前：surface 顺序下续接在段切片外（与 DB 一致）。"""
    sid = "s-v8-sep"
    ensure_session(setup_test_db, sid)
    repo = MessageRepository()
    base = 1700000000000

    u1 = _msg(sid, 1, "user", "旧段用户", base + 1)
    a1 = _msg(sid, 2, "assistant", "旧段回答", base + 2)
    repo.save(u1)
    repo.save(a1)
    sep = _msg(sid, 3, "system", "--- 话题切换 ---", base + 3, subtype="topic_separator")
    repo.save(sep)
    u2 = _msg(sid, 4, "user", "新段用户", base + 4)
    repo.save(u2)

    continuation = _msg(sid, 5, "assistant", "[旧段摘要]", sep.created_at - 1)
    repo.replace_prefix_with_continuation(sid, [u1.id, a1.id], continuation)

    events = _events(sid)
    history = events_to_history(events)

    assert history == _db_history(sid)
    assert history == [{"role": "user", "content": "新段用户"}]


# ==================== 回退矩阵（纯事件，不落库） ====================


def _legacy_append_order(events):
    return events_to_history(events, surface_fold=False)


def test_legacy_compaction_without_op_falls_back():
    events = [
        _append(1, "m1", content="一"),
        _append(2, "m2", content="二"),
        _compaction(3, ["m1", "m2"], "cont"),
        _append(4, "cont", role="assistant", content="[旧摘要]"),
        _append(5, "tail", role="assistant", content="尾"),
    ]

    assert events_to_history(events) == _legacy_append_order(events)
    assert events_to_history(events) == [
        {"role": "assistant", "content": "[旧摘要]"},
        {"role": "assistant", "content": "尾"},
    ]


def test_mixed_log_missing_op_falls_back_whole_session():
    events = [
        _append(1, "m1"),
        _append(2, "m2"),
        _compaction(3, ["m1"], "c1"),
        _replace(4, "c1", 1, 1, [1], content="摘要一"),
        _append(5, "m3"),
        _compaction(6, ["c1", "m2"], "c2"),
        # 第二次续接缺 op（旧会话 / build_replace_op 当时返回 None）
        _append(7, "c2", role="assistant", content="摘要二"),
        _append(8, "tail", role="assistant", content="尾"),
    ]

    assert events_to_history(events) == _legacy_append_order(events)


def test_compaction_with_missing_continuation_falls_back():
    events = [
        _append(1, "m1"),
        _compaction(2, ["m1"], "missing-cont"),
        _append(3, "tail", role="assistant", content="尾"),
    ]

    assert events_to_history(events) == _legacy_append_order(events)


def test_shadowed_mismatch_falls_back():
    events = [
        _append(1, "m1"),
        _append(2, "m2"),
        _compaction(3, ["m1", "m2"], "cont"),
        _replace(4, "cont", 1, 1, [1]),  # shadowed 只覆盖 m1，与 deleted_ids 不一致
    ]

    assert events_to_history(events) == _legacy_append_order(events)


def test_dropped_endpoint_event_falls_back_without_raise():
    """模拟 answer_versions.drop_excluded 物理删除续接事件（replace 端点）。"""
    events = [
        _append(1, "m1"),
        _append(2, "m2"),
        _compaction(3, ["m1", "m2"], "cont"),
        _replace(4, "cont", 1, 2, [1, 2]),
        _append(5, "tail", role="assistant", content="尾"),
    ]
    without_cont = [e for e in events if e["payload"].get("id") != "cont"]

    # 不抛错；回退追加序（与旧行为一致）
    assert events_to_history(without_cont) == _legacy_append_order(without_cont)


def test_duplicate_seq_with_replace_falls_back():
    events = [
        _append(1, "m1"),
        _append(1, "m1-dup"),
        _compaction(2, ["m1"], "cont"),
        _replace(3, "cont", 1, 1, [1]),
    ]

    assert events_to_history(events) == _legacy_append_order(events)


def test_message_deleted_after_replace_keeps_order():
    events = [
        _append(1, "m1"),
        _append(2, "m2"),
        _compaction(3, ["m1", "m2"], "cont"),
        _replace(4, "cont", 1, 2, [1, 2], content="摘要"),
        _append(5, "u3", content="u3"),
        _append(6, "a2", role="assistant", content="a2"),
        _deleted(7, "u3"),
    ]

    assert events_to_history(events) == [
        {"role": "assistant", "content": "摘要"},
        {"role": "assistant", "content": "a2"},
    ]


def test_surface_fold_disabled_keeps_legacy_output():
    # 生产形态：续接事件追加在保留尾之后，surface 语义位于保留尾之前
    events = [
        _append(1, "m1"),
        _append(2, "m2"),
        _append(3, "tail", role="assistant", content="尾"),
        _compaction(4, ["m1", "m2"], "cont"),
        _replace(5, "cont", 1, 2, [1, 2], content="摘要"),
    ]

    assert events_to_history(events, surface_fold=False) == [
        {"role": "assistant", "content": "尾"},
        {"role": "assistant", "content": "摘要"},
    ]
    assert events_to_history(events) == [
        {"role": "assistant", "content": "摘要"},
        {"role": "assistant", "content": "尾"},
    ]


def test_append_only_and_empty_logs_unchanged():
    events = [
        _append(1, "u1", content="你好"),
        _append(2, "a1", role="assistant", content="在"),
    ]
    assert events_to_history(events) == events_to_history(
        events, surface_fold=False
    )
    assert events_to_history([]) == []


def test_compaction_event_type_constant_matches_projection():
    """守卫消费的事件类型常量与仓储层一致（防拼写漂移）。"""
    assert EVENT_COMPACTION_PERFORMED == "compaction.performed"
