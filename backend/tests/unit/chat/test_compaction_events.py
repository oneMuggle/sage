"""v6 Compaction Events 单元测试（v7 P0-5 补测）。"""

from __future__ import annotations

import pytest

from backend.chat.compaction_events import (
    CompactionEvent,
    CompactionEventKind,
    CompactionOutcome,
    CompactionTrigger,
    _empty_stats,
)

pytestmark = pytest.mark.unit


def test_event_kind_values():
    assert CompactionEventKind.SUMMARY == "summary"
    assert CompactionEventKind.MECHANICAL == "mechanical"
    assert CompactionEventKind.OVERFLOW == "overflow"


def test_trigger_values():
    assert CompactionTrigger.TURN_THRESHOLD == "turn_threshold"
    assert CompactionTrigger.MANUAL == "manual"
    assert CompactionTrigger.PREPARED_SPLICE == "prepared_splice"


def test_outcome_values():
    assert CompactionOutcome.COMMITTED == "committed"
    assert CompactionOutcome.FAILED == "failed"
    assert CompactionOutcome.SKIPPED == "skipped"


def test_compaction_event_dataclass():
    event = CompactionEvent(
        kind=CompactionEventKind.SUMMARY,
        trigger=CompactionTrigger.TURN_THRESHOLD,
        outcome=CompactionOutcome.COMMITTED,
        tokens_before=15000,
        tokens_after=3000,
        layers_applied=("microcompact", "first_aid"),
        timestamp=1700000000.0,
        session_id="sess_abc",
    )
    assert event.session_id == "sess_abc"
    assert event.kind == CompactionEventKind.SUMMARY
    assert event.tokens_before == 15000
    assert event.tokens_after == 3000
    assert event.layers_applied == ("microcompact", "first_aid")


def test_empty_stats_structure():
    stats = _empty_stats(days=7)
    assert "window_days" in stats
    assert stats["window_days"] == 7
    assert "total_events" in stats
    assert stats["total_events"] == 0
    assert "kinds" in stats
    assert "outcomes" in stats
    assert "triggers" in stats
