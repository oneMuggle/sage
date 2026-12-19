"""Console 后端生命周期测试（fake spawn / health，不启动真实服务）。"""
from __future__ import annotations

import json

import pytest

from backend.cli import console_server


class FakeProc:
    def __init__(self, code=None, pid=4321):
        self.returncode = code
        self.pid = pid
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def _manager(tmp_path, **kwargs):
    environ = {"SAGE_USER_DATA_DIR": str(tmp_path)}
    environ.update(kwargs.pop("environ", {}))
    return console_server.ServerManager(environ=environ, **kwargs)


def test_attach_from_backend_url(tmp_path):
    manager = _manager(
        tmp_path,
        environ={
            "SAGE_LOCAL_AUTH_TOKEN": "tok",
            "BACKEND_URL": "http://127.0.0.1:8765",
        },
    )
    handle = manager.attach()
    assert handle is not None
    assert handle.attached is True
    assert handle.port == 8765
    assert handle.token == "tok"
    assert handle.base_url == "http://127.0.0.1:8765"


def test_attach_from_python_backend_port(tmp_path):
    manager = _manager(
        tmp_path,
        environ={"SAGE_LOCAL_AUTH_TOKEN": "tok", "PYTHON_BACKEND_PORT": "9123"},
    )
    handle = manager.attach()
    assert handle is not None
    assert handle.port == 9123
    assert handle.base_url == "http://127.0.0.1:9123"


def test_attach_without_token_returns_none(tmp_path):
    manager = _manager(tmp_path, environ={"BACKEND_URL": "http://127.0.0.1:8765"})
    assert manager.attach() is None


def test_start_spawns_with_token_port_and_writes_state(tmp_path, monkeypatch):
    monkeypatch.setattr(console_server, "pick_port", lambda preferred, attempts=10: 9100)
    spawned = {}

    def fake_spawn(args, **kwargs):
        spawned["args"] = args
        spawned["kwargs"] = kwargs
        return FakeProc()

    manager = _manager(
        tmp_path,
        spawn=fake_spawn,
        health_probe=lambda url: True,
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    handle = manager.start()

    assert handle.attached is False
    assert handle.port == 9100
    assert handle.base_url == "http://127.0.0.1:9100"
    assert spawned["args"][1:] == ["-m", "backend.main"]
    env = spawned["kwargs"]["env"]
    assert env["PYTHON_BACKEND_PORT"] == "9100"
    assert env["BACKEND_URL"] == "http://127.0.0.1:9100"
    assert env["SAGE_LOCAL_AUTH_TOKEN"]

    state = json.loads((tmp_path / "console-server.json").read_text(encoding="utf-8"))
    assert state["schema"] == 1
    assert state["port"] == 9100
    assert state["pid"] == 4321
    assert "token" not in state

    manager.stop()
    assert not (tmp_path / "console-server.json").exists()


<<<<<<< HEAD
=======
def test_start_uses_configured_backend_host(tmp_path, monkeypatch):
    seen = {}

    def fake_pick(preferred, *, is_free=None, attempts=10):
        seen["is_free"] = is_free
        return 9150

    monkeypatch.setattr(console_server, "pick_port", fake_pick)
    spawned = {}

    def fake_spawn(args, **kwargs):
        spawned["kwargs"] = kwargs
        return FakeProc()

    manager = _manager(
        tmp_path,
        spawn=fake_spawn,
        health_probe=lambda url: True,
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    manager.environ["SAGE_BACKEND_HOST"] = "192.168.1.10"
    handle = manager.start()

    assert handle.base_url == "http://192.168.1.10:9150"
    assert spawned["kwargs"]["env"]["BACKEND_URL"] == "http://192.168.1.10:9150"
    assert callable(seen["is_free"])


>>>>>>> origin/main
def test_start_attaches_without_spawning(tmp_path):
    manager = _manager(
        tmp_path,
        environ={
            "SAGE_LOCAL_AUTH_TOKEN": "tok",
            "BACKEND_URL": "http://127.0.0.1:8765",
        },
        spawn=lambda *args, **kwargs: pytest.fail("should not spawn"),
    )
    handle = manager.start()
    assert handle.attached is True
    manager.stop()
    # attach 模式下 stop 不应影响外部进程；这里只验证不抛异常。


def test_start_reports_early_exit_with_log_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(console_server, "pick_port", lambda preferred, attempts=10: 9101)
    log_path = tmp_path / "logs" / "console-backend.log"
    log_path.parent.mkdir(parents=True)
    log_path.write_text("ModuleNotFoundError: fastapi\n", encoding="utf-8")

    manager = _manager(
        tmp_path,
        spawn=lambda *args, **kwargs: FakeProc(code=2),
        health_probe=lambda url: False,
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    with pytest.raises(console_server.ServerStartError) as excinfo:
        manager.start()
    assert "exit=2" in str(excinfo.value)
    assert "ModuleNotFoundError" in excinfo.value.log_tail


def test_start_timeout_terminates_process(tmp_path, monkeypatch):
    monkeypatch.setattr(console_server, "pick_port", lambda preferred, attempts=10: 9102)
    proc = FakeProc()
    ticks = iter([0.0, 0.0, 0.1])

    manager = _manager(
        tmp_path,
        spawn=lambda *args, **kwargs: proc,
        health_probe=lambda url: False,
        sleep=lambda _: None,
        clock=lambda: next(ticks, 1.0),
    )
    with pytest.raises(console_server.ServerStartError) as excinfo:
        manager.start(timeout=0.05)
    assert "未在" in str(excinfo.value)
    assert proc.terminated is True


def test_stop_terminates_owned_process(tmp_path, monkeypatch):
    monkeypatch.setattr(console_server, "pick_port", lambda preferred, attempts=10: 9103)
    proc = FakeProc()
    manager = _manager(
        tmp_path,
        spawn=lambda *args, **kwargs: proc,
        health_probe=lambda url: True,
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    manager.start()
    manager.stop()
    assert proc.terminated is True


def test_client_uses_handle_credentials(tmp_path):
    manager = _manager(
        tmp_path,
        environ={
            "SAGE_LOCAL_AUTH_TOKEN": "tok",
            "BACKEND_URL": "http://127.0.0.1:8765",
        },
    )
    manager.attach()
    client = manager.client()
    assert client.base_url == "http://127.0.0.1:8765"
    assert client.token == "tok"


def test_client_without_backend_raises(tmp_path):
    manager = _manager(tmp_path)
    with pytest.raises(console_server.ServerStartError):
        manager.client()


def test_probe_health_handles_connection_error():
    assert console_server.probe_health("http://127.0.0.1:1", timeout=0.05) is False
