"""保存式 workflow 脚本 + 工具单测（round5 P2 长尾，2026-12-19）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from backend.orchestration.workflow_scripts import (
    MAX_TOTAL_TASKS,
    WorkflowScriptError,
    discover_workflow_scripts,
    expand_prompt,
    find_workflow_script,
    load_workflow_script_file,
    parse_workflow_script,
    run_workflow_script,
    workflow_search_dirs,
)
from backend.tools.workflow_script_tool import (
    ListWorkflowScriptsTool,
    RunWorkflowScriptTool,
    workflow_scripts_enabled,
)

pytestmark = pytest.mark.unit


def _valid_data(**overrides):
    data = {
        "name": "implement-and-review",
        "description": "worker 实现 → reviewer 审查",
        "steps": [
            {"id": "implement", "agent": "coder", "prompt": "实现：{{input}}"},
            {"id": "review", "agent": "reviewer", "prompt": "审查：\n{{previous}}"},
        ],
    }
    data.update(overrides)
    return data


class TestParseWorkflowScript:
    def test_valid_minimal(self):
        script = parse_workflow_script(_valid_data(), source="project")
        assert script.name == "implement-and-review"
        assert script.source == "project"
        assert script.task_count == 2
        assert script.steps[0].id == "implement"
        assert script.steps[0].tasks[0].agent == "coder"
        assert script.steps[0].parallel is False

    def test_parallel_step(self):
        script = parse_workflow_script(
            {
                "name": "fan-out",
                "steps": [
                    {
                        "id": "research",
                        "parallel": [
                            {"agent": "researcher", "prompt": "a {{input}}"},
                            {"agent": "researcher", "prompt": "b {{input}}"},
                        ],
                    }
                ],
            }
        )
        assert script.steps[0].parallel is True
        assert script.task_count == 2

    def test_default_step_id_and_fallback_name(self):
        script = parse_workflow_script(
            {"steps": [{"agent": "coder", "prompt": "x"}]},
            fallback_name="from-file",
        )
        assert script.name == "from-file"
        assert script.steps[0].id == "step-1"

    @pytest.mark.parametrize(
        ("raw", "match"),
        [
            ([], "顶层必须是对象"),
            ({"name": "Bad Name", "steps": [{"agent": "a", "prompt": "x"}]}, "name 不合规"),
            ({"name": "ok", "steps": []}, "steps 必须是非空列表"),
            ({"name": "ok", "steps": "nope"}, "steps 必须是非空列表"),
            ({"name": "ok", "steps": [{"agent": "a", "prompt": "x", "id": "Bad Id"}]}, "id 不合规"),
            ({"name": "ok", "steps": [
                {"id": "dup", "agent": "a", "prompt": "x"},
                {"id": "dup", "agent": "a", "prompt": "y"},
            ]}, "id 重复"),
            ({"name": "ok", "steps": [{"agent": "", "prompt": "x"}]}, "agent 必须是非空字符串"),
            ({"name": "ok", "steps": [{"agent": "a", "prompt": "  "}]}, "prompt 必须是非空字符串"),
            ({"name": "ok", "steps": [{"agent": "a"}]}, "prompt 必须是非空字符串"),
            ({"name": "ok", "steps": [{"agent": "a", "prompt": "x", "parallel": [{"agent": "b", "prompt": "y"}]}]}, "不能同时声明"),
            ({"name": "ok", "steps": [{"parallel": []}]}, "parallel 必须是非空任务列表"),
            ({"name": "ok", "steps": [{"description": 1}]}, "必须是非空字符串"),
        ],
    )
    def test_invalid_shapes_rejected(self, raw, match):
        with pytest.raises(WorkflowScriptError, match=match):
            parse_workflow_script(raw)

    def test_limits_enforced(self):
        with pytest.raises(WorkflowScriptError, match="steps 过多"):
            parse_workflow_script(
                {"name": "ok", "steps": [{"agent": "a", "prompt": "x"}] * 17}
            )
        with pytest.raises(WorkflowScriptError, match="parallel 任务过多"):
            parse_workflow_script(
                {"name": "ok", "steps": [{"parallel": [{"agent": "a", "prompt": "x"}] * 9}]}
            )
        with pytest.raises(WorkflowScriptError, match="prompt 超长"):
            parse_workflow_script(
                {"name": "ok", "steps": [{"agent": "a", "prompt": "x" * 20_001}]}
            )
        # 总数上限：3 步 × 8 并行 = 24（合法），再加 1 超限
        steps = [
            {"parallel": [{"agent": "a", "prompt": "x"}] * 8} for _ in range(3)
        ]
        script = parse_workflow_script({"name": "ok", "steps": steps})
        assert script.task_count == MAX_TOTAL_TASKS
        over = [
            {"parallel": [{"agent": "a", "prompt": "x"}] * 8} for _ in range(3)
        ] + [{"agent": "a", "prompt": "x"}]
        with pytest.raises(WorkflowScriptError, match="总任务数过多"):
            parse_workflow_script({"name": "ok", "steps": over})

    def test_description_capped(self):
        script = parse_workflow_script(
            {"name": "ok", "description": "d" * 900, "steps": [{"agent": "a", "prompt": "x"}]}
        )
        assert len(script.description) == 500


class TestLoadAndDiscovery:
    def test_load_yaml_and_json(self, tmp_path):
        yml = tmp_path / "a.yaml"
        yml.write_text(
            "name: my-flow\nsteps:\n  - agent: coder\n    prompt: do {{input}}\n",
            encoding="utf-8",
        )
        json_file = tmp_path / "b.json"
        json_file.write_text(
            json.dumps({"name": "json-flow", "steps": [{"agent": "coder", "prompt": "x"}]}),
            encoding="utf-8",
        )
        assert load_workflow_script_file(yml, source="project").name == "my-flow"
        assert load_workflow_script_file(json_file, source="user").name == "json-flow"

    def test_load_rejects_huge_and_broken(self, tmp_path):
        huge = tmp_path / "huge.yaml"
        huge.write_text("x" * (300 * 1024), encoding="utf-8")
        with pytest.raises(WorkflowScriptError, match="过大"):
            load_workflow_script_file(huge)
        broken = tmp_path / "broken.yaml"
        broken.write_text("steps: [unclosed", encoding="utf-8")
        with pytest.raises(WorkflowScriptError, match="解析失败"):
            load_workflow_script_file(broken)

    def test_search_dirs_priority(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        env_dir = tmp_path / "envdir"
        ws = tmp_path / "ws"
        dirs = workflow_search_dirs(
            str(ws), env={"SAGE_WORKFLOW_SCRIPTS_DIR": os.pathsep.join([str(env_dir)])}
        )
        assert dirs == [
            (env_dir, "env"),
            (ws / ".sage" / "workflows", "project"),
            (home / ".sage" / "workflows", "user"),
        ]

    def test_discover_dedupes_by_name_and_skips_invalid(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        ws = tmp_path / "ws"
        project_dir = ws / ".sage" / "workflows"
        project_dir.mkdir(parents=True)
        user_dir = home / ".sage" / "workflows"
        user_dir.mkdir(parents=True)

        (project_dir / "flow.yaml").write_text(
            "name: shared\ndescription: project-version\nsteps:\n  - agent: a\n    prompt: x\n",
            encoding="utf-8",
        )
        (user_dir / "flow.yaml").write_text(
            "name: shared\ndescription: user-version\nsteps:\n  - agent: b\n    prompt: y\n",
            encoding="utf-8",
        )
        (user_dir / "only-user.yaml").write_text(
            "name: only-user\nsteps:\n  - agent: a\n    prompt: x\n",
            encoding="utf-8",
        )
        (user_dir / "broken.yaml").write_text("not: [valid", encoding="utf-8")
        (user_dir / "ignored.txt").write_text("ignored", encoding="utf-8")

        scripts = discover_workflow_scripts(str(ws), env={})
        by_name = {s.name: s for s in scripts}
        assert set(by_name) == {"shared", "only-user"}
        # 高优先级（project）先到先得
        assert by_name["shared"].source == "project"
        assert by_name["shared"].description == "project-version"
        assert by_name["only-user"].source == "user"

    def test_discover_skips_non_utf8_file_without_crashing(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        ws = tmp_path / "ws"
        project_dir = ws / ".sage" / "workflows"
        project_dir.mkdir(parents=True)
        (project_dir / "bad.yaml").write_bytes(b"\xff\xfe\x00bad")
        (project_dir / "good.yaml").write_text(
            "name: good\nsteps:\n  - agent: a\n    prompt: x\n",
            encoding="utf-8",
        )
        scripts = discover_workflow_scripts(str(ws), env={})
        assert [s.name for s in scripts] == ["good"]

    def test_find_rejects_bad_name_shape(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
        assert find_workflow_script("../evil", env={}) is None
        assert find_workflow_script("has space", env={}) is None
        assert find_workflow_script("missing", env={}) is None


class TestExpandPrompt:
    def test_placeholders(self):
        out = expand_prompt("A {{input}} B {{previous}} C {{other}}", input_text="i", previous="p")
        assert out == "A i B p C {{other}}"

    def test_empty_values_replace(self):
        assert expand_prompt("x{{input}}y", input_text="", previous="") == "xy"

    def test_single_pass_does_not_reexpand_injected_values(self):
        out = expand_prompt(
            "{{input}} and {{previous}}",
            input_text="literal {{previous}}",
            previous="SECRET",
        )
        assert out == "literal {{previous}} and SECRET"


class _FakeDispatcher:
    def __init__(self, outputs=None, error=None):
        self.calls = []
        self.notify_calls = []
        self.internal_flags = []
        self.workspace_root = None
        self._outputs = list(outputs or [])
        self._error = error

    async def dispatch(self, tasks, *, internal=False):
        self.calls.append(tasks)
        self.internal_flags.append(internal)
        if self._error is not None:
            raise RuntimeError(self._error)
        if self._outputs:
            return self._outputs.pop(0)
        return f"output-{len(self.calls)}"

    def notify_tool_call(self, tool_call_id):
        self.notify_calls.append(tool_call_id)


class TestRunWorkflowScript:
    @pytest.mark.asyncio()
    async def test_chain_expands_previous(self):
        script = parse_workflow_script(
            {
                "name": "chain",
                "steps": [
                    {"id": "s1", "agent": "coder", "prompt": "do {{input}}"},
                    {"id": "s2", "agent": "reviewer", "prompt": "review {{previous}}"},
                ],
            }
        )
        dispatcher = _FakeDispatcher(outputs=["impl result", "review result"])
        result = await run_workflow_script(
            script, "the task", dispatch=dispatcher.dispatch, agent_checker=lambda a: True
        )
        assert result["workflow"] == "chain"
        assert result["output"] == "review result"
        assert [s["tasks"] for s in result["steps"]] == [1, 1]
        assert dispatcher.calls[0][0]["goal"] == "do the task"
        assert dispatcher.calls[1][0]["goal"] == "review impl result"
        assert result["steps"][0]["output"] == "impl result"

    @pytest.mark.asyncio()
    async def test_parallel_step_dispatches_group_in_one_call(self):
        script = parse_workflow_script(
            {
                "name": "fan",
                "steps": [
                    {
                        "id": "research",
                        "parallel": [
                            {"agent": "researcher", "prompt": "a {{input}}"},
                            {"agent": "researcher", "prompt": "b {{input}}"},
                        ],
                    }
                ],
            }
        )
        dispatcher = _FakeDispatcher(outputs=["combined"])
        result = await run_workflow_script(
            script, "topic", dispatch=dispatcher.dispatch
        )
        assert len(dispatcher.calls) == 1
        assert [t["goal"] for t in dispatcher.calls[0]] == ["a topic", "b topic"]
        assert result["steps"][0]["parallel"] is True
        assert result["steps"][0]["tasks"] == 2

    @pytest.mark.asyncio()
    async def test_agent_checker_rejects_unknown_before_dispatch(self):
        script = parse_workflow_script(
            {
                "name": "check",
                "steps": [{"agent": "ghost", "prompt": "x"}],
            }
        )
        dispatcher = _FakeDispatcher()
        with pytest.raises(WorkflowScriptError, match="unknown_agent: agent 'ghost'"):
            await run_workflow_script(
                script, "", dispatch=dispatcher.dispatch, agent_checker=lambda a: False
            )
        assert dispatcher.calls == []

    @pytest.mark.asyncio()
    async def test_expanded_prompt_over_limit_rejected(self):
        script = parse_workflow_script(
            {
                "name": "loud",
                "steps": [
                    {"id": "s1", "agent": "coder", "prompt": "{{input}}{{input}}{{input}}"}
                ],
            }
        )
        dispatcher = _FakeDispatcher()
        with pytest.raises(WorkflowScriptError, match="prompt_too_long: step s1"):
            await run_workflow_script(script, "x" * 8_000, dispatch=dispatcher.dispatch)
        assert dispatcher.calls == []

    @pytest.mark.asyncio()
    async def test_dispatch_failure_wrapped_with_step_id(self):
        script = parse_workflow_script(
            {"name": "boom", "steps": [{"id": "s1", "agent": "coder", "prompt": "x"}]}
        )
        dispatcher = _FakeDispatcher(error="budget_exceeded")
        with pytest.raises(WorkflowScriptError, match="workflow_step_failed: step s1"):
            await run_workflow_script(script, "", dispatch=dispatcher.dispatch)

    @pytest.mark.asyncio()
    async def test_truncation_bounds(self):
        script = parse_workflow_script(
            {
                "name": "long",
                "steps": [
                    {"id": "s1", "agent": "coder", "prompt": "x"},
                    {"id": "s2", "agent": "coder", "prompt": "y {{previous}}"},
                ],
            }
        )
        long_output = "z" * 20_000
        dispatcher = _FakeDispatcher(outputs=[long_output, "short"])
        result = await run_workflow_script(script, "", dispatch=dispatcher.dispatch)
        assert len(result["steps"][0]["output"]) == 2000
        # previous 截断到 8000 后才注入下一步 prompt
        step2_goal = dispatcher.calls[1][0]["goal"]
        assert step2_goal.startswith("y ")
        assert "z" * 7999 + "…" in step2_goal
        assert "z" * 8000 not in step2_goal


class TestWorkflowScriptTools:
    def test_env_flag(self):
        assert workflow_scripts_enabled({}) is False
        assert workflow_scripts_enabled({"SAGE_WORKFLOW_SCRIPTS": "0"}) is False
        for value in ("1", "true", "YES", "on"):
            assert workflow_scripts_enabled({"SAGE_WORKFLOW_SCRIPTS": value}) is True

    def test_list_tool_schema_and_risk(self, tmp_path):
        env_dir = tmp_path / "flows"
        env_dir.mkdir()
        (env_dir / "demo.yaml").write_text(
            "name: demo\ndescription: d\nsteps:\n  - agent: coder\n    prompt: x\n",
            encoding="utf-8",
        )
        tool = ListWorkflowScriptsTool(env={"SAGE_WORKFLOW_SCRIPTS_DIR": str(env_dir)})
        assert tool.schema.name == "list_workflow_scripts"
        assert tool.risk.value == "read"
        res = tool.execute()
        assert res.success is True
        assert res.content["count"] == 1
        assert res.content["workflows"][0]["name"] == "demo"
        assert res.content["workflows"][0]["steps"][0]["agents"] == ["coder"]

    def test_run_tool_metadata(self):
        dispatcher = _FakeDispatcher()
        tool = RunWorkflowScriptTool(dispatcher)
        assert tool.schema.name == "run_workflow_script"
        assert tool.schema.parameters["required"] == ["name"]
        assert tool.risk.value == "write_local"
        assert tool.concurrency_safe is False
        sync_res = tool.execute(name="x")
        assert sync_res.success is False
        assert "execute_async" in sync_res.error

    @pytest.mark.asyncio()
    async def test_run_tool_executes_script(self, tmp_path):
        env_dir = tmp_path / "flows"
        env_dir.mkdir()
        (env_dir / "flow.yaml").write_text(
            "name: flow\nsteps:\n  - agent: coder\n    prompt: do {{input}}\n",
            encoding="utf-8",
        )
        dispatcher = _FakeDispatcher(outputs=["result!"])
        tool = RunWorkflowScriptTool(
            dispatcher,
            env={"SAGE_WORKFLOW_SCRIPTS_DIR": str(env_dir)},
            agent_checker=lambda agent: True,
        )
        res = await tool.execute_async(name="flow", input="go", _tool_call_id="call-1")
        assert res.success is True
        assert res.content["workflow"] == "flow"
        assert res.content["output"] == "result!"
        assert dispatcher.calls[0][0]["goal"] == "do go"
        assert dispatcher.notify_calls == ["call-1"]
        assert dispatcher.internal_flags == [True]

    @pytest.mark.asyncio()
    async def test_run_tool_error_paths(self, tmp_path):
        env_dir = tmp_path / "flows"
        env_dir.mkdir()
        (env_dir / "flow.yaml").write_text(
            "name: flow\nsteps:\n  - agent: ghost\n    prompt: x\n",
            encoding="utf-8",
        )
        env = {"SAGE_WORKFLOW_SCRIPTS_DIR": str(env_dir)}
        dispatcher = _FakeDispatcher()

        tool = RunWorkflowScriptTool(dispatcher, env=env, agent_checker=lambda a: False)
        bad_name = await tool.execute_async(name="  ")
        assert bad_name.success is False
        assert "name" in bad_name.error
        missing = await tool.execute_async(name="nope")
        assert missing.success is False
        assert "workflow_not_found" in missing.error
        too_long = await tool.execute_async(name="flow", input="x" * 8001)
        assert too_long.success is False
        assert "超长" in too_long.error
        unknown_agent = await tool.execute_async(name="flow")
        assert unknown_agent.success is False
        assert "workflow_failed" in unknown_agent.error
        assert "unknown_agent" in unknown_agent.error

        failing = RunWorkflowScriptTool(
            _FakeDispatcher(error="budget_exceeded"), env=env, agent_checker=lambda a: True
        )
        boom = await failing.execute_async(name="flow")
        assert boom.success is False
        assert "workflow_step_failed" in boom.error


class _AsyncWorkflowToolStub:
    """run_loop async special-case 测试桩：同步 execute 不应被调用。"""

    def __init__(self) -> None:
        self.called_with = None

    def execute(self, **kwargs):
        raise AssertionError("sync execute must not be called")

    async def execute_async(self, **kwargs):
        from backend.tools.base import ToolResult

        self.called_with = kwargs
        return ToolResult(success=True, content={"ok": True})


@pytest.mark.asyncio()
async def test_run_loop_dispatches_workflow_script_via_execute_async():
    from backend.core.legacy.agent import SageAgent

    agent = SageAgent()
    tool = _AsyncWorkflowToolStub()
    cancelled, result = await agent._await_tool_execution_inner(
        tool, "run_workflow_script", {"name": "flow"}, tool_call_id="call-9"
    )
    assert cancelled is False
    assert result.success is True
    assert tool.called_with == {"name": "flow", "_tool_call_id": "call-9"}


class _NarrowDispatcher:
    """窄签名 dispatch（无 internal 参数）：工具须回落原样调用。"""

    def __init__(self):
        self.calls = []

    async def dispatch(self, tasks):
        self.calls.append(tasks)
        return "narrow-ok"


class TestRegistrationAndSeamWiring:
    def test_register_helper_gated_by_env(self, tmp_path):
        from types import SimpleNamespace

        from backend.tools.workflow_script_tool import register_workflow_script_tools

        class _Registry:
            def __init__(self):
                self.names = []

            def register(self, tool):
                self.names.append(tool.schema.name)

        agent = SimpleNamespace(
            tool_registry=_Registry(), profile={"tools": ["read_file"]}
        )
        dispatcher = _FakeDispatcher()
        assert register_workflow_script_tools(agent, dispatcher, env={}) is False
        assert agent.tool_registry.names == []
        assert agent.profile["tools"] == ["read_file"]

        assert (
            register_workflow_script_tools(
                agent, dispatcher, env={"SAGE_WORKFLOW_SCRIPTS": "1"}
            )
            is True
        )
        assert agent.tool_registry.names == [
            "list_workflow_scripts",
            "run_workflow_script",
        ]
        assert agent.profile["tools"] == [
            "read_file",
            "list_workflow_scripts",
            "run_workflow_script",
        ]

        no_profile = SimpleNamespace(tool_registry=_Registry(), profile=None)
        assert (
            register_workflow_script_tools(
                no_profile, dispatcher, env={"SAGE_WORKFLOW_SCRIPTS": "1"}
            )
            is True
        )

    @pytest.mark.asyncio()
    async def test_tool_falls_back_for_narrow_dispatch_signature(self, tmp_path):
        env_dir = tmp_path / "flows"
        env_dir.mkdir()
        (env_dir / "flow.yaml").write_text(
            "name: flow\nsteps:\n  - agent: coder\n    prompt: x\n",
            encoding="utf-8",
        )
        narrow = _NarrowDispatcher()
        tool = RunWorkflowScriptTool(
            narrow,
            env={"SAGE_WORKFLOW_SCRIPTS_DIR": str(env_dir)},
            agent_checker=lambda a: True,
        )
        res = await tool.execute_async(name="flow")
        assert res.success is True
        assert res.content["output"] == "narrow-ok"
        assert len(narrow.calls) == 1

    @pytest.mark.asyncio()
    async def test_chat_dispatcher_internal_dispatch_skips_plan_lifecycle(self):
        from backend.orchestration.chat_dispatcher import ChatDispatcher
        from backend.tests.unit.test_chat_dispatcher import (
            _FakeSageAgent,
            _make_queue,
            _patch_subagents,
        )

        dispatcher = ChatDispatcher(
            stream_id="s1", entry_queue=_make_queue(), run_id="orch-wf-internal"
        )
        fake = _FakeSageAgent(results=["wf result"])
        with _patch_subagents(fake):
            aggregated = await dispatcher.dispatch(
                [{"agent_id": "researcher", "goal": "wf step"}], internal=True
            )
        assert dispatcher._first_dispatch_at is None
        assert "wf result" in aggregated

    @pytest.mark.asyncio()
    async def test_chat_dispatcher_wraps_runner_with_agent_executor_seam(self):
        from unittest.mock import patch

        from backend.orchestration.agent_executor import SeamAgentRunner, wrap_agent_runner
        from backend.orchestration.chat_dispatcher import ChatDispatcher
        from backend.orchestration.subagent_runner import SubagentRunner
        from backend.tests.unit.test_chat_dispatcher import (
            _FakeSageAgent,
            _make_queue,
            _patch_subagents,
        )

        dispatcher = ChatDispatcher(
            stream_id="s1", entry_queue=_make_queue(), run_id="orch-wf-seam"
        )
        fake = _FakeSageAgent(results=["seam ok"])
        with _patch_subagents(fake), patch(
            "backend.orchestration.chat_dispatcher.wrap_agent_runner",
            wraps=wrap_agent_runner,
        ) as spy:
            await dispatcher.dispatch([{"agent_id": "researcher", "goal": "seam"}])
        assert spy.call_count == 1
        inner = spy.call_args[0][0]
        assert isinstance(inner, SubagentRunner)
        assert isinstance(spy.call_args[0][0], SubagentRunner)
        assert "interrupt_event" in spy.call_args[1]
        wrapped = wrap_agent_runner(inner)
        assert isinstance(wrapped, SeamAgentRunner)
