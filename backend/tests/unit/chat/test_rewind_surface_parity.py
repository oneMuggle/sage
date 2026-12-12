"""v8 补丁：surface 剔除已删节点后，重新生成 / 版本切换的投影 parity。

根因：重新生成与回答版本切换会物理删除旧行并写 ``message.deleted``；
fold 若继续保留死节点，后续压缩的 replace op 会因前缀"不连续"而无法
生成 → 投影回退追加序 → 与 messages 表排序分歧。本文件钉住：
dead 节点被 fold 剔除后，压缩 op 可生成，事件/表投影逐条一致。
"""

from __future__ import annotations

import pytest

from backend.chat.event_projection import events_to_history
from backend.chat.history_context import db_rows_to_history
from backend.data.answer_version_repo import AnswerVersionRepository
from backend.data.session_event_repo import SessionEventRepository
from backend.data.session_repo import Message, MessageRepository
from backend.tests.conftest import ensure_session

pytestmark = pytest.mark.unit


def _msg(sid, mid, role, content, created_at, **kwargs):
    return Message(
        id=mid,
        session_id=sid,
        role=role,
        content=content,
        created_at=created_at,
        **kwargs,
    )


def _rows_history(sid):
    return db_rows_to_history(MessageRepository().get_by_session(sid, limit=100000))


def _events(sid):
    return SessionEventRepository().get_by_session(sid)


def _contents(history):
    return [item["content"] for item in history]


def _archived_version_id(versions):
    """取第一个真实的归档版本（跳过 list_versions 的 "current" 伪条目）。"""
    return next(v["id"] for v in versions if v["id"] != "current")


# ==================== 重新生成 + 后续压缩 ====================


def test_regen_archive_then_compaction_parity(setup_test_db):
    sid = "s-rewind-regen-1"
    ensure_session(setup_test_db, sid)
    repo = MessageRepository()
    versions = AnswerVersionRepository()

    u1 = _msg(sid, "rw-u1", "user", "问题", 1000)
    a0 = _msg(sid, "rw-a0", "assistant", "旧答案一", 1001)
    a1 = _msg(sid, "rw-a1", "assistant", "旧答案二", 1002)
    for row in (u1, a0, a1):
        repo.save(row)
    # 重新生成：归档旧回答（物理删除 + message.deleted）
    versions.archive_turn(sid, u1.id)

    r0 = _msg(sid, "rw-r0", "assistant", "新答案", 1003)
    repo.save(r0)
    x2 = _msg(sid, "rw-x2", "user", "下一问", 1004)
    repo.save(x2)

    # 下一轮请求前的压缩：压缩 [u1, r0]，保留 x2
    continuation = _msg(sid, "rw-c1", "assistant", "[摘要]", x2.created_at - 1)
    repo.replace_prefix_with_continuation(sid, [u1.id, r0.id], continuation)

    events = _events(sid)
    # 续接事件必须拿到 replace op（死节点 a0/a1 被 fold 剔除后前缀连续）
    cont_event = next(
        e
        for e in events
        if e.type == "message.appended" and e.payload.get("id") == continuation.id
    )
    assert cont_event.surface_op is not None
    seq_to_id = {
        e.seq: str(e.payload.get("id"))
        for e in events
        if e.type == "message.appended"
    }
    shadowed_ids = {seq_to_id[seq] for seq in cont_event.surface_op["shadowed_seqs"]}
    assert shadowed_ids == {u1.id, r0.id}

    assert events_to_history(events) == _rows_history(sid)
    assert _contents(events_to_history(events)) == ["[摘要]", "下一问"]


# ==================== 版本切换 + 后续压缩 ====================


def test_activate_then_compaction_parity(setup_test_db):
    sid = "s-rewind-activate-1"
    ensure_session(setup_test_db, sid)
    repo = MessageRepository()
    versions = AnswerVersionRepository()

    u1 = _msg(sid, "rw2-u1", "user", "问题", 2000)
    a0 = _msg(sid, "rw2-a0", "assistant", "版本A-一", 2001)
    a1 = _msg(sid, "rw2-a1", "assistant", "版本A-二", 2002)
    for row in (u1, a0, a1):
        repo.save(row)
    versions.archive_turn(sid, u1.id)  # 版本 A 入列，旧行进回收站（deleted）

    r0 = _msg(sid, "rw2-r0", "assistant", "版本B", 2003)
    repo.save(r0)
    version_a = _archived_version_id(versions.list_versions(sid)["versions"])
    versions.activate(sid, version_a)  # 归档 B，恢复 A（新 id，旧 created_at）

    x2 = _msg(sid, "rw2-x2", "user", "下一问", 2004)
    repo.save(x2)

    active = MessageRepository().get_by_session(sid, limit=100000)
    restored = [row.id for row in active if row.role == "assistant"]
    assert len(restored) == 2

    continuation = _msg(sid, "rw2-c1", "assistant", "[摘要]", x2.created_at - 1)
    repo.replace_prefix_with_continuation(sid, [u1.id, *restored], continuation)

    events = _events(sid)
    cont_event = next(
        e
        for e in events
        if e.type == "message.appended" and e.payload.get("id") == continuation.id
    )
    assert cont_event.surface_op is not None

    history = events_to_history(events)
    assert history == _rows_history(sid)
    assert _contents(history) == ["[摘要]", "下一问"]


def test_repeated_activation_then_compaction_parity(setup_test_db):
    """A→B→A 多次切换后，压缩仍能生成有效 op 且投影与表一致。"""
    sid = "s-rewind-repeat-1"
    ensure_session(setup_test_db, sid)
    repo = MessageRepository()
    versions = AnswerVersionRepository()

    u1 = _msg(sid, "rw3-u1", "user", "问题", 3000)
    a0 = _msg(sid, "rw3-a0", "assistant", "版本A", 3001)
    for row in (u1, a0):
        repo.save(row)
    versions.archive_turn(sid, u1.id)

    b0 = _msg(sid, "rw3-b0", "assistant", "版本B", 3002)
    repo.save(b0)
    version_a = _archived_version_id(versions.list_versions(sid)["versions"])
    versions.activate(sid, version_a)  # 归档 B，恢复 A'

    # 再切回 B（B 现在是一个版本）
    version_b = _archived_version_id(versions.list_versions(sid)["versions"])
    versions.activate(sid, version_b)  # 归档 A'，恢复 B'

    x2 = _msg(sid, "rw3-x2", "user", "下一问", 3003)
    repo.save(x2)
    active = MessageRepository().get_by_session(sid, limit=100000)
    restored = [row.id for row in active if row.role == "assistant"]
    assert len(restored) == 1

    continuation = _msg(sid, "rw3-c1", "assistant", "[摘要]", x2.created_at - 1)
    repo.replace_prefix_with_continuation(sid, [u1.id, *restored], continuation)

    events = _events(sid)
    assert events_to_history(events) == _rows_history(sid)
    assert _contents(events_to_history(events)) == ["[摘要]", "下一问"]
