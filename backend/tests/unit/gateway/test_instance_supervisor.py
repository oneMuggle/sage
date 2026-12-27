"""InstanceSupervisor 单元测试（fake spawn / health / clock，不启真实进程）。"""
from __future__ import annotations

import contextlib
import os
import signal
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Optional

import pytest

from backend.auth_gateway.migrate import migrate_p0_data
from backend.auth_gateway.store import GatewayStore
from backend.auth_gateway.supervisor import (
    MAX_RESTART_ATTEMPTS,
    GatewaySettings,
    InstanceHandle,
    InstanceStartError,
    InstanceSupervisor,
)


class FakeProc:
    def __init__(self, pid: int = 4000, exit_code: Optional[int] = None) -> None:
        self.pid = pid
        self.exit_code = exit_code
        self.terminated = False
        self.killed = False

    def poll(self) -> Optional[int]:
        return self.exit_code

    def terminate(self) -> None:
        self.terminated = True
        self.exit_code = -15

    def kill(self) -> None:
        self.killed = True
        self.exit_code = -9

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        return self.exit_code


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _settings(tmp_path: Path, **overrides) -> GatewaySettings:
    values: dict = {
        "data_root": tmp_path / "gw",
        "db_path": tmp_path / "gw" / "gateway.db",
        "audit_path": tmp_path / "gw" / "audit.jsonl",
        "backend_cwd": tmp_path,
        "python_executable": "python-test",
        "port_start": 18766,
        "health_timeout": 10.0,
        "monitor_interval": 0.0,
    }
    values.update(overrides)
    return GatewaySettings(**values)


def _make(
    tmp_path: Path,
    *,
    health=None,
    clock: Optional[FakeClock] = None,
    **setting_overrides,
):
    store = GatewayStore(tmp_path / "gateway.db")
    settings = _settings(tmp_path, **setting_overrides)
    clock = clock or FakeClock()
    spawned: list = []

    def fake_spawn(argv, cwd, env):
        spawned.append({"argv": argv, "cwd": cwd, "env": dict(env)})
        return FakeProc(pid=4000 + len(spawned))

    supervisor = InstanceSupervisor(
        store,
        settings,
        spawn=fake_spawn,
        health_probe=health or (lambda *_args: True),
        clock=clock,
        sleep=clock.advance,
    )
    return supervisor, store, settings, spawned, clock


def test_start_instance_injects_per_user_env(tmp_path: Path) -> None:
    supervisor, store, settings, spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    handle = supervisor.start_instance(account["id"])

    assert spawned, "spawn 必须被调用"
    entry = spawned[0]
    assert entry["argv"] == ["python-test", "-m", "backend.main"]
    assert entry["cwd"] == str(tmp_path)
    env = entry["env"]
    expected_dir = settings.data_root / "users" / account["id"]
    assert env["SAGE_USER_DATA_DIR"] == str(expected_dir)
    assert env["SAGE_DB_PATH"] == str(expected_dir / "sage.db")
    assert env["PYTHON_BACKEND_PORT"] == str(handle.port)
    assert env["SAGE_BACKEND_HOST"] == "127.0.0.1"
    assert env["SAGE_WEB_MODE"] == "1"
    assert len(env["SAGE_LOCAL_AUTH_TOKEN"]) >= 20
    assert env["SAGE_LOCAL_AUTH_TOKEN"] == handle.token

    row = store.get_instance(account["id"])
    assert row["state"] == "running"
    assert row["pid"] == handle.pid


def test_two_users_get_distinct_dirs_ports_and_tokens(tmp_path: Path) -> None:
    supervisor, store, _settings_obj, spawned, _clock = _make(tmp_path)
    alice = store.create_account("alice", "h")
    bob = store.create_account("bob", "h")
    ha = supervisor.start_instance(alice["id"])
    hb = supervisor.start_instance(bob["id"])
    assert ha.port != hb.port
    assert ha.data_dir != hb.data_dir
    assert ha.token != hb.token
    assert spawned[0]["env"]["SAGE_DB_PATH"] != spawned[1]["env"]["SAGE_DB_PATH"]


def test_ensure_running_reuses_healthy_instance(tmp_path: Path) -> None:
    supervisor, store, _s, spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    first = supervisor.ensure_running(account["id"])
    second = supervisor.ensure_running(account["id"])
    assert first is second
    assert len(spawned) == 1


def test_stop_instance_terminates_and_marks_stopped(tmp_path: Path) -> None:
    supervisor, store, _s, _spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    handle = supervisor.start_instance(account["id"])
    assert supervisor.stop_instance(account["id"]) is True
    proc = handle.process
    assert proc.terminated or proc.killed
    assert store.get_instance(account["id"])["state"] == "stopped"
    assert supervisor.handle_for(account["id"]) is None


def test_crash_triggers_backoff_then_restart(tmp_path: Path) -> None:
    clock = FakeClock()
    supervisor, store, _s, spawned, _clock = _make(tmp_path, clock=clock)
    account = store.create_account("alice", "h")
    handle = supervisor.start_instance(account["id"])
    handle.process.exit_code = 1  # 模拟进程崩溃

    with pytest.raises(InstanceStartError, match="退避"):
        supervisor.ensure_running(account["id"])
    assert len(spawned) == 1

    clock.advance(1.5)  # 越过第一次退避（1s）
    restarted = supervisor.ensure_running(account["id"])
    assert len(spawned) == 2
    assert restarted is not handle
    row = store.get_instance(account["id"])
    assert row["state"] == "running"
    assert row["pid"] == restarted.pid


def test_repeated_failures_mark_failed_until_manual_restart(tmp_path: Path) -> None:
    clock = FakeClock()
    healthy = {"value": False}
    supervisor, store, _s, _spawned, _clock = _make(
        tmp_path, health=lambda *_args: healthy["value"], clock=clock
    )
    account = store.create_account("alice", "h")

    for attempt in range(MAX_RESTART_ATTEMPTS):
        with pytest.raises(InstanceStartError):
            supervisor.start_instance(account["id"])
        row = store.get_instance(account["id"])
        expected = "failed" if attempt == MAX_RESTART_ATTEMPTS - 1 else "running"
        assert row["state"] == expected
        clock.advance(120)  # 越过任意退避

    with pytest.raises(InstanceStartError, match="failed"):
        supervisor.start_instance(account["id"])

    healthy["value"] = True
    handle = supervisor.restart_instance(account["id"])
    assert handle is not None
    assert store.get_instance(account["id"])["state"] == "running"


def test_port_allocation_skips_occupied_port(tmp_path: Path) -> None:
    occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    occupied.bind(("127.0.0.1", 0))
    occupied.listen(1)
    try:
        port = occupied.getsockname()[1]
        supervisor, store, _s, _spawned, _clock = _make(tmp_path, port_start=port)
        account = store.create_account("alice", "h")
        handle = supervisor.start_instance(account["id"])
        assert handle.port != port
    finally:
        occupied.close()


def test_monitor_restarts_running_row_without_handle(
    tmp_path: Path, monkeypatch
) -> None:
    from backend.auth_gateway import supervisor as supervisor_module

    monkeypatch.setattr(supervisor_module, "_port_free", lambda _port: True)
    supervisor, store, _s, spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    store.upsert_instance(
        account["id"],
        port=18790,
        data_dir=str(tmp_path / "d"),
        db_path=str(tmp_path / "d" / "sage.db"),
        state="running",
    )
    outcome = supervisor.monitor_once()
    assert outcome[account["id"]] == "started"
    assert store.get_instance(account["id"])["state"] == "running"
    assert len(spawned) == 1


def test_monitor_stops_disabled_account_instance(tmp_path: Path) -> None:
    supervisor, store, _s, _spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    supervisor.start_instance(account["id"])
    store.update_account(account["id"], disabled=True)
    outcome = supervisor.monitor_once()
    assert outcome[account["id"]] == "stopped_disabled"
    assert store.get_instance(account["id"])["state"] == "stopped"


def test_migrate_p0_data_copies_files_and_db(tmp_path: Path) -> None:
    source = tmp_path / "p0"
    (source / "logs").mkdir(parents=True)
    (source / "logs" / "app.log").write_text("hi", encoding="utf-8")
    (source / "note.txt").write_text("n", encoding="utf-8")
    connection = sqlite3.connect(source / "sage.db")
    connection.execute("CREATE TABLE t(x)")
    connection.execute("INSERT INTO t VALUES (1)")
    connection.commit()
    connection.close()
    (source / "sage.db-wal").write_bytes(b"wal")

    target = tmp_path / "users" / "acc"
    result = migrate_p0_data(source, target)
    assert result["db_copied"] is True
    assert result["copied_entries"] == 2
    assert (target / "logs" / "app.log").read_text(encoding="utf-8") == "hi"
    assert not (target / "sage.db-wal").exists()
    copied = sqlite3.connect(target / "sage.db")
    assert copied.execute("SELECT x FROM t").fetchone() == (1,)
    copied.close()

    # 目标非空拒绝覆盖；源不存在报错
    with pytest.raises(ValueError, match="非空"):
        migrate_p0_data(source, target)
    with pytest.raises(ValueError, match="不存在"):
        migrate_p0_data(tmp_path / "missing", tmp_path / "users" / "other")


def test_instance_env_is_whitelisted(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAGE_BACKEND_OWNERSHIP_TOKEN", "host-ownership-secret")
    monkeypatch.setenv("SAGE_GATEWAY_DB", "/host/gateway.db")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-host-secret")
    monkeypatch.setenv("SAGE_MINERU_API_KEY", "mineru-host-secret")
    monkeypatch.setenv("SAGE_MINERU_BASE_URL", "http://mineru.internal")
    monkeypatch.setenv("PATH", "/usr/bin")
    supervisor, store, _s, spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    supervisor.start_instance(account["id"])
    env = spawned[0]["env"]
    assert env["PATH"] == "/usr/bin"
    assert env["SAGE_BACKEND_OWNERSHIP_TOKEN"] != "host-ownership-secret"
    assert len(env["SAGE_BACKEND_OWNERSHIP_TOKEN"]) >= 20
    assert "SAGE_GATEWAY_DB" not in env
    assert "OPENAI_API_KEY" not in env
    assert "SAGE_MINERU_API_KEY" not in env  # 凭据类不透传
    assert env["SAGE_MINERU_BASE_URL"] == "http://mineru.internal"


def test_disabled_account_cannot_start_instance(tmp_path: Path) -> None:
    supervisor, store, _s, spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    store.update_account(account["id"], disabled=True)
    with pytest.raises(InstanceStartError, match="禁用"):
        supervisor.start_instance(account["id"])
    assert not spawned


def test_port_occupied_counts_toward_backoff(tmp_path: Path) -> None:
    clock = FakeClock()
    supervisor, store, _s, _spawned, _clock = _make(tmp_path, clock=clock)
    account = store.create_account("alice", "h")
    occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    occupied.bind(("127.0.0.1", 0))
    occupied.listen(1)
    try:
        port = occupied.getsockname()[1]
        store.upsert_instance(
            account["id"],
            port=port,
            data_dir=str(tmp_path / "d"),
            db_path=str(tmp_path / "d" / "sage.db"),
            state="running",
        )
        with pytest.raises(InstanceStartError, match="被占用"):
            supervisor.start_instance(account["id"])
        with pytest.raises(InstanceStartError, match="退避"):
            supervisor.start_instance(account["id"])
    finally:
        occupied.close()


def test_default_health_probe_verifies_ownership_and_pid(
    monkeypatch,
) -> None:
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")  # 探活必须绕开环境代理

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            return

        def do_GET(self):  # noqa: N802
            if self.headers.get("X-Sage-Backend-Ownership") != "own-secret":
                body = b"not found"
                self.send_response(404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = json.dumps({"status": "ok", "pid": 4321}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        probe = InstanceSupervisor._default_health_probe
        assert probe(base, 4321, "own-secret") is True
        assert probe(base, 9999, "own-secret") is False  # pid 不匹配
        assert probe(base, 4321, "wrong-secret") is False  # ownership 不匹配
        assert probe(base, None, "own-secret") is False
    finally:
        server.shutdown()
        server.server_close()


def test_migrate_rejects_target_inside_source_and_non_dir(tmp_path: Path) -> None:
    source = tmp_path / "p0"
    source.mkdir()
    (source / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="源目录内"):
        migrate_p0_data(source, source / "nested")
    target_file = tmp_path / "not-a-dir"
    target_file.write_text("f", encoding="utf-8")
    with pytest.raises(ValueError, match="不是目录"):
        migrate_p0_data(source, target_file)


def test_shutdown_blocks_further_starts(tmp_path: Path) -> None:
    supervisor, store, _s, spawned, _clock = _make(tmp_path)
    account = store.create_account("alice", "h")
    supervisor.start_instance(account["id"])
    supervisor.shutdown()
    assert supervisor.handle_for(account["id"]) is None
    with pytest.raises(InstanceStartError, match="正在停止"):
        supervisor.start_instance(account["id"])
    bob = store.create_account("bob", "h")
    with pytest.raises(InstanceStartError, match="正在停止"):
        supervisor.start_instance(bob["id"])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 进程组语义")
def test_terminate_kills_process_group_stragglers(monkeypatch) -> None:
    from backend.auth_gateway import supervisor as supervisor_module
    from backend.tools.subprocess_util import spawn_verified

    monkeypatch.setattr(supervisor_module, "STOP_GRACE_SECONDS", 0.2)
    spawned = spawn_verified(
        ["sh", "-c", "trap '' TERM; sleep 30 & wait"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    handle = InstanceHandle(
        account_id="a",
        port=1,
        token="t",
        pid=spawned.process.pid,
        base_url="",
        data_dir="",
        db_path="",
        process=spawned,
        process_group_id=spawned.process_group_id,
    )
    supervisor = InstanceSupervisor.__new__(InstanceSupervisor)
    try:
        supervisor._terminate(handle)
        with pytest.raises(ProcessLookupError):
            os.killpg(spawned.process_group_id, 0)
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(spawned.process_group_id, signal.SIGKILL)
