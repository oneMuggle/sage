"""Session reference resolver.

Finds related past sessions for a user query using keyword-overlap x time-decay
scoring, so the planner can be given pointers to earlier, related work.

Design constraints:

* The repository is injected through the constructor — no global state.
* ``resolve()`` degrades to an empty list on ANY failure: a broken session
  lookup must never take down the planner call.
* Timestamps may arrive in several shapes — an ISO-8601 string with or without
  a timezone offset, epoch milliseconds (as used by
  ``backend.data.session_repo.SessionRepository``), or a ``datetime``. All of
  them are normalised to an aware UTC datetime, so a naive timestamp can never
  raise ``TypeError`` on ``aware - naive``.
"""

import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[\w一-鿿]+", re.UNICODE)
_HALF_LIFE_DAYS = 14.0
_DECAY_LAMBDA = 0.693
_CANDIDATE_LIMIT = 50
_SNIPPET_CHARS = 80
_SECONDS_PER_DAY = 86400.0


@dataclass
class SessionReference:
    """A related past session surfaced to the planner."""

    session_id: str
    title: str
    created_at: str
    score: float
    snippet: str


class SessionReferenceResolver:
    """Resolve a user query into a ranked list of related past sessions.

    The repository is only used through ``list(limit=...)``; it is expected to
    return records that are either dict-like (``{"session_id", "title",
    "created_at"}``) or attribute-like (``Session`` dataclass rows, which use
    ``id`` and an epoch-millisecond ``created_at``).
    """

    def __init__(self, repository: Any) -> None:
        self._repo = repository

    def resolve(
        self, query: str, limit: int = 3, max_age_days: int = 30
    ) -> List[SessionReference]:
        """Return up to ``limit`` related sessions, or ``[]`` on any failure."""
        try:
            return self._resolve_inner(query, limit, max_age_days)
        except Exception:
            logger.warning("SessionReferenceResolver degraded to empty", exc_info=True)
            return []

    def _resolve_inner(
        self, query: str, limit: int, max_age_days: int
    ) -> List[SessionReference]:
        if limit <= 0:
            return []

        query_tokens = set(_TOKEN_RE.findall((query or "").lower()))
        if not query_tokens:
            return []

        sessions = self._repo.list(limit=_CANDIDATE_LIMIT)
        now = datetime.now(timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+, win7 LTS 跑 3.8

        scored: List[SessionReference] = []
        for record in sessions:
            title = _read_title(record)
            title_tokens = set(_TOKEN_RE.findall(title.lower()))
            overlap = len(query_tokens & title_tokens)
            if overlap == 0:
                continue

            updated_at_raw = _read_field(record, "updated_at")
            age_days = _age_days(updated_at_raw, now)
            if age_days > max_age_days:
                continue

            decay = math.exp(-_DECAY_LAMBDA * age_days / _HALF_LIFE_DAYS)

            scored.append(
                SessionReference(
                    session_id=_read_session_id(record),
                    title=title,
                    created_at=_format_created_at(updated_at_raw),
                    score=round(overlap * decay, 3),
                    snippet=title[:_SNIPPET_CHARS],
                )
            )

        scored.sort(key=lambda r: r.score, reverse=True)
        return scored[:limit]


def _read_field(record: Any, name: str) -> Any:
    """Read ``name`` from a dict-like or attribute-like session record."""
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def _read_session_id(record: Any) -> str:
    """Read the session id — dicts use ``session_id``, dataclass rows use ``id``."""
    value = _read_field(record, "session_id")
    if value is None:
        value = _read_field(record, "id")
    if value is None:
        return ""
    return str(value)


def _read_title(record: Any) -> str:
    title = _read_field(record, "title")
    if not title:
        return ""
    if not isinstance(title, str):
        return str(title)
    return title


def _parse_datetime(raw: Any) -> Optional[datetime]:
    """Parse a session timestamp into a datetime (may still be naive).

    Returns ``None`` when the value cannot be interpreted as a timestamp; the
    caller then treats the session as "no age information".
    """
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
        return _from_epoch_millis(raw)
    if isinstance(raw, str):
        return _from_iso_text(raw)
    return None


def _from_epoch_millis(raw: float) -> Optional[datetime]:
    """Epoch milliseconds (the ``SessionRepository`` storage unit) -> UTC datetime."""
    try:
        return datetime.fromtimestamp(raw / 1000.0, tz=timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+
    except (OverflowError, OSError, ValueError):
        return None


def _from_iso_text(raw: str) -> Optional[datetime]:
    """ISO-8601 text -> datetime; a trailing ``Z`` is accepted."""
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _as_utc(moment: datetime) -> datetime:
    """Attach UTC to a naive datetime; convert an aware one to UTC."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+
    return moment.astimezone(timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+


def _age_days(raw: Any, now: datetime) -> float:
    """Age of a session in days; ``0.0`` when the timestamp is unusable."""
    moment = _parse_datetime(raw)
    if moment is None:
        return 0.0
    try:
        delta = now - _as_utc(moment)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return max(0.0, delta.total_seconds() / _SECONDS_PER_DAY)


def _format_created_at(raw: Any) -> str:
    """Render the stored timestamp as a string, echoing the source value."""
    if isinstance(raw, str):
        return raw
    moment = _parse_datetime(raw)
    if moment is None:
        return ""
    return _as_utc(moment).isoformat()
