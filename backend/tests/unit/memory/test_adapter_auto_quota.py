"""2026-12-11 审查 HIGH 修复：自动记忆日配额计数口径。

覆盖两条自动写入路径且排除手工写入：
- memories_episodic.source='auto'
- user_profile.source='per_turn'（evidence_session_id 归属）
"""
from __future__ import annotations

import time

from backend.adapters.out.memory.adapter import MemoryAdapter
from backend.tests.conftest import ensure_session


def _adapter_with_db(db) -> MemoryAdapter:
    """不触发 __init__ 的轻量装配（仅需 memory_manager.episodic.db）。"""

    class _FakeEpisodic:
        pass

    class _FakeManager:
        pass

    episodic = _FakeEpisodic()
    episodic.db = db
    manager = _FakeManager()
    manager.episodic = episodic
    adapter = MemoryAdapter.__new__(MemoryAdapter)
    adapter.memory_manager = manager
    return adapter


def test_counts_auto_episodic_and_profile_excludes_manual(setup_test_db) -> None:
    db = setup_test_db
    ensure_session(db, "s1")
    now_ms = int(time.time() * 1000)
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO memories_episodic (id, session_id, content, source, created_at, is_valid)"
        " VALUES (?,?,?,?,?,1)",
        ["e-auto", "s1", "自动抽取事实", "auto", now_ms],
    )
    conn.execute(
        "INSERT INTO memories_episodic (id, session_id, content, source, created_at, is_valid)"
        " VALUES (?,?,?,?,?,1)",
        ["e-manual", "s1", "用户手工记忆", "manual", now_ms],
    )
    conn.execute(
        "INSERT INTO user_profile"
        " (id, content, category, created_at, source, evidence_session_id)"
        " VALUES (?,?,?,?,?,?)",
        ["p1", "用户偏好", "preference", now_ms, "per_turn", "s1"],
    )
    conn.execute(
        "INSERT INTO user_profile"
        " (id, content, category, created_at, source, evidence_session_id)"
        " VALUES (?,?,?,?,?,?)",
        ["p2", "用户手工画像", "preference", now_ms, "manual", "s1"],
    )
    conn.commit()

    adapter = _adapter_with_db(db)
    count = adapter.count_auto_memories_since("s1", now_ms - 1000)

    # 仅计 auto episodic + per_turn profile，排除 manual 两条
    assert count == 2
