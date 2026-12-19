"""AgentExecutor 接缝单测（round5 P2 长尾，2026-12-19）。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

from backend.orchestration.agent_executor import (
    EXECUTOR_EXTERNAL,
    EXECUTOR_INPROCESS,
    CallableAgentExecutor,
    ExternalCommandAgentExecutor,
    ExternalExecutorConfig,
    parse_external_command,
    parse_external_response,
    resolve_executor_name,
    wrap_agent_runner,
)

pytestmark = pytest.mark.unit


class TestParseExternalCommand:
    def test_missing_or_empty_raises(self):
        for raw in (None, "", "   "):
            with pytest.raises(ValueError, match="external_agent_command_missing"):
                parse_external_command(raw)

    def test_json_array_parsed(self):
        assert parse_external_command('["claude", "-p", "--json"]') == (
            "claude",
            "-p",
            "--json",
        )

    def test_json_invalid_raises(self):
        with pytest.raises(ValueError, match="external_agent_command_invalid"):
            parse_external_command("[not-json")
        with pytest.raises(ValueError, match="external_agent_command_invalid"):
            parse_external_command('["ok", 1]')

    def test_shell_like_string_uses_shlex(self):
        assert parse_external_command('my-harness --mode "fast path"') == (
            "my-harness",
            "--mode",
            "fast path",
        )


class TestConfigFromEnv:
    def test_defaults_and_clamp(self):
        cfg = ExternalExecutorConfig.from_env(
            {"SAGE_AGENT_EXECUTOR_CMD": "fake-cmd"}
        )
        assert cfg.command == ("fake-cmd",)
        assert cfg.timeout_seconds == 300.0

        low = ExternalExecutorConfig.from_env(
            {"SAGE_AGENT_EXECUTOR_CMD": "fake-cmd", "SAGE_AGENT_EXECUTOR_TIMEOUT": "1"}
        )
        assert low.timeout_seconds == 5.0
        high = ExternalExecutorConfig.from_env(
            {"SAGE_AGENT_EXECUTOR_CMD": "fake-cmd", "SAGE_AGENT_EXECUTOR_TIMEOUT": "99999"}
        )
        assert high.timeout_seconds == 3600.0
        bad = ExternalExecutorConfig.from_env(
            {"SAGE_AGENT_EXECUTOR_CMD": "fake-cmd", "SAGE_AGENT_EXECUTOR_TIMEOUT": "abc"}
        )
        assert bad.timeout_seconds == 300.0

    def test_missing_command_raises(self):
        with pytest.raises(ValueError, match="external_agent_command_missing"):
            ExternalExecutorConfig.from_env({})


class TestBuildRequestAndParseResponse:
    def test_build_external_request_allowlist(self, ):
        from backend.orchestration.agent_executor import build_external_request

        task = SimpleNamespace(
            task_id="t1",
            name="Subtask t2",
            description="desc",
            task_type="coding",
            parameters={
                "goal": "do it",
                "scratch_dir": "/tmp/s",
                "retry_hint": {"attempt": 1},
                "fact_context": "big secret facts",
                "history": [{"role": "user", "content": "x"}],
            },
        )
        req = build_external_request(task, "coder")
        assert req["task_id"] == "t1"
        assert req["goal"] == "do it"
        assert req["agent_id"] == "coder"
        assert req["parameters"]["scratch_dir"] == "/tmp/s"
        assert "fact_context" not in req["parameters"]
        assert "history" not in req["parameters"]

    def test_goal_falls_back_to_description(self):
        from backend.orchestration.agent_executor import build_external_request

        task = SimpleNamespace(task_id="t1", name="n", description="d", parameters={})
        req = build_external_request(task, None)
        assert req["goal"] == "d"
        assert req["task_type"] == "general"

    def test_nonzero_exit_raises_with_stderr(self):
        with pytest.raises(RuntimeError, match="external_agent_failed: 外部执行器退出码 3"):
            parse_external_response("stdout text", 3, "boom detail")

    def test_json_object_success(self):
        out = parse_external_response(
            json.dumps({"status": "succeeded", "output": "done"}), 0, ""
        )
        assert out == {"status": "succeeded", "output": "done"}

    def test_json_object_without_output_uses_rest(self):
        out = parse_external_response(
            json.dumps({"status": "succeeded", "summary": "x"}), 0, ""
        )
        assert out == {"status": "succeeded", "output": {"summary": "x"}}

    def test_json_status_failed_or_error_raises(self):
        with pytest.raises(RuntimeError, match="external_agent_failed: nope"):
            parse_external_response(
                json.dumps({"status": "failed", "error": "nope"}), 0, ""
            )
        with pytest.raises(RuntimeError, match="external_agent_failed: bad"):
            parse_external_response(json.dumps({"error": "bad"}), 0, "")

    def test_empty_output_raises(self):
        with pytest.raises(RuntimeError, match="output 为空"):
            parse_external_response(json.dumps({"status": "succeeded", "output": ""}), 0, "")
        with pytest.raises(RuntimeError, match="output 为空"):
            parse_external_response(json.dumps({"status": "succeeded"}), 0, "")

    def test_plain_text_stdout_is_output(self):
        out = parse_external_response("  hello world  ", 0, "")
        assert out == {"status": "succeeded", "output": "hello world"}

    def test_non_object_json_is_output(self):
        out = parse_external_response("[1, 2]", 0, "")
        assert out == {"status": "succeeded", "output": [1, 2]}

    def test_empty_stdout_raises(self):
        with pytest.raises(RuntimeError, match="没有输出"):
            parse_external_response("   ", 0, "")

    def test_output_truncated(self):
        out = parse_external_response("x" * 200_050, 0, "")
        assert len(out["output"]) == 200_000
        assert out["output"].endswith("…")


class TestResolveExecutorName:
    def test_default_inprocess(self):
        assert resolve_executor_name(SimpleNamespace(parameters={}), env={}) == EXECUTOR_INPROCESS

    def test_env_selects_external(self):
        assert resolve_executor_name(None, env={"SAGE_AGENT_EXECUTOR": "external"}) == EXECUTOR_EXTERNAL

    def test_task_parameter_wins_over_env(self):
        task = SimpleNamespace(parameters={"agent_executor": "inprocess"})
        assert resolve_executor_name(task, env={"SAGE_AGENT_EXECUTOR": "external"}) == EXECUTOR_INPROCESS

    def test_invalid_values_ignored(self):
        task = SimpleNamespace(parameters={"agent_executor": "bogus"})
        assert resolve_executor_name(task, env={"SAGE_AGENT_EXECUTOR": "nope"}) == EXECUTOR_INPROCESS


class TestSeamRouting:
    @pytest.mark.asyncio()
    async def test_inprocess_delegates_to_default_runner(self):
        calls = []

        async def default_runner(task, agent_id):
            calls.append((task.task_id, agent_id))
            return {"status": "succeeded", "output": "inproc"}

        runner = wrap_agent_runner(default_runner)
        task = SimpleNamespace(task_id="t1", parameters={})
        out = await runner(task, "coder")
        assert out == {"status": "succeeded", "output": "inproc"}
        assert calls == [("t1", "coder")]

    @pytest.mark.asyncio()
    async def test_external_routes_to_command_executor(self, monkeypatch):
        script = (
            "import json, sys\n"
            "req = json.load(sys.stdin)\n"
            "print(json.dumps({'status': 'succeeded', 'output': req['goal']}))\n"
        )
        monkeypatch.setenv("SAGE_AGENT_EXECUTOR", "external")
        monkeypatch.setenv(
            "SAGE_AGENT_EXECUTOR_CMD",
            json.dumps([sys.executable, "-c", script]),
        )

        async def default_runner(task, agent_id):
            raise AssertionError("default runner must not run when external selected")

        runner = wrap_agent_runner(default_runner)
        task = SimpleNamespace(
            task_id="t1", name="n", description="d", task_type="general",
            parameters={"goal": "hello-external"},
        )
        out = await runner(task, "coder")
        assert out == {"status": "succeeded", "output": "hello-external"}

    def test_wrap_non_callable_returns_as_is(self):
        assert wrap_agent_runner(None) is None
        assert wrap_agent_runner("x") == "x"

    @pytest.mark.asyncio()
    async def test_callable_adapter(self):
        async def runner(task, agent_id):
            return {"status": "succeeded", "output": agent_id}

        adapter = CallableAgentExecutor(runner)
        out = await adapter(SimpleNamespace(), "researcher")
        assert out == {"status": "succeeded", "output": "researcher"}


class TestExternalCommandExecutorSubprocess:
    def _task(self, goal="do work"):
        return SimpleNamespace(
            task_id="t1", name="n", description="d", task_type="general",
            parameters={"goal": goal, "scratch_dir": "/tmp/s"},
        )

    @pytest.mark.asyncio()
    async def test_roundtrip_and_env_drop(self):
        script = (
            "import json, os, sys\n"
            "req = json.load(sys.stdin)\n"
            "print(json.dumps({'status': 'succeeded', 'output': {"
            "'goal': req['goal'], 'agent': req['agent_id'], "
            "'token': os.environ.get('SAGE_LOCAL_AUTH_TOKEN'), "
            "'has_path': bool(os.environ.get('PATH'))}}))\n"
        )
        cfg = ExternalExecutorConfig(
            command=(sys.executable, "-c", script), timeout_seconds=30.0
        )
        executor = ExternalCommandAgentExecutor(
            cfg,
            env={
                "PATH": os.environ.get("PATH", ""),
                "SAGE_LOCAL_AUTH_TOKEN": "secret-token",
            },
        )
        out = await executor.execute(self._task("hello"), "coder")
        assert out["status"] == "succeeded"
        assert out["output"]["goal"] == "hello"
        assert out["output"]["agent"] == "coder"
        assert out["output"]["token"] is None
        assert out["output"]["has_path"] is True

    @pytest.mark.asyncio()
    async def test_nonzero_exit_raises(self):
        script = "import sys; sys.stderr.write('bad exit'); sys.exit(4)"
        cfg = ExternalExecutorConfig(
            command=(sys.executable, "-c", script), timeout_seconds=30.0
        )
        with pytest.raises(RuntimeError, match="external_agent_failed"):
            await ExternalCommandAgentExecutor(cfg).execute(self._task(), "coder")

    @pytest.mark.asyncio()
    async def test_timeout_kills_and_raises(self):
        cfg = ExternalExecutorConfig(
            command=(sys.executable, "-c", "import time; time.sleep(5)"),
            timeout_seconds=0.4,
        )
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="external_agent_timeout"):
            await ExternalCommandAgentExecutor(cfg).execute(self._task(), "coder")
        assert time.monotonic() - started < 4.0

    @pytest.mark.asyncio()
    async def test_interrupt_event_terminates_and_raises(self):
        cfg = ExternalExecutorConfig(
            command=(sys.executable, "-c", "import time; time.sleep(5)"),
            timeout_seconds=30.0,
        )
        interrupt_event = asyncio.Event()
        executor = ExternalCommandAgentExecutor(cfg, interrupt_event=interrupt_event)

        async def _fire():
            await asyncio.sleep(0.3)
            interrupt_event.set()

        asyncio.ensure_future(_fire())
        with pytest.raises(RuntimeError, match="subtask interrupted by user"):
            await executor.execute(self._task(), "coder")

    @pytest.mark.asyncio()
    async def test_spawn_failure_raises_clear_error(self):
        cfg = ExternalExecutorConfig(
            command=("definitely-not-a-real-binary-xyz-123",), timeout_seconds=5.0
        )
        with pytest.raises(RuntimeError, match="external_agent_spawn_failed"):
            await ExternalCommandAgentExecutor(cfg).execute(self._task(), "coder")


class TestReviewFixRegressions:
    def test_empty_error_field_dropped_and_zero_output_accepted(self):
        with pytest.raises(RuntimeError, match="output 为空"):
            parse_external_response(json.dumps({"error": ""}), 0, "")
        out = parse_external_response(json.dumps({"status": "succeeded", "output": 0}), 0, "")
        assert out == {"status": "succeeded", "output": 0}
        out_false = parse_external_response(
            json.dumps({"status": "succeeded", "output": False}), 0, ""
        )
        assert out_false == {"status": "succeeded", "output": False}

    def test_non_string_json_output_too_large_rejected(self):
        big = {"blob": "x" * 250_000}
        with pytest.raises(RuntimeError, match="external_agent_output_too_large"):
            parse_external_response(
                json.dumps({"status": "succeeded", "output": big}), 0, ""
            )

    @pytest.mark.asyncio()
    async def test_flooding_stdout_is_bounded_and_killed(self):
        script = "import sys; sys.stdout.write('x' * 2000000); sys.stdout.flush()"
        cfg = ExternalExecutorConfig(
            command=(sys.executable, "-c", script), timeout_seconds=30.0
        )
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="external_agent_output_limit"):
            await ExternalCommandAgentExecutor(cfg).execute(
                SimpleNamespace(task_id="t1", name="n", description="d", parameters={}),
                "coder",
            )
        assert time.monotonic() - started < 10.0
