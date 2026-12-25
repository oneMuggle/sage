# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""P2-3 并行多账号登录窗口单测。

覆盖：
- ``_login_browser_id``：无账号回退 login-default；安全 id 直接派生；
  含特殊字符/超长 id 走 sha1 短哈希（确定性、账号间不碰撞）。
- ``_acquire_login_owner_lock``：同一对话非阻塞互斥；不同对话互不影响；
  空 owner 归入匿名键。
- ``BrowserLoginTool.execute``：不同账号并行启动独立登录浏览器、同账号跨
  对话互斥、``close_on_finish`` 结束后释放实例。
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from backend.services import browser_account_service as account_service_module
from backend.tools import browser_cdp, browser_tool
from backend.tools.browser_tool import BrowserLoginTool

<<<<<<< HEAD
pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("_online_network_settings")]
=======
pytestmark = [pytest.mark.unit]
>>>>>>> origin/main


# ── 登录浏览器 id 派生 ────────────────────────────────────────


class TestLoginBrowserId:
    def test_no_account_falls_back_to_legacy_id(self):
        assert browser_tool._login_browser_id(None) == "login-default"
        assert browser_tool._login_browser_id("") == "login-default"
        assert browser_tool._login_browser_id("   ") == "login-default"

    def test_safe_account_id_kept_verbatim(self):
        assert browser_tool._login_browser_id("acct-1_A") == "login-acct-1_A"

    def test_unsafe_account_id_hashed_deterministically(self):
        raw = "账号 id/一"
        expected = "login-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
        first = browser_tool._login_browser_id(raw)
        assert first == expected
        assert first == browser_tool._login_browser_id(raw)
        assert first != browser_tool._login_browser_id("账号 id/二")

    def test_overlong_account_id_hashed(self):
        raw = "a" * 64
        assert browser_tool._login_browser_id(raw) == (
            "login-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
        )


# ── 同对话登录互斥锁 ──────────────────────────────────────────


class TestLoginOwnerLock:
    def test_same_owner_is_mutually_exclusive(self):
        lock = browser_tool._acquire_login_owner_lock("conv-lock-a")
        assert lock is not None
        try:
            assert browser_tool._acquire_login_owner_lock("conv-lock-a") is None
        finally:
            browser_tool._release_login_owner_lock(lock)

    def test_different_owners_do_not_block_each_other(self):
        lock_a = browser_tool._acquire_login_owner_lock("conv-lock-b")
        lock_b = browser_tool._acquire_login_owner_lock("conv-lock-c")
        assert lock_a is not None
        assert lock_b is not None
        try:
            assert browser_tool._acquire_login_owner_lock("conv-lock-b") is None
        finally:
            browser_tool._release_login_owner_lock(lock_a)
            browser_tool._release_login_owner_lock(lock_b)

    def test_empty_owner_shares_anonymous_key(self):
        lock = browser_tool._acquire_login_owner_lock("")
        assert lock is not None
        try:
            assert browser_tool._acquire_login_owner_lock("") is None
        finally:
            browser_tool._release_login_owner_lock(lock)


# ── execute 级：不同账号并行 / 同账号互斥 / close_on_finish ─────


def _fake_login_session(browser_id, owner=""):
    return SimpleNamespace(
        browser_id=browser_id,
        owner=owner,
        account_id="",
        is_alive=lambda: True,
    )


def _account(account_id, domain=".example.com", label="账号"):
    return SimpleNamespace(id=account_id, label=label, domain=domain, is_default=False)


def _make_manager():
    sessions = {}
    removed = []

    def _get(browser_id=None):
        return sessions.get(browser_id)

    def _remove(browser_id):
        removed.append(browser_id)
        sessions.pop(browser_id, None)
        return True

    return SimpleNamespace(get=_get, remove=_remove, sessions=sessions, removed=removed)


def _stub_login_success(monkeypatch, tool, manager, launched):
    """复用既有成功用例的桩：导航/轮询/导出全部短路。"""

    def _fake_launch(**kwargs):
        launched.append(kwargs)
        session = _fake_login_session(kwargs["browser_id"], owner=kwargs.get("owner", ""))
        manager.sessions[kwargs["browser_id"]] = session
        return session

    monkeypatch.setattr(browser_tool, "get_browser_manager", lambda: manager)
    monkeypatch.setattr(browser_tool, "launch_browser", _fake_launch)
    monkeypatch.setattr(browser_tool, "_wait_for_page_load", lambda *a, **k: None)
    monkeypatch.setattr(browser_tool, "_check_login_status", lambda *a, **k: "logged_in")
    monkeypatch.setattr(browser_tool, "cdp_command", lambda *a, **k: {"targetId": "t-1"})
    monkeypatch.setattr(
        tool,
        "_export_cookies",
        lambda session, host, target_id="", account_id=None: (
            ["example.com"],
            {
                "total_cookies": 1,
                "domain_count": 1,
                "domains": ["example.com"],
                "auth_candidates": 1,
            },
        ),
    )


class TestParallelLoginExecute:
    def _patch_accounts(self, monkeypatch, accounts):
        monkeypatch.setattr(
            account_service_module.browser_account_service,
            "get_account",
            lambda account_id: accounts.get(account_id),
        )

    def test_two_accounts_launch_distinct_login_browsers(self, monkeypatch):
        self._patch_accounts(
            monkeypatch,
            {"acct-a": _account("acct-a"), "acct-b": _account("acct-b")},
        )
        manager = _make_manager()
        launched = []
        tool = BrowserLoginTool()
        _stub_login_success(monkeypatch, tool, manager, launched)

        result_a = tool.execute(
            url="https://example.com/login", account_id="acct-a", owner="conv-a"
        )
        result_b = tool.execute(
            url="https://example.com/login", account_id="acct-b", owner="conv-b"
        )

        assert result_a.success is True
        assert result_b.success is True
        assert [item["browser_id"] for item in launched] == [
            "login-acct-a",
            "login-acct-b",
        ]
        assert [item["profile_name"] for item in launched] == [
            "login-acct-a",
            "login-acct-b",
        ]
        # 登录成功后把账号归属写到对应实例（面板徽章/后续导出同口径）
        assert manager.sessions["login-acct-a"].account_id == "acct-a"
        assert manager.sessions["login-acct-b"].account_id == "acct-b"

    def test_same_account_owned_by_other_conversation_is_busy(self, monkeypatch):
        self._patch_accounts(monkeypatch, {"acct-a": _account("acct-a")})
        manager = _make_manager()
        manager.sessions["login-acct-a"] = _fake_login_session(
            "login-acct-a", owner="conv-x"
        )
        launched = []
        tool = BrowserLoginTool()
        _stub_login_success(monkeypatch, tool, manager, launched)

        result = tool.execute(
            url="https://example.com/login", account_id="acct-a", owner="conv-y"
        )

        assert result.success is False
        assert (result.error or "").startswith("login_busy: ")
        assert launched == []

    def test_same_owner_reuses_existing_login_browser(self, monkeypatch):
        self._patch_accounts(monkeypatch, {"acct-a": _account("acct-a")})
        manager = _make_manager()
        existing = _fake_login_session("login-acct-a", owner="conv-a")
        manager.sessions["login-acct-a"] = existing
        launched = []
        tool = BrowserLoginTool()
        _stub_login_success(monkeypatch, tool, manager, launched)

        result = tool.execute(
            url="https://example.com/login", account_id="acct-a", owner="conv-a"
        )

        assert result.success is True
        assert launched == []
        assert result.content["reused"] is True
        assert existing.account_id == "acct-a"

    def test_close_on_finish_removes_login_browser(self, monkeypatch):
        self._patch_accounts(monkeypatch, {"acct-a": _account("acct-a")})
        manager = _make_manager()
        launched = []
        tool = BrowserLoginTool()
        _stub_login_success(monkeypatch, tool, manager, launched)
        terminated = []
        monkeypatch.setattr(
            browser_cdp,
            "_terminate_session",
            lambda session: terminated.append(session.browser_id),
        )

        result = tool.execute(
            url="https://example.com/login",
            account_id="acct-a",
            owner="login-job:acct:acct-a",
            close_on_finish=True,
        )

        assert result.success is True
        assert manager.removed == ["login-acct-a"]
        assert terminated == ["login-acct-a"]
