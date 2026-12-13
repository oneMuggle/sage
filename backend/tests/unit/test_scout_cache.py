"""scout_cache 单元测试 —— compute_cache_key + ScoutCacheService。"""
from __future__ import annotations

import json
import time
from unittest.mock import MagicMock, patch

from backend.orchestration.scout_cache import (
    ScoutCacheRepository,
    ScoutCacheService,
    compute_cache_key,
)


class TestComputeCacheKey:
    def test_same_input_yields_same_key(self) -> None:
        assert compute_cache_key("hello world") == compute_cache_key("hello world")

    def test_whitespace_and_case_normalized(self) -> None:
        assert compute_cache_key("  Hello   World  ") == compute_cache_key("hello world")

    def test_different_input_yields_different_key(self) -> None:
        assert compute_cache_key("goal A") != compute_cache_key("goal B")

    def test_returns_hex_sha256(self) -> None:
        key = compute_cache_key("test")
        assert len(key) == 64
        assert all(c in "0123456789abcdef" for c in key)


class TestScoutCacheRepository:
    @patch("backend.orchestration.scout_cache.get_database")
    def test_get_hit(self, mock_get_db: MagicMock) -> None:
        payload = {"facts": "fact1\nfact2"}
        row = {
            "payload_json": json.dumps(payload),
            "expires_at": int(time.time() * 1000) + 3600000,
        }
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = row
        mock_get_db.return_value.get_connection.return_value = mock_conn

        repo = ScoutCacheRepository()
        result = repo.get("key-123")

        assert result is not None
        assert result["payload"] == payload
        assert "expires_at" in result

    @patch("backend.orchestration.scout_cache.get_database")
    def test_get_miss(self, mock_get_db: MagicMock) -> None:
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        mock_get_db.return_value.get_connection.return_value = mock_conn

        repo = ScoutCacheRepository()
        result = repo.get("key-missing")

        assert result is None

    @patch("backend.orchestration.scout_cache.get_database")
    def test_put_inserts(self, mock_get_db: MagicMock) -> None:
        mock_conn = MagicMock()
        mock_get_db.return_value.get_connection.return_value = mock_conn

        repo = ScoutCacheRepository()
        repo.put(
            cache_key="k1",
            scope="sess-1",
            goal="test goal",
            payload={"facts": "f1"},
            created_at=1000,
            expires_at=2000,
        )

        mock_conn.execute.assert_called_once()
        sql = mock_conn.execute.call_args[0][0]
        assert "INSERT OR REPLACE INTO orch_scout_cache" in sql

    @patch("backend.orchestration.scout_cache.get_database")
    def test_purge_expired(self, mock_get_db: MagicMock) -> None:
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.rowcount = 3
        mock_conn.execute.return_value = mock_cursor
        mock_get_db.return_value.get_connection.return_value = mock_conn

        repo = ScoutCacheRepository()
        count = repo.purge_expired(now_ms=5000)

        assert count == 3


class TestScoutCacheService:
    @patch("backend.orchestration.scout_cache.get_database")
    def test_get_hit_unexpired(self, mock_get_db: MagicMock) -> None:
        payload = {"facts": "f1\nf2"}
        future_ms = int(time.time() * 1000) + 3600000
        row = {
            "payload_json": json.dumps(payload),
            "expires_at": future_ms,
        }
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = row
        mock_get_db.return_value.get_connection.return_value = mock_conn

        svc = ScoutCacheService(ttl_hours=1.0)
        result = svc.get("some goal")

        assert result == payload

    @patch("backend.orchestration.scout_cache.get_database")
    def test_get_expired_returns_none(self, mock_get_db: MagicMock) -> None:
        past_ms = int(time.time() * 1000) - 1000
        row = {
            "payload_json": json.dumps({"facts": "old"}),
            "expires_at": past_ms,
        }
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = row
        mock_get_db.return_value.get_connection.return_value = mock_conn

        svc = ScoutCacheService(ttl_hours=1.0)
        result = svc.get("some goal")

        assert result is None

    @patch("backend.orchestration.scout_cache.get_database")
    def test_put_writes_row(self, mock_get_db: MagicMock) -> None:
        mock_conn = MagicMock()
        mock_get_db.return_value.get_connection.return_value = mock_conn

        svc = ScoutCacheService(ttl_hours=24.0)
        svc.put(goal="test", scope="sess-1", payload={"facts": "f1"})

        mock_conn.execute.assert_called_once()
        sql = mock_conn.execute.call_args[0][0]
        assert "INSERT OR REPLACE" in sql

    def test_get_db_exception_returns_none(self) -> None:
        svc = ScoutCacheService.__new__(ScoutCacheService)
        svc._ttl_ms = 3600000
        svc._repo = MagicMock()
        svc._repo.get.side_effect = RuntimeError("db unavailable")

        result = svc.get("goal")

        assert result is None

    def test_put_db_exception_silent(self) -> None:
        svc = ScoutCacheService.__new__(ScoutCacheService)
        svc._ttl_ms = 3600000
        svc._repo = MagicMock()
        svc._repo.put.side_effect = RuntimeError("db unavailable")

        svc.put(goal="goal", scope="sess", payload={"facts": "f"})
