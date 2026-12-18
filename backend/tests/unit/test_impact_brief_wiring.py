"""P2-Y 影响简报接线单测：preflight code 后端种子注入 + 简报落 detail/result + planner。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.orchestration import plan_preflight
from backend.orchestration.orch_settings import OrchSettings
from backend.services.question_gate import UserQuestionGate

pytestmark = pytest.mark.unit


class FakeLLM:
    """按序返回 canned 响应的 LLM client 桩。"""

    def __init__(self, *responses: str):
        self._responses = list(responses)
        self.prompts: list = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self._responses:
            raise AssertionError("FakeLLM 收到超出预期的调用")
        return self._responses.pop(0)


def _enable(monkeypatch, client, **settings_overrides) -> None:
    monkeypatch.setenv("SAGE_ORCH_PLAN_PREFLIGHT", "1")
    monkeypatch.setattr(
        plan_preflight,
        "load_orch_settings",
        lambda: _settings(**settings_overrides),
    )
    from backend.orchestration import llm_factory

    monkeypatch.setattr(llm_factory, "build_llm_client_from_settings", lambda: client)
    monkeypatch.setattr(
        llm_factory, "build_utility_llm_client", lambda task_type=None, required_capabilities=None: client
    )
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )


def _settings(**overrides) -> OrchSettings:
    settings = OrchSettings()
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _seed_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "pyproject.toml", '[project]\nname = "demo"\n')
    _write(
        root,
        "backend/chat/plan_preflight.py",
        "def plan_preflight():\n    return 'scout'\n",
    )
    _write(
        root,
        "backend/tests/test_plan_preflight.py",
        "def test_plan_preflight():\n    pass\n",
    )
    return root


_COMPLEXITY_MEDIUM = json.dumps(
    {"complexity": "medium", "research_needed": False, "reasoning": "test"}
)
_NO_CLARIFY = json.dumps({"need_clarify": False, "questions": []})

_SCOUT_WITH_BRIEF = """## 相关文件
- backend/chat/plan_preflight.py:1 — 侦察入口

## 关键事实
- 侦察在拆解前执行（来源：plan_preflight.py）

## 架构与结构
- preflight 分澄清与侦察两阶段

## 建议起点
- 先看 plan_preflight

## 影响简报
- 改动层级: commit-effect
- 目标: 让 code 侦察先看仓库种子
- 不变量: web 后端输出逐字不变
- 受影响文件: backend/chat/plan_preflight.py — 接线
- 未决问题: 是否需要 UI 折叠
"""

_CODE_GOAL = "重构 plan_preflight() 的超时处理"


async def _collect_events():
    events: list = []

    async def _emit(event) -> None:
        events.append(event)

    return _emit, events


@pytest.mark.asyncio()
async def test_code_backend_injects_seed_and_brief(monkeypatch, tmp_path):
    root = _seed_repo(tmp_path)
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable(monkeypatch, client, plan_scout_enabled=True)
    monkeypatch.setattr(
        plan_preflight, "_resolve_preflight_workspace", lambda session_id: root
    )
    captured: dict = {}

    async def fake_scout(
        client, goal, max_iterations, emit=None, session_id=None, system_prompt=None
    ):
        captured["goal"] = goal
        captured["system_prompt"] = system_prompt
        return _SCOUT_WITH_BRIEF

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout)
    emit, events = await _collect_events()

    result = await plan_preflight.run_plan_preflight(_CODE_GOAL, emit=emit)

    assert result is not None
    # 种子注入 scout 用户消息（goal 追加区块），不改变原始目标。
    assert "仓库基础事实" in captured["goal"]
    assert "backend/chat/plan_preflight.py" in captured["goal"]
    assert "影响简报" in captured["system_prompt"]
    assert "改动层级" in captured["system_prompt"]
    # 影响简报契约排在结构化模板之后（尾部模板是模型最后看到的指令）。
    from backend.orchestration.research_router import SCOUT_STRUCTURED_OUTPUT_TEMPLATE

    assert captured["system_prompt"].index(
        SCOUT_STRUCTURED_OUTPUT_TEMPLATE
    ) < captured["system_prompt"].index("## 影响简报")
    # 结构化简报进 result / detail。
    assert result["impact_brief"]["change_layer"] == ["commit-effect"]
    assert result["impact_brief"]["invariants"] == ["web 后端输出逐字不变"]
    detail = result["scout_facts_detail"]
    assert detail["impact_brief"]["objective"] == ["让 code 侦察先看仓库种子"]
    assert detail["impact_seed"]["candidate_files"][0]["path"] == (
        "backend/chat/plan_preflight.py"
    )
    assert detail["impact_seed"]["candidate_tests"] == [
        "backend/tests/test_plan_preflight.py"
    ]
    assert detail["facts"]  # 其余结构化小节仍进事实清单
    assert all("改动层级" not in item["text"] for item in detail["facts"])
    # done 事件 detail 同样带影响简报（实时前端通道）。
    done_events = [
        event["plan_progress"]
        for event in events
        if event.get("state") == "plan_progress"
        and event["plan_progress"].get("stage") == "scout"
        and event["plan_progress"].get("status") == "done"
    ]
    assert done_events
    assert done_events[-1]["detail"]["impact_brief"]["change_layer"] == ["commit-effect"]
    assert done_events[-1]["detail"]["impact_seed"]["terms"]


@pytest.mark.asyncio()
async def test_web_backend_does_not_inject_impact_brief(monkeypatch):
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable(monkeypatch, client, plan_scout_enabled=True)
    captured: dict = {}

    async def fake_scout(
        client, goal, max_iterations, emit=None, session_id=None, system_prompt=None
    ):
        captured["goal"] = goal
        captured["system_prompt"] = system_prompt
        return "## 关键事实\n- 通用事实（来源：示例）\n"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout)

    result = await plan_preflight.run_plan_preflight("整理学习资料", emit=None)

    assert result is not None
    assert "仓库基础事实" not in captured["goal"]
    assert "影响简报" not in captured["system_prompt"]
    assert "impact_brief" not in result
    detail = result["scout_facts_detail"]
    assert "impact_brief" not in detail
    assert "impact_seed" not in detail


@pytest.mark.asyncio()
async def test_code_backend_without_brief_section_has_no_impact_brief(
    monkeypatch, tmp_path
):
    root = _seed_repo(tmp_path)
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable(monkeypatch, client, plan_scout_enabled=True)
    monkeypatch.setattr(
        plan_preflight, "_resolve_preflight_workspace", lambda session_id: root
    )

    async def fake_scout(
        client, goal, max_iterations, emit=None, session_id=None, system_prompt=None
    ):
        return "## 关键事实\n- 旧格式侦察输出（来源：示例）\n"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout)

    result = await plan_preflight.run_plan_preflight(_CODE_GOAL, emit=None)

    assert result is not None
    assert "impact_brief" not in result
    detail = result["scout_facts_detail"]
    assert "impact_brief" not in detail
    assert detail["impact_seed"]["candidate_files"]  # 种子仍产出


@pytest.mark.asyncio()
async def test_code_backend_seed_failure_degrades(monkeypatch, tmp_path):
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable(monkeypatch, client, plan_scout_enabled=True)

    def boom(*args, **kwargs):
        raise RuntimeError("seed down")

    monkeypatch.setattr(plan_preflight, "build_impact_seed", boom)

    async def fake_scout(
        client, goal, max_iterations, emit=None, session_id=None, system_prompt=None
    ):
        assert "仓库基础事实" not in goal
        return _SCOUT_WITH_BRIEF

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout)

    result = await plan_preflight.run_plan_preflight(_CODE_GOAL, emit=None)

    assert result is not None
    assert result["impact_brief"]["change_layer"] == ["commit-effect"]
    detail = result["scout_facts_detail"]
    assert "impact_seed" not in detail
    assert "impact_brief" in detail


@pytest.mark.asyncio()
async def test_code_backend_brief_parse_failure_fail_open(monkeypatch, tmp_path):
    root = _seed_repo(tmp_path)
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable(monkeypatch, client, plan_scout_enabled=True)
    monkeypatch.setattr(
        plan_preflight, "_resolve_preflight_workspace", lambda session_id: root
    )

    def boom(raw):
        raise RuntimeError("parse down")

    monkeypatch.setattr(plan_preflight, "parse_impact_brief", boom)

    async def fake_scout(
        client, goal, max_iterations, emit=None, session_id=None, system_prompt=None
    ):
        return _SCOUT_WITH_BRIEF

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout)

    result = await plan_preflight.run_plan_preflight(_CODE_GOAL, emit=None)

    assert result is not None
    assert "scout_facts" in result
    assert "impact_brief" not in result
    assert "impact_seed" in result["scout_facts_detail"]


@pytest.mark.asyncio()
async def test_detail_builder_parses_brief_once_per_run(monkeypatch, tmp_path):
    root = _seed_repo(tmp_path)
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable(monkeypatch, client, plan_scout_enabled=True)
    monkeypatch.setattr(
        plan_preflight, "_resolve_preflight_workspace", lambda session_id: root
    )
    calls = {"n": 0}
    real_parse = plan_preflight.parse_impact_brief

    def counting_parse(raw):
        calls["n"] += 1
        return real_parse(raw)

    monkeypatch.setattr(plan_preflight, "parse_impact_brief", counting_parse)

    async def fake_scout(
        client, goal, max_iterations, emit=None, session_id=None, system_prompt=None
    ):
        return _SCOUT_WITH_BRIEF

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout)

    result = await plan_preflight.run_plan_preflight(_CODE_GOAL, emit=None)

    assert result is not None
    assert calls["n"] == 1
    assert result["impact_brief"]["change_layer"] == ["commit-effect"]


def test_planner_ignores_impact_brief_context_key():
    from backend.orchestration.planner import Planner
    from backend.orchestration.task_registry import TaskRegistry
    from backend.orchestration.team_registry import TeamRegistry

    planner = Planner(
        task_registry=TaskRegistry(),
        team_registry=TeamRegistry(),
        llm_client=None,
        auto_configure=False,
    )
    prompt = planner._build_decomposition_prompt(
        "目标",
        {
            "scout_facts": "## 影响简报\n- 不变量: X 不变\n",
            "impact_brief": {"invariants": ["X 不变"]},
        },
    )
    assert "- 不变量: X 不变" in prompt  # 原文经 scout_facts 进入
    assert "其他上下文" not in prompt
    assert "impact_brief" not in prompt
