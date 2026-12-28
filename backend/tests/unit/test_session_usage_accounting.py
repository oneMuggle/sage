"""会话账目接线单测（会话 0129a189 P1-3）。

`usage_events` 有逐条记录，但 `sessions.total_tokens / total_cost` 列恒 0
（session_repo 读得到、从不累加）。本模块验证 `UsageTracker.record` 落库
之后同步累加会话级账目（fail-open）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.services.usage_tracker import UsageTracker

pytestmark = pytest.mark.unit


@pytest.fixture()
def tracker_with_db(monkeypatch, tmp_path: Path) -> UsageTracker:
    """内存库 + 独立 tracker（复用 test_usage_persistence 的 fixture 模式）。"""
    from backend.data import database as database_module
    from backend.data.database import Database

    test_db = Database(":memory:")
    test_db.init_db()
    monkeypatch.setattr(database_module, "_db", test_db)
    return UsageTracker()


def _create_session(session_id: str) -> None:
    from backend.data.database import get_database

    conn = get_database().get_connection()
    conn.execute(
        "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (session_id, "acc-test", 1, 1),
    )
    conn.commit()


def _session_totals(session_id: str):
    from backend.data.database import get_database

    row = get_database().get_connection().execute(
        "SELECT total_tokens, total_cost FROM sessions WHERE id = ?", (session_id,)
    ).fetchone()
    return row["total_tokens"], row["total_cost"]


def test_record_accumulates_session_totals(tracker_with_db):
    _create_session("s-acc")
    _create_session("s-other")

    tracker_with_db.record("gpt-4o", 100, 50, session_id="s-acc")
    tracker_with_db.record("gpt-4o", 20, 30, session_id="s-acc")

    tokens, cost = _session_totals("s-acc")
    assert tokens == 200  # (100+50) + (20+30)
    assert cost > 0
    other_tokens, other_cost = _session_totals("s-other")
    assert other_tokens == 0
    assert other_cost == 0


def test_record_unknown_model_cost_none_still_counts_tokens(tracker_with_db):
    """review M4：成本未知（model 无价目→None）按 0 计，token 账目照常累加。"""
    _create_session("s-nocost")

    tracker_with_db.record("no-such-model-xyz", 12, 8, session_id="s-nocost")

    tokens, cost = _session_totals("s-nocost")
    assert tokens == 20
    assert cost == 0


def test_record_with_none_session_skips_accounting(tracker_with_db):
    # 未归因用量（session_id=None）不得报错
    tracker_with_db.record("gpt-4o", 10, 5, session_id=None)


def test_record_for_missing_session_is_noop(tracker_with_db):
    # 会话行不存在（UPDATE 0 行）不报错
    tracker_with_db.record("gpt-4o", 10, 5, session_id="ghost")


def test_accumulate_session_usage_fail_open(monkeypatch):
    from backend.data import database as database_module
    from backend.services.session_usage_accounting import accumulate_session_usage

    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(database_module, "get_database", _boom)
    # 任何异常 fail-open —— 账目增强不得影响用量落库主路径
    accumulate_session_usage("s", 10, 0.1)
    accumulate_session_usage(None, 10, 0.1)
