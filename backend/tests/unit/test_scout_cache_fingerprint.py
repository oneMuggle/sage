"""C7（2026-12-05）：侦察缓存工作区指纹 + 过期清理。

覆盖：
- ``workspace_fingerprint`` 随 git HEAD/关键文件 mtime 变化，无工作区退化为空串；
- ``compute_cache_key`` 纳入指纹（默认空指纹与旧行为一致）；
- ``ScoutCacheService`` get/put 按指纹隔离；
- ``purge_expired`` 清理过期行。
"""

from __future__ import annotations

import os
from pathlib import Path

from backend.data import database as db_mod
from backend.orchestration.scout_cache import (
    ScoutCacheRepository,
    ScoutCacheService,
    compute_cache_key,
    workspace_fingerprint,
)


def _init_db(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


def _workspace(tmp_path) -> Path:
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (ws / "package.json").write_text("{}\n", encoding="utf-8")
    return ws


def test_fingerprint_changes_with_workspace_state(tmp_path):
    ws = _workspace(tmp_path)
    pkg = ws / "package.json"
    os.utime(pkg, (1000, 1000))
    first = workspace_fingerprint(ws)

    os.utime(pkg, (2000, 2000))
    second = workspace_fingerprint(ws)

    assert first
    assert first != second


def test_fingerprint_empty_without_workspace(tmp_path):
    assert workspace_fingerprint(None) == ""
    assert workspace_fingerprint(tmp_path / "missing") == ""


def test_cache_key_includes_fingerprint():
    assert compute_cache_key("Goal", "a") != compute_cache_key("Goal", "b")
    # 默认空指纹与旧行为（仅 goal）一致
    assert compute_cache_key("Goal") == compute_cache_key("Goal", "")


def test_service_isolates_fingerprint(tmp_path, monkeypatch):
    _init_db(tmp_path, monkeypatch)
    service = ScoutCacheService(ttl_hours=1.0)

    service.put("goal-x", "s-1", {"facts": "A"}, fingerprint="fp-1")

    assert service.get("goal-x", fingerprint="fp-1", scope="s-1") == {"facts": "A"}
    assert service.get("goal-x", fingerprint="fp-2", scope="s-1") is None


def test_purge_expired_removes_old_rows(tmp_path, monkeypatch):
    _init_db(tmp_path, monkeypatch)
    repo = ScoutCacheRepository()
    repo.put(
        cache_key="old-key",
        scope="s-1",
        goal="g",
        payload={"facts": "old"},
        created_at=1,
        expires_at=1,
    )
    service = ScoutCacheService(ttl_hours=1.0)

    assert service.purge_expired(now_ms=2) == 1
