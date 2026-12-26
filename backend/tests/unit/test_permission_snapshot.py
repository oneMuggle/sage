"""P2-U：权限快照（钉死/仅收紧交集/deny-by-default）+ 审批租约单测。"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from backend.core.legacy.agent_state import AgentEvent, AgentState
from backend.orchestration.chat_dispatcher import ChatDispatcher, ChatTaskState
from backend.services.permission_gate import (
    ApprovalGate,
    ApprovalNotifyLease,
    ApprovalRequest,
)
from backend.tools.permission_snapshot import (
    PermissionSnapshot,
    build_enforcer_from_snapshot,
    snapshot_from_enforcer,
    stricter_mode,
    tighten_snapshot,
    tighten_with_profile,
)
from backend.tools.permissions import (
    PermissionEnforcer,
    PermissionMode,
    PermissionRule,
)

pytestmark = pytest.mark.unit


def _rule(pattern: str, decision: str) -> PermissionRule:
    return PermissionRule(tool_pattern=pattern, decision=decision)


def _snap(
    mode: PermissionMode = PermissionMode.WORKSPACE_WRITE,
    rules=(),
    allowed=None,
    source: str = "test",
) -> PermissionSnapshot:
    return PermissionSnapshot(
        mode=mode,
        rules=tuple(rules),
        allowed_tools=allowed,
        source=source,
        captured_at=1,
    )


# ---------------------------------------------------------------------------
# PermissionSnapshot 基础
# ---------------------------------------------------------------------------


def test_snapshot_from_enforcer_captures_fields():
    enforcer = PermissionEnforcer(
        mode=PermissionMode.PROMPT,
        rules=[_rule("bash", "ask")],
        allowed_tools=frozenset({"read_file"}),
    )
    snap = snapshot_from_enforcer(enforcer, source="unit")
    assert snap.mode is PermissionMode.PROMPT
    assert snap.rules == (_rule("bash", "ask"),)
    assert snap.allowed_tools == frozenset({"read_file"})
    assert snap.source == "unit"
    assert snap.captured_at > 0


def test_snapshot_digest_stable_and_sensitive():
    a = _snap(rules=[_rule("bash", "ask")], allowed=["read_file"])
    b = _snap(rules=[_rule("bash", "ask")], allowed=["read_file"])
    assert a.digest() == b.digest()
    assert len(a.digest()) == 16
    assert _snap(rules=[_rule("bash", "deny")], allowed=["read_file"]).digest() != a.digest()
    assert (
        _snap(
            mode=PermissionMode.READ_ONLY,
            rules=[_rule("bash", "ask")],
            allowed=["read_file"],
        ).digest()
        != a.digest()
    )
    assert (
        _snap(rules=[_rule("bash", "ask")], allowed=["read_file", "write_file"]).digest()
        != a.digest()
    )


def test_snapshot_roundtrip_and_summary():
    snap = _snap(
        mode=PermissionMode.READ_ONLY,
        rules=[_rule("bash", "deny")],
        allowed=["read_file"],
    )
    restored = PermissionSnapshot.from_dict(snap.to_dict())
    assert restored.mode is PermissionMode.READ_ONLY
    assert restored.rules == snap.rules
    assert restored.allowed_tools == snap.allowed_tools
    assert restored.digest() == snap.digest()
    summary = snap.summary()
    assert summary["mode"] == "read_only"
    assert summary["rules_count"] == 1
    assert summary["allowed_tools_count"] == 1
    assert summary["digest"] == snap.digest()


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (PermissionMode.READ_ONLY, PermissionMode.FULL_ACCESS, PermissionMode.READ_ONLY),
        (PermissionMode.FULL_ACCESS, PermissionMode.READ_ONLY, PermissionMode.READ_ONLY),
        (PermissionMode.PROMPT, PermissionMode.WORKSPACE_WRITE, PermissionMode.PROMPT),
        (PermissionMode.WORKSPACE_WRITE, PermissionMode.PROMPT, PermissionMode.PROMPT),
        (PermissionMode.WORKSPACE_WRITE, PermissionMode.WORKSPACE_WRITE, PermissionMode.WORKSPACE_WRITE),
        (None, PermissionMode.PROMPT, PermissionMode.PROMPT),
        ("prompt", "read_only", PermissionMode.READ_ONLY),
    ],
)
def test_stricter_mode(a, b, expected):
    assert stricter_mode(a, b) is expected


# ---------------------------------------------------------------------------
# 仅收紧交集
# ---------------------------------------------------------------------------


def test_tighten_mode_never_widens_parent():
    parent = _snap(mode=PermissionMode.PROMPT)
    child = _snap(mode=PermissionMode.FULL_ACCESS)
    assert tighten_snapshot(parent, child).mode is PermissionMode.PROMPT
    # 子更严 → 取子（收紧方向）
    child_strict = _snap(mode=PermissionMode.READ_ONLY)
    assert tighten_snapshot(parent, child_strict).mode is PermissionMode.READ_ONLY


def test_tighten_rules_drops_parent_and_child_allow():
    """HIGH-2：父 allow 规则（如「记住允许」/allow *）不继承到子快照 —— 否则
    会绕过子 mode 收紧/子 ask 规则；仅保留父 deny/ask + 追加子 deny/ask。"""
    parent = _snap(
        rules=[_rule("write_file", "allow"), _rule("bash", "deny")]
    )
    child = _snap(
        rules=[
            _rule("bash", "allow"),  # 子 allow → 丢弃（永不放宽）
            _rule("write_file", "deny"),
            _rule("web_*", "ask"),
            _rule("write_file", "deny"),  # 重复去重
        ]
    )
    out = tighten_snapshot(parent, child)
    patterns = [(r.tool_pattern, r.decision) for r in out.rules]
    assert patterns == [
        ("bash", "deny"),
        ("write_file", "deny"),
        ("web_*", "ask"),
    ]


def test_tighten_with_profile_child_constraints_beat_parent_allow():
    """HIGH-2 集成：父 allow '*' + 子 read_only/ask —— 子约束生效不被父 allow 绕过。"""
    parent = _snap(
        mode=PermissionMode.WORKSPACE_WRITE,
        rules=[_rule("*", "allow")],
    )
    child = tighten_with_profile(
        parent,
        {
            "permission_mode": "read_only",
            "permission_rules": [
                {"tool_pattern": "bash", "decision": "ask"},
            ],
        },
    )
    enforcer = build_enforcer_from_snapshot(child)
    denied_write = enforcer.check("write_file", {"file_path": "x"})
    assert denied_write.allowed is False
    assert denied_write.needs_approval is False
    ask_bash = enforcer.check("bash", {"command": "ls"})
    assert ask_bash.allowed is False
    assert ask_bash.needs_approval is True


def test_tighten_allowed_tools_intersection_rules():
    a = _snap(allowed=["a", "b"])
    b = _snap(allowed=["b", "c"])
    assert tighten_snapshot(a, b).allowed_tools == frozenset({"b"})
    # 仅父声明 → 子继承父限制
    assert tighten_snapshot(a, _snap()).allowed_tools == frozenset({"a", "b"})
    # 仅子声明 → 子限制生效
    assert tighten_snapshot(_snap(), b).allowed_tools == frozenset({"b", "c"})
    # 都无 → 不受限
    assert tighten_snapshot(_snap(), _snap()).allowed_tools is None
    # 子空集 → 交集空（deny 全部）
    assert tighten_snapshot(a, _snap(allowed=[])).allowed_tools == frozenset()


def test_tighten_with_profile_mode_rules_tools():
    parent = _snap(
        mode=PermissionMode.WORKSPACE_WRITE,
        rules=[_rule("bash", "ask")],
    )
    profile = {
        "permission_mode": "read_only",
        "permission_rules": [
            {"tool_pattern": "web_*", "decision": "deny"},
            {"tool_pattern": "read_file", "decision": "allow"},  # 丢弃
            {"tool_pattern": "bash", "decision": "ask"},  # 重复
        ],
        "tools": ["read_file", "grep_search"],
    }
    out = tighten_with_profile(parent, profile)
    assert out.mode is PermissionMode.READ_ONLY
    assert out.allowed_tools == frozenset({"read_file", "grep_search"})
    assert [(r.tool_pattern, r.decision) for r in out.rules] == [
        ("bash", "ask"),
        ("web_*", "deny"),
    ]


def test_tighten_with_profile_ignores_loosening_and_bad_fields():
    parent = _snap(mode=PermissionMode.PROMPT)
    out = tighten_with_profile(
        parent,
        {
            "permission_mode": "full_access",  # 只降不升
            "permission_rules": [{"bad": 1}, "junk"],
            "tools": "not-a-list",
        },
    )
    assert out.mode is PermissionMode.PROMPT
    assert out.allowed_tools is None
    assert tighten_with_profile(parent, None).mode is PermissionMode.PROMPT


# ---------------------------------------------------------------------------
# deny-by-default（PermissionEnforcer.allowed_tools）
# ---------------------------------------------------------------------------


def test_enforcer_deny_by_default_blocks_unlisted_and_unknown_tools():
    snap = _snap(
        mode=PermissionMode.WORKSPACE_WRITE,
        allowed=["read_file", "write_file"],
    )
    enforcer = build_enforcer_from_snapshot(snap)
    assert enforcer.allowed_tools == frozenset({"read_file", "write_file"})
    assert enforcer.check("read_file", {"file_path": "a"}).allowed is True
    denied = enforcer.check("bash", {"command": "ls"})
    assert denied.allowed is False
    assert denied.needs_approval is False
    assert "deny-by-default" in denied.reason
    unknown = enforcer.check("mystery_tool", {})
    assert unknown.allowed is False
    assert "deny-by-default" in unknown.reason


def test_deny_by_default_takes_precedence_over_allow_rule():
    snap = PermissionSnapshot(
        mode=PermissionMode.WORKSPACE_WRITE,
        rules=(_rule("*", "allow"),),
        allowed_tools=frozenset({"read_file"}),
    )
    enforcer = build_enforcer_from_snapshot(snap)
    res = enforcer.check("write_file", {"file_path": "x"})
    assert res.allowed is False
    assert "deny-by-default" in res.reason


def test_deny_by_default_mcp_wildcard():
<<<<<<< HEAD
    enforcer = build_enforcer_from_snapshot(_snap(allowed=["mcp__srv__*"]))
=======
    # MCP 工具按 EXECUTE 门禁（docs/technical/233）：用 FULL_ACCESS 隔离
    # allowlist 语义与模式矩阵（同相邻 plugin wildcard 用例口径）。
    enforcer = build_enforcer_from_snapshot(
        _snap(mode=PermissionMode.FULL_ACCESS, allowed=["mcp__srv__*"])
    )
>>>>>>> origin/main
    assert enforcer.check("mcp__srv__search", {}).allowed is True
    denied = enforcer.check("mcp__other__search", {})
    assert denied.allowed is False
    assert "deny-by-default" in denied.reason


def test_deny_by_default_plugin_wildcard_requires_identity():
    enforcer = build_enforcer_from_snapshot(
        _snap(mode=PermissionMode.FULL_ACCESS, allowed=["plugin__demo__*"])
    )
    allowed = enforcer.check("plugin__demo__run", {}, plugin_name="demo")
    assert allowed.allowed is True
    denied = enforcer.check("plugin__other__run", {}, plugin_name="other")
    assert denied.allowed is False
    assert "deny-by-default" in denied.reason


def test_enforcer_without_allowed_tools_keeps_legacy_behavior():
    enforcer = PermissionEnforcer(mode=PermissionMode.WORKSPACE_WRITE, rules=())
    assert enforcer.allowed_tools is None
    assert enforcer.check("write_file", {"file_path": "x"}).allowed is True
    assert enforcer.check("mystery_tool", {}).allowed is True  # DEFAULT WRITE 旧行为


# ---------------------------------------------------------------------------
# ApprovalNotifyLease
# ---------------------------------------------------------------------------


def _make_req() -> ApprovalRequest:
    return ApprovalRequest.create(
        tool_name="bash",
        args={"command": "ls"},
        risk="safe",
        message="需要确认",
    )


@pytest.mark.asyncio()
async def test_gate_request_no_channel_fails_closed_immediately():
    gate = ApprovalGate()
    lease = ApprovalNotifyLease("run:t1", lambda: False)

    answer = await asyncio.wait_for(
        gate.request(_make_req(), timeout=5, lease=lease), timeout=1
    )

    assert answer.approved is False
    assert answer.remember is False
    assert answer.answered_by == "no_channel"
    assert gate.pending() == []


@pytest.mark.asyncio()
async def test_lease_release_resolves_pending_as_lease_released():
    gate = ApprovalGate()
    lease = ApprovalNotifyLease("run:t1", lambda: True)
    req = _make_req()
    task = asyncio.create_task(gate.request(req, timeout=5, lease=lease))
    await asyncio.sleep(0.02)
    assert lease.pending_count() == 1

    released = lease.release()
    answer = await asyncio.wait_for(task, timeout=1)

    assert released == 1
    assert answer.approved is False
    assert answer.answered_by == "lease_released"
    assert lease.pending_count() == 0
    assert lease.active is False
    assert lease.release() == 0  # 幂等
    assert gate.pending() == []


@pytest.mark.asyncio()
async def test_lease_deliverable_normal_gui_answer_unbinds():
    gate = ApprovalGate()
    lease = ApprovalNotifyLease("run:t1", lambda: True)
    req = _make_req()
    task = asyncio.create_task(gate.request(req, timeout=5, lease=lease))
    await asyncio.sleep(0.02)
    assert gate.answer(req.request_id, approved=True, remember=False) is True

    answer = await asyncio.wait_for(task, timeout=1)
    assert answer.approved is True
    assert answer.answered_by == "gui"
    assert lease.pending_count() == 0


def test_lease_deliverable_callback_error_is_not_deliverable():
    def _boom() -> bool:
        raise RuntimeError("channel probe failed")

    lease = ApprovalNotifyLease("k", _boom)
    assert lease.deliverable() is False


@pytest.mark.asyncio()
async def test_gate_request_lease_becomes_undeliverable_mid_wait(monkeypatch):
    """HIGH-1：等待中通道不可投递（流结束/取消）→ 轮询 ≤ 间隔以 no_channel 收口。"""
    import backend.services.permission_gate as pg

    monkeypatch.setattr(pg, "LEASE_WATCH_INTERVAL_S", 0.02)
    gate = pg.ApprovalGate()
    state = {"ok": True}
    lease = pg.ApprovalNotifyLease("run:t4", lambda: state["ok"])
    task = asyncio.create_task(gate.request(_make_req(), timeout=5, lease=lease))
    await asyncio.sleep(0.02)

    state["ok"] = False
    answer = await asyncio.wait_for(task, timeout=1)

    assert answer.approved is False
    assert answer.answered_by == "no_channel"


@pytest.mark.asyncio()
async def test_lease_release_from_other_thread_resolves_pending():
    """HIGH-1/LOW-8：跨线程 release（取消路由线程池）安全收口挂起 future。"""
    import threading

    gate = ApprovalGate()
    lease = ApprovalNotifyLease("run:t5", lambda: True)
    task = asyncio.create_task(gate.request(_make_req(), timeout=5, lease=lease))
    await asyncio.sleep(0.02)

    worker = threading.Thread(target=lease.release)
    worker.start()
    worker.join()
    answer = await asyncio.wait_for(task, timeout=1)

    assert answer.approved is False
    assert answer.answered_by == "lease_released"
    assert lease.pending_count() == 0


def test_lease_bind_after_release_is_immediately_rejected():
    gate = ApprovalGate()
    lease = ApprovalNotifyLease("run:t6", lambda: True)
    lease.release()
    # 已撤销租约：gate.request 立即 fail-closed（deliverable False）
    answer = asyncio.run(
        gate.request(_make_req(), timeout=5, lease=lease)
    )
    assert answer.approved is False
    assert answer.answered_by == "no_channel"


# ---------------------------------------------------------------------------
# SubagentRunner 快照交集 + auto 包装 + 租约注入
# ---------------------------------------------------------------------------


def _make_task(goal: str = "调研 X"):
    from backend.orchestration.models import Task

    return Task(
        task_id="task-t1",
        name="T1",
        description=goal,
        parameters={"goal": goal},
    )


class _SnapshotChild:
    """带 build_permission_enforcer_from_snapshot 的真实形态子代理替身。"""

    def __init__(self, agent_id=None, policy=None, bare=False, pause_state=None):
        self.profile = {
            "system_prompt": "p",
            "role": "specialist",
            "permission_mode": "read_only",
            "tools": ["read_file", "web_search"],
        }
        self.tool_registry = None
        self.permission_enforcer = None
        self.approval_lease = None
        self.received_snapshots = []

    def build_permission_enforcer_from_snapshot(self, snapshot):
        self.received_snapshots.append(snapshot)
        return PermissionEnforcer(
            mode=snapshot.mode,
            rules=snapshot.rules,
            allowed_tools=snapshot.allowed_tools,
        )

    async def run_loop(self, messages, max_iterations=None, llm_config=None):
        self.last_messages = messages
        yield AgentEvent(state=AgentState.DONE, content="done")


@pytest.mark.asyncio()
async def test_subagent_runner_builds_tightened_snapshot_and_injects_lease():
    from backend.orchestration.subagent_runner import SubagentRunner

    created = []

    class _Child(_SnapshotChild):
        def __init__(self, **kw):
            super().__init__(**kw)
            created.append(self)

    parent = _snap(
        mode=PermissionMode.WORKSPACE_WRITE,
        rules=[_rule("bash", "ask")],
    )
    lease = ApprovalNotifyLease("run:t1", lambda: True)
    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": ["read_file", "web_search"]},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Child):
        runner = SubagentRunner(permission_snapshot=parent, approval_lease=lease)
        result = await runner(_make_task(), "researcher")

    assert result["status"] == "succeeded"
    child = created[0]
    effective = child.received_snapshots[0]
    # profile read_only 只降不升；父规则继承；允许集 = 子 profile 白名单
    assert effective.mode is PermissionMode.READ_ONLY
    assert effective.rules == (_rule("bash", "ask"),)
    assert effective.allowed_tools == frozenset({"read_file", "web_search"})
    assert child.permission_enforcer.mode is PermissionMode.READ_ONLY
    assert child.permission_enforcer.allowed_tools == frozenset(
        {"read_file", "web_search"}
    )
    assert child.approval_lease is lease


@pytest.mark.asyncio()
async def test_subagent_runner_auto_mode_wraps_snapshot_enforcer():
    from backend.orchestration.subagent_approval import AutoApproveEnforcer
    from backend.orchestration.subagent_runner import SubagentRunner

    created = []

    class _Child(_SnapshotChild):
        def __init__(self, **kw):
            super().__init__(**kw)
            created.append(self)

    parent = _snap(mode=PermissionMode.WORKSPACE_WRITE)
    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": ["read_file", "web_search"]},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Child):
        runner = SubagentRunner(approval_mode="auto", permission_snapshot=parent)
        result = await runner(_make_task(), "researcher")

    assert result["status"] == "succeeded"
    enforcer = created[0].permission_enforcer
    assert isinstance(enforcer, AutoApproveEnforcer)
    # 包装器透传 allowed_tools（快照允许集）+ base 为快照构造（read_only 收紧）
    assert enforcer.allowed_tools == frozenset({"read_file", "web_search"})
    assert enforcer.mode is PermissionMode.READ_ONLY
    denied = enforcer.check("bash", {"command": "ls"})
    assert denied.allowed is False
    assert "deny-by-default" in denied.reason


@pytest.mark.asyncio()
async def test_subagent_runner_falls_back_to_settings_snapshot_when_parent_missing():
    from backend.orchestration.subagent_runner import SubagentRunner

    created = []

    class _Child(_SnapshotChild):
        def __init__(self, **kw):
            super().__init__(**kw)
            created.append(self)

    settings_snap = _snap(mode=PermissionMode.PROMPT, source="settings")
    with patch(
        "backend.tools.permission_snapshot.snapshot_from_settings",
        return_value=settings_snap,
    ), patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": ["read_file", "web_search"]},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Child):
        runner = SubagentRunner()  # 无父快照
        result = await runner(_make_task(), "researcher")

    assert result["status"] == "succeeded"
    effective = created[0].received_snapshots[0]
    # settings prompt 比 profile read_only 宽 → 取更严 read_only
    assert effective.mode is PermissionMode.READ_ONLY
    assert effective.allowed_tools == frozenset({"read_file", "web_search"})


@pytest.mark.asyncio()
async def test_subagent_runner_stub_without_snapshot_method_keeps_old_path():
    from backend.orchestration.subagent_runner import SubagentRunner

    class _Stub:
        def __init__(self, agent_id=None, policy=None):
            pass

        async def run_loop(self, messages, max_iterations=None, llm_config=None):
            yield AgentEvent(state=AgentState.DONE, content="done")

    parent = _snap(mode=PermissionMode.READ_ONLY)
    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": []},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Stub):
        runner = SubagentRunner(permission_snapshot=parent)
        result = await runner(_make_task(), "researcher")

    assert result["status"] == "succeeded"


# ---------------------------------------------------------------------------
# SageAgent：快照注入 / permission_snapshot 钉死 / 审批租约透传
# ---------------------------------------------------------------------------


def test_agent_injected_snapshot_builds_enforcer():
    from backend.core.legacy.agent import SageAgent

    agent = SageAgent()
    snap = _snap(mode=PermissionMode.READ_ONLY, allowed=["read_file"])
    agent.injected_permission_snapshot = snap

    enforcer = agent._build_permission_enforcer()  # noqa: SLF001

    assert enforcer.mode is PermissionMode.READ_ONLY
    assert enforcer.allowed_tools == frozenset({"read_file"})
    assert agent._permission_snapshot is snap  # noqa: SLF001
    assert enforcer.check("write_file", {"file_path": "x"}).allowed is False


def test_agent_permission_snapshot_pins_from_injected_enforcer():
    from backend.core.legacy.agent import SageAgent

    agent = SageAgent()
    agent.permission_enforcer = PermissionEnforcer(
        mode=PermissionMode.PROMPT,
        rules=[_rule("bash", "ask")],
    )

    snap = agent.permission_snapshot()

    assert snap is not None
    assert snap.mode is PermissionMode.PROMPT
    assert snap.rules == (_rule("bash", "ask"),)
    assert agent.permission_snapshot() is snap  # 钉死：二次调用同一实例


def test_agent_build_permission_enforcer_from_snapshot_pins():
    from backend.core.legacy.agent import SageAgent

    agent = SageAgent()
    snap = _snap(mode=PermissionMode.READ_ONLY, allowed=["read_file"])
    enforcer = agent.build_permission_enforcer_from_snapshot(snap)
    assert enforcer.mode is PermissionMode.READ_ONLY
    assert enforcer.allowed_tools == frozenset({"read_file"})
    assert agent.permission_snapshot() is snap


@pytest.mark.asyncio()
async def test_agent_await_approval_answer_passes_lease(monkeypatch):
    from backend.core.legacy import agent as agent_mod
    from backend.core.legacy.agent import SageAgent

    gate = ApprovalGate()
    monkeypatch.setattr(agent_mod, "get_permission_gate", lambda: gate)
    agent = SageAgent()
    # 不可投递 → 立即 no_channel（不空等）
    agent.approval_lease = ApprovalNotifyLease("run:t1", lambda: False)
    answer = await asyncio.wait_for(
        agent._await_approval_answer(_make_req()), timeout=1
    )  # noqa: SLF001
    assert answer.approved is False
    assert answer.answered_by == "no_channel"

    # 可投递，等待中租约释放 → lease_released
    lease = ApprovalNotifyLease("run:t2", lambda: True)
    agent.approval_lease = lease
    task = asyncio.create_task(
        agent._await_approval_answer(_make_req())  # noqa: SLF001
    )
    await asyncio.sleep(0.02)
    lease.release()
    answer2 = await asyncio.wait_for(task, timeout=1)
    assert answer2.approved is False
    assert answer2.answered_by == "lease_released"


# ---------------------------------------------------------------------------
# ChatDispatcher：快照钉死 / 可投递性 / 租约 / 生命周期 payload 摘要
# ---------------------------------------------------------------------------


class _Queue:
    def __init__(self) -> None:
        self.items = []

    def put_nowait(self, item) -> None:
        self.items.append(item)


def _make_dispatcher(stream_id: str = "s-perm", **kwargs) -> ChatDispatcher:
    return ChatDispatcher(
        stream_id=stream_id,
        entry_queue=_Queue(),
        run_id="orch-p2u-1",
        **kwargs,
    )


def test_dispatcher_captures_permission_snapshot_once():
    calls = []
    snap = _snap(mode=PermissionMode.PROMPT)

    def _getter():
        calls.append(1)
        return snap

    d = _make_dispatcher(permission_snapshot_getter=_getter)
    d._capture_permission_snapshot()  # noqa: SLF001
    d._capture_permission_snapshot()  # noqa: SLF001

    assert calls == [1]
    assert d._permission_snapshot is snap  # noqa: SLF001


def test_dispatcher_snapshot_getter_error_ignored():
    def _boom():
        raise RuntimeError("getter failed")

    d = _make_dispatcher(permission_snapshot_getter=_boom)
    d._capture_permission_snapshot()  # noqa: SLF001
    assert d._permission_snapshot is None  # noqa: SLF001


def test_approval_channel_deliverable_checks_active_streams():
    import backend.api.chat_stream_state as css

    d = _make_dispatcher("stream-p2u")
    assert d._approval_channel_deliverable() is False  # noqa: SLF001
    css._ACTIVE_STREAMS["stream-p2u"] = {"agent": object(), "cancelled": False}
    try:
        assert d._approval_channel_deliverable() is True  # noqa: SLF001
        css._ACTIVE_STREAMS["stream-p2u"]["cancelled"] = True
        assert d._approval_channel_deliverable() is False  # noqa: SLF001
    finally:
        css._ACTIVE_STREAMS.pop("stream-p2u", None)
    # stream_id 为空（测试/纯 API run）→ 不启用检查
    assert _make_dispatcher("")._approval_channel_deliverable() is True  # noqa: SLF001


def test_make_approval_lease_key_and_release():
    d = _make_dispatcher("stream-p2u")
    lease = d._make_approval_lease("t1")  # noqa: SLF001
    assert lease.key == "orch-p2u-1:t1"
    assert lease.active is True
    lease.release()
    assert lease.deliverable() is False


@pytest.mark.asyncio()
async def test_task_lifecycle_payload_carries_permission_summary():
    d = _make_dispatcher()
    d._permission_snapshot = _snap(mode=PermissionMode.PROMPT)  # noqa: SLF001
    events = []

    async def _publish(ev) -> None:
        events.append(ev)

    d._make_publisher = lambda: _publish  # type: ignore[method-assign]  # noqa: SLF001
    state = ChatTaskState(
        task_id="t1", agent_id="researcher", goal="g", status="queued"
    )
    d._publish_task_lifecycle(state, event_type="task.queued")  # noqa: SLF001
    await asyncio.sleep(0)

    payloads = [
        e.payload
        for e in events
        if e.event_type == "task.queued"
    ]
    assert payloads
    assert payloads[0]["permission_mode"] == "prompt"
    assert payloads[0]["permission_digest"] == d._permission_snapshot.digest()  # noqa: SLF001
