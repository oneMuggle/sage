"""压缩遥测 v34：迁移列/写入/统计。"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

from backend.chat.compaction_events import (
    CompactionEvent,
    CompactionEventKind,
    CompactionOutcome,
    CompactionTrigger,
    _empty_stats,
)
from backend.data.migrations.v34_compaction_telemetry import (
    _v34_compaction_telemetry,
)


def _legacy_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE compaction_events ("
        "id TEXT PRIMARY KEY, session_id TEXT, kind TEXT NOT NULL,"
        "trigger_kind TEXT NOT NULL, outcome TEXT NOT NULL,"
        "tokens_before INTEGER NOT NULL DEFAULT 0,"
        "tokens_after INTEGER NOT NULL DEFAULT 0,"
        "layers_applied TEXT NOT NULL DEFAULT '[]',"
        "created_at INTEGER NOT NULL)"
    )
    return conn


def test_v34_adds_telemetry_columns_idempotently():
    conn = _legacy_conn()
    try:
        _v34_compaction_telemetry(conn)
        _v34_compaction_telemetry(conn)
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(compaction_events)")
        }
        assert {"duration_ms", "failure_class", "layer_savings"} <= columns
    finally:
        conn.close()


def test_event_dataclass_carries_telemetry_defaults():
    event = CompactionEvent(
        kind=CompactionEventKind.MECHANICAL,
        trigger=CompactionTrigger.TURN_THRESHOLD,
        outcome=CompactionOutcome.COMMITTED,
    )
    assert event.duration_ms == 0
    assert event.failure_class == ""
    assert event.layer_savings == {}


def test_empty_stats_has_telemetry_keys():
    stats = _empty_stats(days=7)
    assert stats["avg_duration_ms"] == 0
    assert stats["failure_classes"] == {}


def test_record_and_stats_include_duration_and_failure(monkeypatch):
    conn = _legacy_conn()
    _v34_compaction_telemetry(conn)
    fake = SimpleNamespace(get_connection=lambda: conn)
    monkeypatch.setattr("backend.data.database.get_database", lambda: fake)
    from backend.chat.compaction_events import (
        get_compaction_stats,
        record_compaction_event,
    )

    record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.MECHANICAL,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.COMMITTED,
            tokens_before=1000,
            tokens_after=400,
            duration_ms=123,
            layer_savings={"microcompact": 600},
        )
    )
    record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.SUMMARY,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.FAILED,
            duration_ms=45,
            failure_class="TimeoutError",
        )
    )
    stats = get_compaction_stats(days=0)
    assert stats["avg_duration_ms"] == 84
    assert stats["failure_classes"] == {"TimeoutError": 1}
