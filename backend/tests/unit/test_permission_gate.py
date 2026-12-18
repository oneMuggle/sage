"""M1 工具安全加固 — ApprovalGate 单测。

覆盖: 应答解析 Future、未知 id、超时 default-deny、pending 快照、
单例访问器、参数摘要脱敏。
"""

from __future__ import annotations

import asyncio

import pytest

from backend.services.permission_gate import (
    ARG_VALUE_MAX_CHARS,
    ApprovalAnswer,
    ApprovalGate,
    ApprovalRequest,
    get_permission_gate,
    init_permission_gate,
    redact_sensitive_args,
    reset_permission_gate,
    summarize_tool_args,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_global_gate():
    """每个测试前后重置全局 gate, 避免跨测试泄漏。"""
    reset_permission_gate()
    yield
    reset_permission_gate()


def _make_request(tool_name="terminal"):
    return ApprovalRequest.create(
        tool_name=tool_name,
        args={"command": "ls"},
        risk="safe",
        message="需要确认",
    )


# ---------------------------------------------------------------------------
# Future 解析
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_gate_answer_resolves_pending_request_future():
    """并发任务调用 answer() → request() 的 await 被解析为 gui 应答。"""
    # Arrange
    gate = ApprovalGate()
    req = _make_request()

    async def answer_later():
        await asyncio.sleep(0.01)
        assert gate.answer(req.request_id, approved=True, remember=True) is True

    # Act
    answer_task = asyncio.create_task(answer_later())
    answer = await gate.request(req, timeout=5.0)
    await answer_task

    # Assert
    assert answer.approved is True
    assert answer.remember is True
    assert answer.answered_by == "gui"


@pytest.mark.asyncio()
async def test_gate_answer_false_propagates_denial():
    """answer(approved=False) → request() 收到拒绝应答。"""
    # Arrange
    gate = ApprovalGate()
    req = _make_request()

    async def deny_later():
        await asyncio.sleep(0.01)
        gate.answer(req.request_id, approved=False)

    # Act
    task = asyncio.create_task(deny_later())
    answer = await gate.request(req, timeout=5.0)
    await task

    # Assert
    assert answer.approved is False
    assert answer.answered_by == "gui"


@pytest.mark.asyncio()
async def test_gate_answer_propagates_deny_reason():
    """对标 ZCode freeText：answer 携带的拒绝反馈透传到 ApprovalAnswer.reason。

    批准路径 reason 恒为空串（timeout/default-deny 构造点依赖默认值，
    无需显式传参——由 ApprovalAnswer.reason: str = "" 保证）。
    """
    gate = ApprovalGate()
    req = _make_request()
    feedback = "路径不对，应该写到 docs/ 目录"

    async def deny_with_reason():
        await asyncio.sleep(0.01)
        assert (
            gate.answer(req.request_id, approved=False, reason=feedback) is True
        )

    task = asyncio.create_task(deny_with_reason())
    answer = await gate.request(req, timeout=5.0)
    await task

    assert answer.approved is False
    assert answer.reason == feedback

    # 批准路径 reason 默认为空
    gate2 = ApprovalGate()
    req2 = _make_request()

    async def approve_later():
        await asyncio.sleep(0.01)
        gate2.answer(req2.request_id, approved=True)

    task2 = asyncio.create_task(approve_later())
    answer2 = await gate2.request(req2, timeout=5.0)
    await task2
    assert answer2.reason == ""
    await task

    # Assert
    assert answer.approved is False
    assert answer.answered_by == "gui"


def test_gate_answer_unknown_id_returns_false():
    """未知 request_id → False (路由层转成 unknown_or_expired)。"""
    # Arrange
    gate = ApprovalGate()

    # Act / Assert
    assert gate.answer("no-such-id", approved=True) is False


@pytest.mark.asyncio()
async def test_gate_answer_after_expiry_returns_false():
    """超时清理后, 迟到的 answer() → False。"""
    # Arrange
    gate = ApprovalGate()
    req = _make_request()

    # Act —— 用极短超时让请求过期
    answer = await gate.request(req, timeout=0.05)
    late = gate.answer(req.request_id, approved=True)

    # Assert
    assert answer.approved is False
    assert answer.answered_by == "timeout"
    assert late is False


@pytest.mark.asyncio()
async def test_gate_timeout_returns_default_deny_without_answer():
    """无应答超时 → ApprovalAnswer(False, False, "timeout")（fail-closed）。"""
    # Arrange
    gate = ApprovalGate()
    req = _make_request()

    # Act
    answer = await gate.request(req, timeout=0.05)

    # Assert
    assert isinstance(answer, ApprovalAnswer)
    assert answer.approved is False
    assert answer.remember is False
    assert answer.answered_by == "timeout"


@pytest.mark.asyncio()
async def test_gate_double_answer_second_call_returns_false():
    """同一请求被应答两次 → 第二次 False。"""
    # Arrange
    gate = ApprovalGate()
    req = _make_request()

    async def answer_twice():
        await asyncio.sleep(0.01)
        assert gate.answer(req.request_id, approved=True) is True
        # Future 已解析但 request() 的 finally 可能尚未清理;
        # done 的 Future 不允许再次 set_result → 返回 False
        assert gate.answer(req.request_id, approved=False) is False

    # Act
    task = asyncio.create_task(answer_twice())
    await gate.request(req, timeout=5.0)
    await task


# ---------------------------------------------------------------------------
# pending / get_request
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_gate_pending_lists_only_unanswered_requests():
    """pending() 只返回未应答请求; 应答后即消失。"""
    # Arrange
    gate = ApprovalGate()
    r1 = _make_request("write_file")
    r2 = _make_request("terminal")

    async def answer_one():
        # 等 r1 挂起后应答它
        for _ in range(200):
            if gate.get_request(r1.request_id) is not None:
                break
            await asyncio.sleep(0.005)
        gate.answer(r1.request_id, approved=True)

    task = asyncio.create_task(answer_one())

    # Act: r1 在 await, 同时检查 r2 的 pending 视图
    r2_holder = asyncio.create_task(gate.request(r2, timeout=0.05))
    await gate.request(r1, timeout=5.0)

    # Assert: r1 已应答, pending 只剩 r2 (直到它自己超时)
    pending_ids = [r.request_id for r in gate.pending()]
    assert r1.request_id not in pending_ids
    assert r2.request_id in pending_ids
    await r2_holder
    await task
    assert gate.pending() == []


def test_gate_get_request_returns_none_for_unknown():
    """get_request 未知 id → None。"""
    # Arrange
    gate = ApprovalGate()

    # Act / Assert
    assert gate.get_request("nope") is None


# ---------------------------------------------------------------------------
# 单例访问器
# ---------------------------------------------------------------------------


def test_global_gate_none_until_initialized():
    """未 init 时 get_permission_gate() → None (调用方 default-deny)。"""
    # Arrange / Act / Assert
    assert get_permission_gate() is None


def test_init_permission_gate_returns_singleton():
    """init 后 get 返回同一实例。"""
    # Arrange / Act
    gate = init_permission_gate()

    # Assert
    assert get_permission_gate() is gate
    assert init_permission_gate() is not gate  # 再次 init 会替换实例


# ---------------------------------------------------------------------------
# 参数摘要脱敏
# ---------------------------------------------------------------------------


def test_summarize_tool_args_redacts_secret_keys():
    """键名含 key/token/password/secret/credential/auth 的值 → ***。"""
    # Arrange
    args = {
        "api_key": "sk-super-secret",
        "auth_token": "ghp_xxx",
        "db_password": "hunter2",
        "command": "ls",
    }

    # Act
    summary = summarize_tool_args(args)

    # Assert
    assert "sk-super-secret" not in summary
    assert "ghp_xxx" not in summary
    assert "hunter2" not in summary
    assert "***" in summary
    assert "ls" in summary


def test_summarize_tool_args_truncates_long_values():
    """长值截断到 ARG_VALUE_MAX_CHARS 字符 + 截断标记。"""
    # Arrange
    args = {"content": "x" * 5000}

    # Act
    summary = summarize_tool_args(args)

    # Assert
    assert "x" * (ARG_VALUE_MAX_CHARS + 1) not in summary
    assert "已截断" in summary


def test_summarize_tool_args_handles_empty_and_non_string():
    """空参数 / 非字符串值不报错。"""
    # Arrange / Act / Assert
    assert summarize_tool_args(None) == "{}"
    assert summarize_tool_args({}) == "{}"
    summary = summarize_tool_args({"nested": {"a": 1}, "flag": True})
    assert "a" in summary


def test_approval_request_to_dict_shape_matches_frontend_contract():
    """to_dict 的键集合是前端契约——改动需同步前端 agent。"""
    # Arrange
    req = _make_request()

    # Act
    payload = req.to_dict()

    # Assert
    assert set(payload.keys()) == {
        "request_id",
        "tool_name",
        "args_summary",
        "risk",
        "message",
        "created_at",
    }


def test_approval_request_to_dict_includes_authoritative_plugin_name():
    """R95: 只有带权威插件名的请求才下发 plugin_name。"""
    req = ApprovalRequest.create(
        tool_name="plugin__demo__hello",
        args={},
        risk="suspicious",
        message="需要确认",
        plugin_name="demo",
    )
    blank = ApprovalRequest.create(
        tool_name="plugin__demo__hello",
        args={},
        risk="suspicious",
        message="需要确认",
        plugin_name="",
    )

    assert req.to_dict()["plugin_name"] == "demo"
    assert "plugin_name" not in blank.to_dict()


def test_approval_request_to_dict_includes_tool_call_id_when_provided():
    """2026-12-06: tool_call_id 只在提供时下发（前端据此挂等待态）。"""
    req = ApprovalRequest.create(
        tool_name="terminal",
        args={"command": "rm -rf build"},
        risk="destructive",
        message="需要确认",
        tool_call_id="call-abc",
    )
    blank = ApprovalRequest.create(
        tool_name="terminal",
        args={"command": "ls"},
        risk="safe",
        message="需要确认",
    )

    assert req.to_dict()["tool_call_id"] == "call-abc"
    assert "tool_call_id" not in blank.to_dict()


def test_summarize_tool_args_redacts_nested_secret_keys():
    """FIX-5: 脱敏递归进入嵌套 dict/list —— 顶层脱敏挡不住嵌套泄漏。"""
    # Arrange
    args = {
        "config": {"api_key": "sk-12345", "inner": {"auth_token": "tok-9"}},
        "servers": [{"password": "hunter2"}],
        "plain": "visible",
    }

    # Act
    summary = summarize_tool_args(args)

    # Assert
    assert "sk-12345" not in summary
    assert "tok-9" not in summary
    assert "hunter2" not in summary
    assert "***" in summary
    assert "visible" in summary  # 非秘密值不受影响


def test_summarize_tool_args_survives_cyclic_structures():
    """深度封顶切断自引用结构 —— 不爆栈, 返回合法字符串。"""
    # Arrange
    cycle: dict = {"name": "x"}
    cycle["self"] = cycle

    # Act
    summary = summarize_tool_args({"payload": cycle})

    # Assert
    assert isinstance(summary, str)
    assert "x" in summary


def test_redact_sensitive_args_redacts_without_truncating():
    """结构保留式脱敏：秘密值替成 ***，其余类型与全文保持不变。"""
    # Arrange
    args = {
        "api_key": "sk-secret-123",
        "query": "sage",
        "limit": 5,
        "flags": [True, {"auth_token": "tok-9", "name": "x"}],
    }

    # Act
    safe = redact_sensitive_args(args)

    # Assert
    assert safe["api_key"] == "***"
    assert safe["query"] == "sage"
    assert safe["limit"] == 5  # 非字符串叶子保类型
    assert safe["flags"][0] is True
    assert safe["flags"][1]["auth_token"] == "***"
    assert safe["flags"][1]["name"] == "x"
    assert "sk-secret-123" not in str(safe)
    assert "tok-9" not in str(safe)


def test_redact_sensitive_args_preserves_long_values():
    """与 summarize_tool_args 不同：落盘场景不截断长值。"""
    # Arrange
    long_text = "a" * (ARG_VALUE_MAX_CHARS * 2)

    # Act
    safe = redact_sensitive_args({"content": long_text})

    # Assert
    assert safe["content"] == long_text


def test_redact_sensitive_args_handles_non_dict_and_cycles():
    """非 dict 输入原样返回；自引用结构被深度封顶切断。"""
    # Arrange
    cycle: dict = {"name": "x"}
    cycle["self"] = cycle

    # Act
    safe_cycle = redact_sensitive_args(cycle)
    safe_str = redact_sensitive_args("plain")

    # Assert
    assert safe_str == "plain"
    assert safe_cycle["name"] == "x"
    assert "超过嵌套深度上限" in str(safe_cycle)


def test_approval_request_create_with_timeout_sets_expires_at():
    """2026-12-18：提供 timeout_secs 时 created_at+timeout → expires_at（to_dict 透出）。"""
    req = ApprovalRequest.create(
        tool_name="bash",
        args={"command": "ls"},
        risk="safe",
        message="需要审批",
        timeout_secs=300,
    )
    assert req.expires_at == pytest.approx(req.created_at + 300, abs=1e-6)
    assert req.to_dict()["expires_at"] == pytest.approx(req.expires_at)


def test_approval_request_create_without_timeout_omits_expires_at():
    req = ApprovalRequest.create(
        tool_name="bash", args={}, risk="safe", message="需要审批"
    )
    assert req.expires_at is None
    assert "expires_at" not in req.to_dict()
