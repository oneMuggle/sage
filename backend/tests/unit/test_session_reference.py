"""Unit tests for the session reference resolver.

The resolver feeds the planner with pointers to related past sessions. It must
never break the planner: every failure mode has to degrade to an empty list.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from backend.orchestration.session_reference import (
    SessionReference,
    SessionReferenceResolver,
)


class FakeRepo:
    def __init__(self, sessions):
        self._sessions = sessions

    def list(self, limit=50):
        return self._sessions

    def search(self, query, limit=10):
        return [s for s in self._sessions if query.lower() in s.get("title", "").lower()][:limit]


@dataclass
class ObjectSession:
    """Mimics ``backend.data.session_repo.Session`` (attribute access, epoch ms)."""

    id: str
    title: str
    created_at: int
    updated_at: Optional[int] = None


def _session(sid, title, days_ago=0):
    return {
        "session_id": sid,
        "title": title,
        "created_at": (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(),  # noqa: UP017 — datetime.UTC 是 Py 3.11+, win7 LTS 跑 3.8
        "updated_at": (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(),  # noqa: UP017
        "summary": None,
    }


def _epoch_ms(days_ago=0):
    moment = datetime.now(timezone.utc) - timedelta(days=days_ago)  # noqa: UP017 — datetime.UTC 是 Py 3.11+, win7 LTS 跑 3.8
    return int(moment.timestamp() * 1000)


def test_empty_on_empty_repo():
    resolver = SessionReferenceResolver(FakeRepo([]))
    assert resolver.resolve("any query") == []


def test_keyword_overlap_scores_higher():
    repo = FakeRepo(
        [
            _session("s1", "sage 编排波次优化"),
            _session("s2", "前端主题切换"),
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert results[0].session_id == "s1"


def test_time_decay_penalizes_old_sessions():
    repo = FakeRepo(
        [
            _session("recent", "sage 编排", days_ago=1),
            _session("old", "sage 编排", days_ago=60),
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert results[0].session_id == "recent"


def test_decay_orders_recent_above_older_within_window():
    """Time decay must rank a fresher session above an older one inside the window."""
    repo = FakeRepo(
        [
            _session("older", "sage 编排", days_ago=25),
            _session("recent", "sage 编排", days_ago=1),
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排", max_age_days=30)
    assert [r.session_id for r in results] == ["recent", "older"]
    assert results[0].score > results[1].score


def test_max_age_days_filters_old():
    repo = FakeRepo(
        [
            _session("recent", "sage 编排", days_ago=5),
            _session("old", "sage 编排", days_ago=60),
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排", max_age_days=30)
    assert len(results) == 1
    assert results[0].session_id == "recent"


def test_degrades_to_empty_on_error():
    class BrokenRepo:
        def list(self, limit=50):
            raise RuntimeError("db down")

        def search(self, query, limit=10):
            raise RuntimeError("db down")

    resolver = SessionReferenceResolver(BrokenRepo())
    assert resolver.resolve("query") == []


def test_resolve_returns_session_reference_instances():
    resolver = SessionReferenceResolver(FakeRepo([_session("s1", "sage 编排")]))
    results = resolver.resolve("sage 编排")
    assert isinstance(results[0], SessionReference)
    assert results[0].title == "sage 编排"
    assert results[0].snippet == "sage 编排"


def test_empty_query_returns_empty():
    resolver = SessionReferenceResolver(FakeRepo([_session("s1", "sage 编排")]))
    assert resolver.resolve("   ") == []


def test_limit_zero_returns_empty():
    resolver = SessionReferenceResolver(FakeRepo([_session("s1", "sage 编排")]))
    assert resolver.resolve("sage 编排", limit=0) == []


def test_limit_caps_result_count():
    repo = FakeRepo(
        [
            _session("s1", "sage 编排"),
            _session("s2", "sage 编排"),
            _session("s3", "sage 编排"),
        ]
    )
    resolver = SessionReferenceResolver(repo)
    assert len(resolver.resolve("sage 编排", limit=2)) == 2


# --- naive / mixed timestamp handling -------------------------------------


def test_naive_created_at_is_treated_as_utc():
    """A naive ISO timestamp must not raise and must not drop the session."""
    naive = (datetime.now(timezone.utc) - timedelta(days=3)).replace(tzinfo=None).isoformat()  # noqa: UP017 — datetime.UTC 是 Py 3.11+
    repo = FakeRepo(
        [
            {
                "session_id": "naive",
                "title": "sage 编排",
                "created_at": naive,
                "updated_at": naive,
                "summary": None,
            }
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert len(results) == 1
    assert results[0].session_id == "naive"
    assert results[0].score > 0


def test_naive_created_at_scores_same_as_aware_utc():
    """Naive timestamps are interpreted as UTC, so scores match the aware twin."""
    moment = datetime.now(timezone.utc) - timedelta(days=3)  # noqa: UP017 — datetime.UTC 是 Py 3.11+
    naive_repo = FakeRepo(
        [
            {
                "session_id": "naive",
                "title": "sage 编排",
                "created_at": moment.replace(tzinfo=None).isoformat(),
                "updated_at": moment.replace(tzinfo=None).isoformat(),
                "summary": None,
            }
        ]
    )
    aware_repo = FakeRepo(
        [
            {
                "session_id": "aware",
                "title": "sage 编排",
                "created_at": moment.isoformat(),
                "updated_at": moment.isoformat(),
                "summary": None,
            }
        ]
    )
    naive = SessionReferenceResolver(naive_repo).resolve("sage 编排")[0]
    aware = SessionReferenceResolver(aware_repo).resolve("sage 编排")[0]
    assert naive.score == aware.score


def test_naive_created_at_does_not_nuke_other_sessions():
    """One malformed timestamp must not wipe out the whole result set."""
    naive = (datetime.now(timezone.utc) - timedelta(days=2)).replace(tzinfo=None).isoformat()  # noqa: UP017 — datetime.UTC 是 Py 3.11+
    repo = FakeRepo(
        [
            {
                "session_id": "naive",
                "title": "sage 编排",
                "created_at": naive,
                "updated_at": naive,
                "summary": None,
            },
            _session("aware", "sage 编排"),
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert {r.session_id for r in results} == {"naive", "aware"}


def test_unparsable_created_at_keeps_session_without_decay():
    repo = FakeRepo(
        [
            {
                "session_id": "broken",
                "title": "sage 编排",
                "created_at": "not-a-timestamp",
                "updated_at": "not-a-timestamp",
                "summary": None,
            }
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert len(results) == 1
    assert results[0].created_at == "not-a-timestamp"


# --- real SessionRepository record shapes ---------------------------------


def test_object_style_session_record_is_supported():
    """``SessionRepository.list()`` returns dataclass rows, not dicts."""
    repo = FakeRepo(
        [
            ObjectSession(
                id="obj-1",
                title="sage 编排",
                created_at=_epoch_ms(days_ago=2),
            )
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert len(results) == 1
    assert results[0].session_id == "obj-1"
    assert results[0].title == "sage 编排"


def test_epoch_millis_created_at_is_aged():
    repo = FakeRepo(
        [
            ObjectSession(id="recent", title="sage 编排", created_at=_epoch_ms(days_ago=1), updated_at=_epoch_ms(days_ago=1)),
            ObjectSession(id="old", title="sage 编排", created_at=_epoch_ms(days_ago=60), updated_at=_epoch_ms(days_ago=60)),
        ]
    )
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排", max_age_days=30)
    assert len(results) == 1
    assert results[0].session_id == "recent"


def test_missing_title_is_skipped():
    repo = FakeRepo([{"session_id": "s1", "title": None, "created_at": "2026-12-01T00:00:00", "updated_at": "2026-12-01T00:00:00"}])
    resolver = SessionReferenceResolver(repo)
    assert resolver.resolve("sage 编排") == []
