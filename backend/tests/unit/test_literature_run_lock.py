# backend/tests/unit/test_literature_run_lock.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献 run 咨询锁（run.lock）— 单元 + 事务集成测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.literature.pipeline.step_models import PipelineError
from backend.literature.pipeline.transactions import prepare, record
from backend.literature.run_lock import (
    DEFAULT_STALE_SECONDS,
    LOCK_FILENAME,
    STALE_ENV,
    RunLockBusy,
    acquire_run_lock,
    default_stale_seconds,
    lock_status,
)
from backend.literature.run_store import create_run, write_json


def _make_run(tmp_path: Path) -> Path:
    run = create_run(tmp_path, topic="lock topic", site_id="xueshu789")
    return run.run_dir


_STALE_PAYLOAD = {
    "pid": 111,
    "owner": "pid-111",
    "token": "old",
    "acquired_at": "2026-01-01T00:00:00+00:00",
    "heartbeat_at": "2026-01-01T00:00:00+00:00",
    "heartbeat_epoch": 1000.0,
}


def test_acquire_creates_lock_file_and_release_removes(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with acquire_run_lock(rd, pid=111, now=1000.0, token="t1"):
        data = json.loads((rd / LOCK_FILENAME).read_text(encoding="utf-8"))
        assert data["pid"] == 111
        assert data["token"] == "t1"
        assert data["heartbeat_epoch"] == 1000.0
        assert data["acquired_at"]
    assert not (rd / LOCK_FILENAME).exists()


def test_busy_raises_while_holder_alive(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    holder = acquire_run_lock(rd, pid=111, now=1000.0, token="t1")
    holder.__enter__()
    try:
        with pytest.raises(RunLockBusy) as exc_info, acquire_run_lock(
            rd, pid=222, now=1100.0, token="t2"
        ):
            pass  # pragma: no cover - 不应进入
        assert exc_info.value.holder.get("pid") == 111
    finally:
        holder.__exit__(None, None, None)


def test_stale_lock_takeover(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / LOCK_FILENAME, _STALE_PAYLOAD)
    # 心跳 1000，当前 1400 超过阈值 300 → 过期可接管。
    with acquire_run_lock(
        rd, pid=222, now=1400.0, token="new", stale_after=300
    ) as lock:
        assert lock.takeovers == 1
        data = json.loads((rd / LOCK_FILENAME).read_text(encoding="utf-8"))
        assert data["pid"] == 222
        assert data["token"] == "new"


def test_wrong_token_release_keeps_new_lock(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / LOCK_FILENAME, _STALE_PAYLOAD)
    cm = acquire_run_lock(rd, pid=222, now=1400.0, token="new", stale_after=300)
    lock = cm.__enter__()
    try:
        # 模拟另一个持有者接管锁文件（token 变了）。
        data = json.loads((rd / LOCK_FILENAME).read_text(encoding="utf-8"))
        data["token"] = "somebody-else"
        write_json(rd / LOCK_FILENAME, data)
        assert lock.release() is False
        assert (rd / LOCK_FILENAME).exists()
    finally:
        cm.__exit__(None, None, None)  # 再次 release：token 不符仍不删
    assert (rd / LOCK_FILENAME).exists()


def test_heartbeat_refreshes_epoch(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    clock = [1000.0]
    with acquire_run_lock(rd, pid=111, now=lambda: clock[0], token="t1") as lock:
        clock[0] = 1200.0
        lock.heartbeat()
        data = json.loads((rd / LOCK_FILENAME).read_text(encoding="utf-8"))
        assert data["heartbeat_epoch"] == 1200.0


def test_lock_status_reports_holder_and_staleness(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert lock_status(rd, now=1000.0) == {
        "locked": False,
        "stale": False,
        "holder": None,
    }
    write_json(rd / LOCK_FILENAME, _STALE_PAYLOAD)
    fresh = lock_status(rd, now=1100.0)
    assert fresh["locked"] is True
    assert fresh["stale"] is False
    expired = lock_status(rd, now=1400.0)
    assert expired["locked"] is True
    assert expired["stale"] is True


def test_corrupt_lock_file_is_takeoverable(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    (rd / LOCK_FILENAME).write_text("{not json", encoding="utf-8")
    status = lock_status(rd, now=1000.0)
    assert status["locked"] is True
    assert status["stale"] is True
    with acquire_run_lock(rd, pid=222, now=1000.0, token="new") as lock:
        assert lock.takeovers == 1


def test_empty_lock_file_window_is_busy_until_stale(tmp_path: Path) -> None:
    """O_EXCL 建锁后、写载荷前的空文件窗口：按真实 mtime 判忙，不立即接管。"""
    import os
    import time

    rd = _make_run(tmp_path)
    (rd / LOCK_FILENAME).write_text("", encoding="utf-8")
    status = lock_status(rd, now=1.0)
    assert status["locked"] is True
    assert status["stale"] is False
    with pytest.raises(RunLockBusy), acquire_run_lock(rd, pid=2, now=1.0, token="t"):
        pass  # pragma: no cover - 不应进入
    # 崩溃遗留的空文件（mtime 早于阈值）→ 过期可接管。
    old = time.time() - 1000
    os.utime(rd / LOCK_FILENAME, (old, old))
    assert lock_status(rd, now=1.0)["stale"] is True
    with acquire_run_lock(
        rd, pid=2, now=1.0, token="new", auto_heartbeat=False
    ) as lock:
        assert lock.takeovers == 1


def test_old_holder_release_cannot_delete_new_inode_lock(tmp_path: Path) -> None:
    """同 token 但文件被 replace 换过 inode（被接管）→ 旧句柄 release 不删锁。"""
    rd = _make_run(tmp_path)
    cm = acquire_run_lock(
        rd, pid=1, now=1000.0, token="tok", auto_heartbeat=False
    )
    old_lock = cm.__enter__()
    try:
        data = json.loads((rd / LOCK_FILENAME).read_text(encoding="utf-8"))
        tmp = rd / "new-inode.tmp"
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(rd / LOCK_FILENAME)  # 新 inode，token 不变
        assert old_lock.release() is False
        assert (rd / LOCK_FILENAME).exists()
    finally:
        cm.__exit__(None, None, None)


def test_default_stale_seconds_env_override(monkeypatch) -> None:
    assert default_stale_seconds() == DEFAULT_STALE_SECONDS
    monkeypatch.setenv(STALE_ENV, "60")
    assert default_stale_seconds() == 60.0
    monkeypatch.setenv(STALE_ENV, "not-a-number")
    assert default_stale_seconds() == DEFAULT_STALE_SECONDS


def test_prepare_and_record_busy_when_lock_held(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req = prepare(rd, "search")
    payload = {
        "request_id": req.request_id,
        "artifacts": {
            "query_log.jsonl": [{"query": "q", "site_id": "s", "result_count": 1}],
            "papers.jsonl": [
                {
                    "paper_key": "p1",
                    "title": "T",
                    "authors": ["A"],
                    "year": "2024",
                    "venue": "V",
                    "doi": "",
                    "url": "",
                }
            ],
        },
    }
    # 外部持锁（真实时钟：心跳刚刚刷新，必然未过期）。
    with acquire_run_lock(rd, pid=999999):
        with pytest.raises(PipelineError) as exc_info:
            prepare(rd, "search")
        assert exc_info.value.code == "run_locked"
        with pytest.raises(PipelineError) as exc_info:
            record(rd, "search", payload)
        assert exc_info.value.code == "run_locked"
    # 释放后 prepare（幂等）与 record 均可正常执行。
    assert prepare(rd, "search").request_id == req.request_id
    outcome = record(rd, "search", payload)
    assert outcome.code in ("ok", "idempotent")
