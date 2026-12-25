"""HTTP 出网前的站点策略闸门（spec §5.5）。"""

import pytest

from backend.services import browser_safety
from backend.tools.http_site_gate import SiteGateVerdict, gate_http_url

pytestmark = pytest.mark.unit


@pytest.fixture()
def policy_store(monkeypatch):
    """用进程内 dict 替换持久仓储 —— 单测不得写真实 SettingsRepository。

    ``grant_site(..., "always"/"block")`` 会把策略写进用户设置库；这里换成
    内存 store，测试结束后不留下任何真实站点策略。
    """
    store = {}

    def _load():
        return {key: dict(value) for key, value in store.items()}

    def _save(policies):
        store.clear()
        store.update(policies)

    monkeypatch.setattr(browser_safety, "_load_policies", _load)
    monkeypatch.setattr(browser_safety, "_save_policies", _save)
    browser_safety.reset_site_policies_for_tests()
    yield store
    browser_safety.reset_site_policies_for_tests()
    browser_safety.reset_confirmations_for_tests()


def test_allow_verdict_passes(policy_store):
    browser_safety.grant_site("sess-1", "example.org", "session")
    verdict = gate_http_url("https://example.org/a", session_id="sess-1")
    assert isinstance(verdict, SiteGateVerdict)
    assert verdict.allowed is True
    assert verdict.reason == "allow"


def test_block_verdict_is_denied(policy_store):
    browser_safety.grant_site("sess-2", "blocked.example", "block")
    verdict = gate_http_url("https://blocked.example/a", session_id="sess-2")
    assert verdict.allowed is False
    assert verdict.reason == "block"


def test_confirm_verdict_registers_a_confirmation(policy_store):
    verdict = gate_http_url("https://unknown-site.example/a", session_id="sess-3")
    assert verdict.allowed is False
    assert verdict.reason == "confirm"
    assert verdict.confirmation_id
    assert verdict.domain == "unknown-site.example"

    pending = browser_safety.get_confirmation_registry().get(verdict.confirmation_id)
    assert pending is not None
    assert pending.domain == "unknown-site.example"


<<<<<<< HEAD
def test_confirm_verdict_binds_conversation_from_tool_context(policy_store):
=======
def test_confirm_verdict_binds_conversation_from_tool_context(policy_store, monkeypatch):
>>>>>>> origin/main
    from backend.tools.context import (
        ToolExecutionContext,
        reset_tool_context,
        set_tool_context,
    )

<<<<<<< HEAD
=======
    # 有对话上下文时会进入等待窗口；单测显式关闭（行为由专门用例覆盖）。
    monkeypatch.setenv("SAGE_HTTP_GATE_WAIT_SECONDS", "0")
>>>>>>> origin/main
    token = set_tool_context(
        ToolExecutionContext(
            session_id="c1",
            stream_id="test-stream",
            binding_generation=0,
            office_doc_scope=frozenset(),
        )
    )
    try:
        verdict = gate_http_url("https://unknown-site.example/a", session_id="")
    finally:
        reset_tool_context(token)

    pending = browser_safety.get_confirmation_registry().get(verdict.confirmation_id)
    assert pending is not None
    assert pending.conversation_id == "c1"
<<<<<<< HEAD
=======
    # 2026-12-25 M1: 会话归属不再硬编码空串 —— check_site/确认单都用真实会话 id。
    assert pending.session_id == "c1"
>>>>>>> origin/main


def test_confirm_verdict_without_context_has_empty_conversation(policy_store):
    verdict = gate_http_url("https://unknown-site.example/b", session_id="sess-5")

    pending = browser_safety.get_confirmation_registry().get(verdict.confirmation_id)
    assert pending is not None
    assert pending.conversation_id == ""


def test_url_without_host_is_allowed(policy_store):
    verdict = gate_http_url("about:blank", session_id="sess-4")
    assert verdict.allowed is True


# --- 接线断言：web_fetch / http_download 出口即受闸门约束 ---


def test_web_fetch_denies_blocked_site(policy_store, monkeypatch):
    import backend.tools.http_site_gate as gate_mod
    from backend.tools.web_tool import WebFetchTool

    monkeypatch.setattr(gate_mod, "gate_http_url", gate_http_url)
    browser_safety.grant_site("", "blocked.example", "block")
    result = WebFetchTool().execute(url="https://blocked.example/a")
    assert result.success is False
    assert "site_blocked" in (result.error or "")


def test_http_download_denies_blocked_site(policy_store, monkeypatch):
    import backend.tools.http_site_gate as gate_mod
    from backend.tools.download_tool import HttpDownloadTool

    monkeypatch.setattr(gate_mod, "gate_http_url", gate_http_url)
    browser_safety.grant_site("", "blocked.example", "block")
    result = HttpDownloadTool().execute(url="https://blocked.example/a.pdf")
    assert result.success is False
    assert "site_blocked" in (result.error or "")


def test_web_fetch_returns_needs_confirmation_for_unknown_site(
    policy_store, monkeypatch
):
    import backend.tools.http_site_gate as gate_mod
    from backend.tools.web_tool import WebFetchTool

    monkeypatch.setattr(gate_mod, "gate_http_url", gate_http_url)
    result = WebFetchTool().execute(url="https://unknown-site.example/a")
    assert result.success is False
    assert "needs_confirmation:" in (result.error or "")
<<<<<<< HEAD
=======


# --- 2026-12-25 M1: 等待窗口 / coalesce / 子代理无人值守 / 会话归属 ---


def _with_session_ctx(session_id):
    from backend.tools.context import ToolExecutionContext, set_tool_context

    return set_tool_context(
        ToolExecutionContext(
            session_id=session_id,
            stream_id="test-stream",
            binding_generation=0,
            office_doc_scope=frozenset(),
        )
    )


def _reset_ctx(token):
    from backend.tools.context import reset_tool_context

    reset_tool_context(token)


def _resolve_when_pending(registry, *, domain, conversation_id, decision):
    import threading
    import time

    def _worker():
        deadline = time.time() + 3
        while time.time() < deadline:
            pending = registry.find_pending(
                kind="site_access", domain=domain, conversation_id=conversation_id
            )
            if pending is not None:
                registry.resolve(pending.id, decision)
                return
            time.sleep(0.01)

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    return thread


def test_gate_waits_for_resolution_and_allows_within_window(policy_store, monkeypatch):
    monkeypatch.setenv("SAGE_HTTP_GATE_WAIT_SECONDS", "2")
    registry = browser_safety.get_confirmation_registry()
    worker = _resolve_when_pending(
        registry, domain="waited.example", conversation_id="c-wait", decision="session"
    )
    token = _with_session_ctx("c-wait")
    try:
        verdict = gate_http_url("https://waited.example/a")
    finally:
        _reset_ctx(token)
    worker.join(timeout=2)

    assert verdict.allowed is True
    assert verdict.reason == "allow"


def test_gate_wait_decision_deny_blocks(policy_store, monkeypatch):
    from backend.tools.http_site_gate import gate_error_message

    monkeypatch.setenv("SAGE_HTTP_GATE_WAIT_SECONDS", "2")
    registry = browser_safety.get_confirmation_registry()
    worker = _resolve_when_pending(
        registry, domain="denied.example", conversation_id="c-deny", decision="deny"
    )
    token = _with_session_ctx("c-deny")
    try:
        verdict = gate_http_url("https://denied.example/a")
    finally:
        _reset_ctx(token)
    worker.join(timeout=2)

    assert verdict.allowed is False
    assert verdict.reason == "denied"
    assert "site_denied" in gate_error_message(verdict)


def test_gate_coalesces_parallel_confirmations_same_domain(policy_store, monkeypatch):
    monkeypatch.setenv("SAGE_HTTP_GATE_WAIT_SECONDS", "0")
    token = _with_session_ctx("c-coalesce")
    try:
        v1 = gate_http_url("https://dup.example/a")
        v2 = gate_http_url("https://dup.example/b")
    finally:
        _reset_ctx(token)

    assert v1.confirmation_id == v2.confirmation_id
    pendings = browser_safety.get_confirmation_registry().list(
        conversation_id="c-coalesce"
    )
    assert len(pendings) == 1


def test_subagent_gets_actionable_error_without_pending(policy_store, monkeypatch):
    from backend.orchestration.depth import (
        current_subagent_depth,
        enter_subagent_depth,
        exit_subagent_depth,
    )
    from backend.tools.http_site_gate import gate_error_message

    monkeypatch.setenv("SAGE_HTTP_GATE_WAIT_SECONDS", "2")
    token_ctx = _with_session_ctx("c-subagent")
    depth_token = enter_subagent_depth(current_subagent_depth() + 1)
    try:
        verdict = gate_http_url("https://subagent-browse.example/a")
    finally:
        exit_subagent_depth(depth_token)
        _reset_ctx(token_ctx)

    assert verdict.allowed is False
    assert verdict.reason == "subagent_confirm_required"
    assert "subagent_confirm_required" in gate_error_message(verdict)
    # 子代理不建挂起确认单（没人能裁决）
    assert (
        browser_safety.get_confirmation_registry().list(conversation_id="c-subagent")
        == []
    )


def test_session_grant_is_scoped_to_effective_session(policy_store, monkeypatch):
    monkeypatch.setenv("SAGE_HTTP_GATE_WAIT_SECONDS", "0")
    browser_safety.grant_site("c-grant-a", "scoped.example", "session")
    token_a = _with_session_ctx("c-grant-a")
    try:
        va = gate_http_url("https://scoped.example/a")
    finally:
        _reset_ctx(token_a)
    token_b = _with_session_ctx("c-grant-b")
    try:
        vb = gate_http_url("https://scoped.example/a")
    finally:
        _reset_ctx(token_b)

    assert va.allowed is True
    assert vb.allowed is False
    assert vb.reason == "confirm"
>>>>>>> origin/main
