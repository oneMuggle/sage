"""Task 4: quality-candidates 返回截断前的候选总数。"""
from __future__ import annotations

import pytest

from backend.api import legacy_memory_quality_routes as routes


def test_response_includes_total(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Store:
        def __init__(self) -> None:
            self.db = None

        def get_all(self, limit: int = 2000):
            return []

    class _MM:
        episodic = _Store()
        semantic = _Store()

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    result = routes.get_quality_candidates(limit=50, threshold=0.55)
    assert result == {"items": [], "total": 0}
