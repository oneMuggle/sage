"""Task 7: /memory/governance 汇总计数与最近运行。"""
from __future__ import annotations

import pytest

from backend.api import legacy_memory_governance_routes as gov
from backend.tests.conftest import ensure_session


def test_counts_and_last_runs(monkeypatch: pytest.MonkeyPatch, setup_test_db) -> None:
    db = setup_test_db
    ensure_session(db, "sess", title="治理会话")
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO memories_episodic (id, content, importance, created_at, is_valid)"
        " VALUES (?,?,?,?,?)",
        ["e1", "情景", 5, 1000, 1],
    )
    conn.execute(
        "INSERT INTO memories_semantic (id, content, created_at) VALUES (?,?,?)",
        ["s1", "语义", 1000],
    )
    conn.execute(
        "INSERT INTO session_summaries (id, session_id, content, created_at_ms, updated_at_ms, status)"
        " VALUES (?,?,?,?,?,?)",
        ["sm1", "sess", "摘要", 1000, 1000, "ready"],
    )
    conn.execute(
        "INSERT INTO working_memory_snapshot (session_id, role, content, tokens, timestamp, created_at)"
        " VALUES (?,?,?,?,?,?)",
        ["sess", "user", "hi", 1, 1.0, 1000],
    )
    conn.execute(
        "INSERT INTO evolution_log (id, evolution_type, description, status, created_at)"
        " VALUES (?,?,?,?,?)",
        ["log1", "memory_pruning", "修剪完成", "success", 2000],
    )
    conn.commit()

    class _MM:
        class episodic:  # noqa: N801 — 测试替身按真实属性名挂载
            db = None

    _MM.episodic.db = db
    monkeypatch.setattr(gov, "get_memory_manager", lambda: _MM())

    result = gov.get_memory_governance()
    assert result["counts"]["episodic"] == 1
    assert result["counts"]["semantic"] == 1
    assert result["counts"]["summaries"] == 1
    assert result["counts"]["working_sessions"] == 1
    assert result["last_runs"]["memory_pruning"]["status"] == "success"
    assert result["last_runs"]["memory_reflection"] is None
    assert result["policy"]["quality_threshold"] == 0.55
