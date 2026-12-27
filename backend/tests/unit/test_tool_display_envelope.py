"""P1-1：结构化工具展示信封（display）+ 类型化错误（error_info）后端单测。"""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.legacy.agent import SageAgent
from backend.core.legacy.llm_client import LLMResponse, LLMToolCall
from backend.tools.base import (
    TOOL_DISPLAY_KINDS,
    ToolResult,
    normalize_tool_display,
    normalize_tool_error,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# base.py：规范化器 + to_dict
# ---------------------------------------------------------------------------


class TestNormalizeToolDisplay:
    def test_valid_display_kept_and_summary_trimmed(self):
        display = normalize_tool_display(
            {"kind": "terminal", "summary": " exit 0 ", "details": {"exit_code": 0}}
        )
        assert display == {
            "kind": "terminal",
            "summary": "exit 0",
            "details": {"exit_code": 0},
        }

    def test_invalid_display_returns_none(self):
        assert normalize_tool_display(None) is None
        assert normalize_tool_display("terminal") is None
        assert normalize_tool_display({"kind": "bogus"}) is None
        assert normalize_tool_display({"summary": "x"}) is None
        assert normalize_tool_display({"kind": 42}) is None

    def test_summary_truncated_and_blank_dropped(self):
        capped = normalize_tool_display({"kind": "read", "summary": "x" * 400})
        assert len(capped["summary"]) == 200
        blank = normalize_tool_display({"kind": "read", "summary": "   "})
        assert "summary" not in blank

    def test_kind_whitelist(self):
        assert frozenset(
            {"terminal", "read", "diff", "search", "table", "text"}
        ) == TOOL_DISPLAY_KINDS


class TestNormalizeToolError:
    def test_valid_error_normalized(self):
        error = normalize_tool_error(
            {"code": " timeout ", "message": "slow", "retryable": True}
        )
        assert error == {"code": "timeout", "message": "slow", "retryable": True}

    def test_invalid_returns_none(self):
        assert normalize_tool_error(None) is None
        assert normalize_tool_error({}) is None
        assert normalize_tool_error({"code": ""}) is None
        assert normalize_tool_error({"code": 123}) is None
        assert normalize_tool_error({"message": "no code"}) is None

    def test_non_bool_retryable_dropped_and_message_capped(self):
        error = normalize_tool_error(
            {"code": "tool_error", "retryable": "yes", "message": "m" * 900}
        )
        assert "retryable" not in error
        assert len(error["message"]) == 500

    def test_code_is_lowercased(self):
        assert normalize_tool_error({"code": " TIMEOUT "}) == {"code": "timeout"}

    def test_normalizers_do_not_mutate_input(self):
        raw_display = {"kind": "terminal", "summary": " s ", "details": {"exit_code": 0}}
        raw_error = {"code": " TIMEOUT ", "retryable": True}
        snapshot_display = dict(raw_display)
        snapshot_error = dict(raw_error)
        normalize_tool_display(raw_display)
        normalize_tool_error(raw_error)
        assert raw_display == snapshot_display
        assert raw_error == snapshot_error


class TestToolResultToDict:
    def test_optional_envelopes_in_to_dict(self):
        result = ToolResult(
            success=True,
            content={"a": 1},
            display={"kind": "text", "summary": "s"},
            error_info={"code": "x"},
        )
        payload = result.to_dict()
        assert payload["display"] == {"kind": "text", "summary": "s"}
        assert payload["error_info"] == {"code": "x"}

    def test_omitted_when_absent(self):
        payload = ToolResult(success=True, content="ok").to_dict()
        assert "display" not in payload
        assert "error_info" not in payload


# ---------------------------------------------------------------------------
# agent 序列化：display 并入成功 JSON / error_info 包成失败信封
# ---------------------------------------------------------------------------


async def _run_with_tool_result(tool_result) -> str:
    """驱动 run_loop 一次工具调用，返回写入 messages 的 tool 结果文本。"""
    tool_call = LLMToolCall(
        id="call_1",
        name="list_dir",
        arguments=json.dumps({"expression": "1+1"}),
    )
    responses = [
        LLMResponse(content="", tool_calls=[tool_call]),
        LLMResponse(content="done", tool_calls=[]),
    ]
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(side_effect=responses)
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=tool_result)
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    messages = [{"role": "user", "content": "hi"}]
    async for _evt in agent.run_loop(messages, max_iterations=5):
        pass
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert tool_messages, "expected a tool message in run_loop output"
    return tool_messages[-1]["content"]


@pytest.mark.asyncio()
async def test_agent_merges_display_into_dict_success_result():
    content = await _run_with_tool_result(
        ToolResult(
            success=True,
            content={"exit_code": 0, "stdout": "hi"},
            display={"kind": "terminal", "summary": "exit 0"},
        )
    )
    parsed = json.loads(content)
    # 原顶层字段保留 + 追加 display 键
    assert parsed["exit_code"] == 0
    assert parsed["stdout"] == "hi"
    assert parsed["display"] == {"kind": "terminal", "summary": "exit 0"}


@pytest.mark.asyncio()
async def test_agent_wraps_non_dict_success_with_content_key():
    content = await _run_with_tool_result(
        ToolResult(
            success=True,
            content="plain output",
            display={"kind": "text", "summary": "1 行"},
        )
    )
    parsed = json.loads(content)
    assert parsed == {
        "content": "plain output",
        "display": {"kind": "text", "summary": "1 行"},
    }


@pytest.mark.asyncio()
async def test_agent_without_display_keeps_legacy_serialization():
    content = await _run_with_tool_result(
        ToolResult(success=True, content={"a": 1})
    )
    assert json.loads(content) == {"a": 1}


@pytest.mark.asyncio()
async def test_agent_wraps_typed_error_envelope_and_keeps_error_text():
    content = await _run_with_tool_result(
        ToolResult(
            success=False,
            error="命令执行超时（1 秒），子进程组已被终止",
            error_info={"code": "timeout", "retryable": True},
        )
    )
    parsed = json.loads(content)
    assert parsed == {
        "success": False,
        "error": "命令执行超时（1 秒），子进程组已被终止",
        "error_info": {"code": "timeout", "retryable": True},
    }


@pytest.mark.asyncio()
async def test_agent_timeout_failure_includes_partial_content():
    """2026-12-27: bash 超时失败 → 信封透传部分输出（顶层层级对齐成功形状 + content + display）。"""
    content = await _run_with_tool_result(
        ToolResult(
            success=False,
            error="命令执行超时（1 秒），子进程组已被终止。",
            content={
                "timed_out": True,
                "exit_code": None,
                "stdout": "PARTIAL",
                "stderr": "",
                "truncated": False,
            },
            display={
                "kind": "terminal",
                "summary": "timeout after 1s",
                "details": {"timed_out": True},
            },
            error_info={"code": "timeout", "retryable": True},
        )
    )
    parsed = json.loads(content)
    assert parsed["success"] is False
    assert parsed["error_info"] == {"code": "timeout", "retryable": True}
    # review M6：顶层 stdout/stderr/exit_code/truncated 与成功结果形状对齐
    # （前端 buildShellEvidence 直接可读），content 保留完整 payload，display 透传
    assert parsed["stdout"] == "PARTIAL"
    assert parsed["stderr"] == ""
    assert parsed["exit_code"] is None
    assert parsed["truncated"] is False
    assert parsed["content"]["timed_out"] is True
    assert parsed["display"]["summary"] == "timeout after 1s"


@pytest.mark.asyncio()
async def test_agent_non_timeout_error_never_adds_partial_fields():
    """非 timeout 错误码即使 content 带 timed_out 也不透传（review L3 收窄）。"""
    content = await _run_with_tool_result(
        ToolResult(
            success=False,
            error="boom",
            content={"timed_out": True, "stdout": "LEAK"},
            error_info={"code": "tool_error", "retryable": False},
        )
    )
    parsed = json.loads(content)
    assert parsed == {
        "success": False,
        "error": "boom",
        "error_info": {"code": "tool_error", "retryable": False},
    }


@pytest.mark.asyncio()
async def test_agent_failure_without_error_info_keeps_plain_error_string():
    content = await _run_with_tool_result(
        ToolResult(success=False, error="boom")
    )
    assert content == "boom"


@pytest.mark.asyncio()
async def test_agent_typed_error_takes_precedence_over_block_payload():
    content = await _run_with_tool_result(
        ToolResult(
            success=False,
            error="blocked",
            content={"block_reason": "login_wall", "blocked_url": "https://x"},
            error_info={"code": "blocked_content", "retryable": False},
        )
    )
    parsed = json.loads(content)
    assert parsed["success"] is False
    assert parsed["error_info"] == {"code": "blocked_content", "retryable": False}


# ---------------------------------------------------------------------------
# 代表工具 opt-in：bash / read_file
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name == "nt",
    reason="bash 工具依赖 POSIX 进程组（start_verified_process 在 Windows 按设计拒绝）",
)
def test_bash_attaches_terminal_display_and_timeout_error_info():
    from backend.tools.bash_tool import BashTool

    tool = BashTool()
    ok = tool.execute(command="echo hi")
    assert ok.success is True
    assert ok.display["kind"] == "terminal"
    assert ok.display["summary"] == "exit 0"
    assert ok.display["details"]["exit_code"] == 0

    timed_out = tool.execute(command="sleep 30", timeout=1)
    assert timed_out.success is False
    assert timed_out.error_info == {"code": "timeout", "retryable": True}


def test_read_file_attaches_read_display_and_not_found_error_info(tmp_path):
    from backend.tools.file_tool import ReadFileTool

    target = tmp_path / "hello.txt"
    target.write_text("line1\nline2\nline3", encoding="utf-8")

    tool = ReadFileTool()
    ok = tool.execute(path=str(target))
    assert ok.success is True
    assert ok.display == {
        "kind": "read",
        "summary": "3 行",
        "details": {"total_lines": 3, "truncated": False},
    }

    missing = tool.execute(path=str(tmp_path / "nope.txt"))
    assert missing.success is False
    assert missing.error_info == {"code": "not_found", "retryable": False}


def test_read_file_dedup_stub_keeps_read_display(tmp_path):
    from backend.tools.file_tool import ReadFileTool

    target = tmp_path / "hello.txt"
    target.write_text("line1\nline2\nline3", encoding="utf-8")
    tool = ReadFileTool()

    first = tool.execute(path=str(target))
    assert first.success is True
    assert first.display is not None

    again = tool.execute(path=str(target))
    assert again.success is True
    assert again.content["deduped"] is True
    assert again.display == {
        "kind": "read",
        "summary": "3 行",
        "details": {"total_lines": 3, "truncated": False},
    }
