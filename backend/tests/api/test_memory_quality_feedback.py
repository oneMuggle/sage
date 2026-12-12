"""P1: 质量候选排除用户点赞（👍）记忆。"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from backend.api import legacy_memory_quality_routes as routes


@pytest.fixture(autouse=True)
def _clear_candidate_cache():
    routes._invalidate_quality_candidates_cache()
    yield
    routes._invalidate_quality_candidates_cache()


class _FakeStore:
    def __init__(self, rows: List[Dict[str, Any]], db: Any = None) -> None:
        self.rows = rows
        self.db = db

    def get_all(self, limit: int = 2000):
        return list(self.rows)


def test_upvoted_candidate_is_excluded(monkeypatch) -> None:
    row = {
        "id": "m1",
        "content": "旧的低价值记忆",
        "importance": 1,
        "created_at": 0,
        "access_count": 0,
        "user_feedback": "up",
    }

    class _MM:
        episodic = _FakeStore([row])
        semantic = _FakeStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    result = routes.get_quality_candidates(limit=10, threshold=0.55)
    assert result["total"] == 0
