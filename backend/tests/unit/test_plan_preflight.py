"""plan_preflight 单测 —— 编排拆解前的澄清门 + 侦察先行（2026-09-19）。

覆盖契约面：
- 总闸/旋钮关闭、无 LLM、gate 缺失、畸形 LLM 输出 → 一律降级为 None；
- 澄清闭环：need_clarify → ask_user_question 事件 → gate 应答 → 结论注入；
- 澄清超时 → 写"按合理默认执行"假设（fail-open，不阻塞）；
- 侦察：事实截断 + 超时跳过 + _run_scout_agent 的 done 提取与工作区清理。
"""

from __future__ import annotations

import asyncio
import json
from typing import List
from unittest.mock import MagicMock

import pytest

from backend.orchestration import plan_preflight
from backend.orchestration.orch_settings import OrchSettings
from backend.services.question_gate import UserQuestionGate

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class FakeLLM:
    """按序返回 canned 响应的 LLM client 桩。"""

    def __init__(self, *responses: str):
        self._responses = list(responses)
        self.prompts: List[str] = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self._responses:
            raise AssertionError("FakeLLM 收到超出预期的调用")
        return self._responses.pop(0)


def _default_settings(**overrides) -> OrchSettings:
    settings = OrchSettings()
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


def _enable(monkeypatch, client=None, **settings_overrides) -> None:
    """开启 preflight 的公共样板：env 总闸 + 隔离 settings/LLM 工厂读取。

    ``client`` 非 None 时 patch ``build_llm_client_from_settings``（探活）
    与 ``build_utility_llm_client``（拆分后的 clarify/scout 客户端）均返回它
    （``run_plan_preflight`` 内部经工厂自建 client，测试注入桩）。
    """
    monkeypatch.setenv("SAGE_ORCH_PLAN_PREFLIGHT", "1")
    monkeypatch.setattr(
        plan_preflight, "load_orch_settings", lambda: _default_settings(**settings_overrides)
    )
    if client is not None:
        from backend.orchestration import llm_factory

        monkeypatch.setattr(llm_factory, "build_llm_client_from_settings", lambda: client)
        monkeypatch.setattr(
            llm_factory, "build_utility_llm_client", lambda task_type=None, required_capabilities=None: client
        )


async def _collect_emit(events: list) -> None:
    async def _emit(event) -> None:
        events.append(event)

    return _emit


# ---------------------------------------------------------------------------
# 降级纪律
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_master_switch_off_returns_none_without_llm_call(monkeypatch):
    """总闸关闭（tests conftest 默认态）→ 直接 None，零副作用。"""
    monkeypatch.delenv("SAGE_ORCH_PLAN_PREFLIGHT", raising=False)
    monkeypatch.setenv("SAGE_ORCH_PLAN_PREFLIGHT", "0")
    events: list = []
    result = await plan_preflight.run_plan_preflight(
        "复杂目标", emit=await _collect_emit(events)
    )
    assert result is None
    assert events == []


@pytest.mark.asyncio()
async def test_no_llm_client_returns_none(monkeypatch):
    """无 LLM 配置 → None（与 Planner 的 single-task 降级同口径）。"""
    _enable(monkeypatch)

    from backend.orchestration import llm_factory

    monkeypatch.setattr(llm_factory, "build_llm_client_from_settings", lambda: None)
    result = await plan_preflight.run_plan_preflight("复杂目标", emit=None)
    assert result is None


@pytest.mark.asyncio()
async def test_settings_knob_off_returns_none(monkeypatch):
    """orch 段 planPreflightEnabled=false → None（env 总闸开也停）。"""
    _enable(monkeypatch, plan_preflight_enabled=False)
    result = await plan_preflight.run_plan_preflight("复杂目标", emit=None)
    assert result is None


@pytest.mark.asyncio()
async def test_blank_message_returns_none(monkeypatch):
    _enable(monkeypatch)
    result = await plan_preflight.run_plan_preflight("   ", emit=None)
    assert result is None


# ---------------------------------------------------------------------------
# 澄清门
# ---------------------------------------------------------------------------


_CLARIFY_JSON = json.dumps(
    {
        "need_clarify": True,
        "questions": [
            {
                "question": "最终交付什么格式？",
                "header": "交付格式",
                "multi_select": False,
                "options": [
                    {"label": "Markdown 文档", "description": None},
                    {"label": "Word 文档", "description": None},
                ],
            }
        ],
    },
    ensure_ascii=False,
)


@pytest.mark.asyncio()
async def test_clarify_full_loop_collects_answer(monkeypatch):
    """need_clarify → ask_user_question 事件 → gate 应答 → 结论注入 context。"""
    # 2026-10-28: FakeLLM 需要提供两个响应（复杂度分类 + 澄清）
    complexity_response = json.dumps(
        {"complexity": "medium", "research_needed": False, "reasoning": "test"}
    )
    client = FakeLLM(complexity_response, _CLARIFY_JSON)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    gate = UserQuestionGate()

    async def _answer_when_pending() -> None:
        for _ in range(500):
            await asyncio.sleep(0.01)
            pending = gate.pending()
            if pending:
                gate.answer(pending[0].request_id, answers=["Markdown 文档"])
                return
        raise AssertionError("澄清提问未出现在 gate 中")

    monkeypatch.setattr(plan_preflight, "get_question_gate", lambda: gate)
    asyncio.get_running_loop().create_task(_answer_when_pending())

    events: list = []
    result = await plan_preflight.run_plan_preflight(
        "整理一份学习资料", emit=await _collect_emit(events)
    )

    assert result is not None
    clarifications = result["clarifications"]
    assert len(clarifications) == 1
    assert "最终交付什么格式" in clarifications[0]
    assert "Markdown 文档" in clarifications[0]

    # 2026-10-28: 新增复杂度分类事件在澄清之前
    # 2026-11-25: 复杂度分类现在还会先发 plan_progress 事件，粗粒度
    # orch_preflight 事件仍在但在其之后；按 phase 定位而非按位置。
    complexity_events = [e for e in events if e.get("phase") == "complexity_classify"]
    assert complexity_events, events
    assert complexity_events[0]["state"] == "orch_preflight"
    # 找到 clarify 事件
    clarify_events = [e for e in events if e.get("phase") == "clarify"]
    assert len(clarify_events) == 1
    ask_events = [e for e in events if e["state"] == "ask_user_question"]
    assert len(ask_events) == 1
    assert ask_events[0]["user_question"]["question"] == "最终交付什么格式？"


@pytest.mark.asyncio()
async def test_clarify_not_needed_skips_questions(monkeypatch):
    client = FakeLLM(
        json.dumps({"complexity": "medium", "research_needed": False, "reasoning": "test"}),
        json.dumps({"need_clarify": False, "questions": []}),
    )
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )

    events: list = []
    result = await plan_preflight.run_plan_preflight(
        "目标明确", emit=await _collect_emit(events)
    )
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    assert result is None or "clarifications" not in result
    assert not [e for e in events if e["state"] == "ask_user_question"]


@pytest.mark.asyncio()
async def test_clarify_malformed_llm_output_degrades(monkeypatch):
    """畸形输出（非 JSON）→ 无提问、无澄清/侦察，绝不抛错。"""
    client = FakeLLM("这不是 JSON，，，")
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    # 但不应包含 clarifications（澄清失败）和 scout_facts（scout 禁用）
    assert result is None or "clarifications" not in result


@pytest.mark.asyncio()
async def test_clarify_llm_failure_degrades(monkeypatch):
    """澄清判定 LLM 调用抛错 → 跳过澄清，不阻塞。"""

    class ExplodingLLM:
        async def complete(self, prompt: str) -> str:
            raise RuntimeError("upstream down")

    client = ExplodingLLM()
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    assert result is None or "clarifications" not in result


@pytest.mark.asyncio()
async def test_clarify_gate_missing_skips(monkeypatch):
    """gate 未装配 → 在 LLM 判定调用之前就跳过（省一次无谓往返），不挂起。"""
    # 2026-10-28: FakeLLM 需要提供复杂度分类响应
    complexity_response = json.dumps(
        {"complexity": "medium", "research_needed": False, "reasoning": "test"}
    )
    client = FakeLLM(complexity_response, _CLARIFY_JSON)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setattr(plan_preflight, "get_question_gate", lambda: None)
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    assert result is None or "clarifications" not in result
    # 2026-10-28: 复杂度分类用了 1 次调用，gate 缺失后澄清不再调用
    assert len(client.prompts) == 1  # 只有复杂度分类调用


@pytest.mark.asyncio()
async def test_clarify_timeout_writes_assumption(monkeypatch):
    """提问超时 → fail-open：注入"按合理默认执行并写明假设"结论。"""
    # 2026-10-28: FakeLLM 需要提供复杂度分类响应
    complexity_response = json.dumps(
        {"complexity": "medium", "research_needed": False, "reasoning": "test"}
    )
    client = FakeLLM(complexity_response, _CLARIFY_JSON)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setenv("SAGE_ORCH_CLARIFY_TIMEOUT", "0.05")
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    assert result is not None
    # 2026-10-28: 确保 clarifications 存在
    assert "clarifications" in result
    assert any("合理默认值" in c for c in result["clarifications"])


@pytest.mark.asyncio()
async def test_clarify_escape_records_skipped_default_hint(monkeypatch):
    """P2-N：用户 Escape 空提交（skipped）不再静默丢弃——写入未答结论。"""
    complexity_response = json.dumps(
        {"complexity": "medium", "research_needed": False, "reasoning": "test"}
    )
    client = FakeLLM(complexity_response, _CLARIFY_JSON)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    gate = UserQuestionGate()

    async def _skip_when_pending() -> None:
        for _ in range(500):
            await asyncio.sleep(0.01)
            pending = gate.pending()
            if pending:
                gate.answer(pending[0].request_id, answers=[])
                return
        raise AssertionError("澄清提问未出现在 gate 中")

    monkeypatch.setattr(plan_preflight, "get_question_gate", lambda: gate)
    asyncio.get_running_loop().create_task(_skip_when_pending())

    result = await plan_preflight.run_plan_preflight("目标", emit=None)

    assert result is not None
    clarifications = result.get("clarifications") or []
    assert any(
        "用户跳过" in c and "合理默认值" in c for c in clarifications
    ), clarifications


@pytest.mark.asyncio()
async def test_clarify_outcome_ingested_as_entries(monkeypatch):
    """P2-N：逐题澄清决策以 ClarifyEntry 形式进入账本入账口。"""
    complexity_response = json.dumps(
        {"complexity": "medium", "research_needed": False, "reasoning": "test"}
    )
    client = FakeLLM(complexity_response, _CLARIFY_JSON)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    gate = UserQuestionGate()

    async def _answer_when_pending() -> None:
        for _ in range(500):
            await asyncio.sleep(0.01)
            pending = gate.pending()
            if pending:
                gate.answer(pending[0].request_id, answers=["Markdown 文档"])
                return
        raise AssertionError("澄清提问未出现在 gate 中")

    monkeypatch.setattr(plan_preflight, "get_question_gate", lambda: gate)
    asyncio.get_running_loop().create_task(_answer_when_pending())

    captured = {}

    def _spy(session_id, entries):
        captured["session_id"] = session_id
        captured["entries"] = list(entries)
        return len(captured["entries"])

    monkeypatch.setattr(plan_preflight, "ingest_clarify_facts", _spy)

    result = await plan_preflight.run_plan_preflight(
        "整理一份学习资料", emit=None, session_id="s-clarify"
    )

    assert result is not None
    entries = captured.get("entries") or []
    assert len(entries) == 1
    assert entries[0].status == "answered"
    assert "最终交付什么格式" in entries[0].question
    assert "Markdown 文档" in entries[0].answer


@pytest.mark.asyncio()
async def test_clarify_invalid_questions_filtered(monkeypatch):
    """options 不合法的问题被过滤（validate_ask_user_args 校验），不炸 UI。"""
    bad_json = json.dumps(
        {
            "need_clarify": True,
            "questions": [
                {"question": "只有一个选项", "options": [{"label": "A"}]},
                {"question": "", "options": [{"label": "A"}, {"label": "B"}]},
            ],
        },
        ensure_ascii=False,
    )
    client = FakeLLM(bad_json)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    assert result is None or "clarifications" not in result


# ---------------------------------------------------------------------------
# 侦察先行
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_scout_facts_injected_and_truncated(monkeypatch):
    """侦察产出注入 context 并截断到 SCOUT_FACTS_MAX_CHARS。"""
    client = FakeLLM(json.dumps({"need_clarify": False, "questions": []}))
    _enable(monkeypatch, client=client, plan_scout_enabled=True)
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )

    async def fake_scout_agent(client, goal, max_iterations, emit=None, session_id=None, system_prompt=None):
        assert "工作区调研任务" in goal  # 侦察目标含用户 message
        return "f" * (plan_preflight.SCOUT_FACTS_MAX_CHARS + 100)

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout_agent)

    result = await plan_preflight.run_plan_preflight("工作区调研任务", emit=None)
    assert result is not None
    assert len(result["scout_facts"]) == plan_preflight.SCOUT_FACTS_MAX_CHARS


@pytest.mark.asyncio()
async def test_scout_disabled_by_settings(monkeypatch):
    client = FakeLLM(json.dumps({"need_clarify": False, "questions": []}))
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )

    async def _fail(*args, **kwargs):
        raise AssertionError("plan_scout_enabled=False 时不应派侦察")

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", _fail)
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    assert result is None or "scout_facts" not in result


@pytest.mark.asyncio()
async def test_scout_timeout_degrades(monkeypatch):
    """侦察墙钟超时 → 跳过事实注入，不阻塞拆解。"""
    client = FakeLLM(json.dumps({"need_clarify": False, "questions": []}))
    _enable(monkeypatch, client=client, plan_scout_enabled=True)
    monkeypatch.setenv("SAGE_ORCH_SCOUT_TIMEOUT", "0.05")
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )

    async def slow_scout(client, goal, max_iterations, emit=None, session_id=None, system_prompt=None):
        await asyncio.sleep(5)
        return "too late"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", slow_scout)
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    assert result is None or "scout_facts" not in result


@pytest.mark.asyncio()
async def test_scout_failure_degrades(monkeypatch):
    client = FakeLLM(json.dumps({"need_clarify": False, "questions": []}))
    _enable(monkeypatch, client=client, plan_scout_enabled=True)
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )

    async def broken_scout(client, goal, max_iterations, emit=None, session_id=None, system_prompt=None):
        raise RuntimeError("scout crashed")

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", broken_scout)
    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    # 2026-10-28: 新增复杂度分类，result 可能包含 complexity 字段
    assert result is None or "scout_facts" not in result


@pytest.mark.asyncio()
async def test_run_scout_agent_extracts_done_and_cleans_workspace(monkeypatch):
    """_run_scout_agent：done 事件取答案；finally 清理只读工作区。"""
    from backend.core.legacy import agent as agent_module

    cleaned: list = []
    monkeypatch.setattr(
        "backend.tools.agent_tool._cleanup_subagent_workspace",
        lambda root: cleaned.append(root),
    )

    class FakeSubagent:
        def __init__(self, *args, **kwargs):
            self.tool_registry = None
            self.llm_client = None
            # _run_scout_agent 会用只读注册表的 owned root 覆盖此值
            self._owned_workspace_root = None
            self.run_loop_kwargs = None

        async def run_loop(self, messages, max_iterations=6, **kwargs):
            self.run_loop_kwargs = {"max_iterations": max_iterations}
            assert messages[0]["role"] == "system"
            assert "侦察" in messages[0]["content"]

            class _Ev:
                state = "done"
                content = "关键事实清单"

            yield _Ev()

    monkeypatch.setattr(agent_module, "SageAgent", FakeSubagent)

    answer = await plan_preflight._run_scout_agent(object(), "目标")
    assert answer == "关键事实清单"
    # M5 (2026-12-26): 侦察只读工区改绑会话工作区（不再创建随机空 tmp 目录）——
    # owned root 为 None，cleanup 仍被调用一次（幂等无操作）。
    assert len(cleaned) == 1
    assert cleaned[0] is None


@pytest.mark.asyncio()
async def test_run_scout_agent_uses_iteration_budget(monkeypatch):
    """2026-10-27: maxScoutIterations 透传到 run_loop(max_iterations=...)。"""
    from backend.core.legacy import agent as agent_module

    captured: dict = {}
    monkeypatch.setattr(
        "backend.tools.agent_tool._cleanup_subagent_workspace", lambda root: None
    )

    class FakeSubagent:
        def __init__(self, *args, **kwargs):
            self.tool_registry = None
            self.llm_client = None
            self._owned_workspace_root = None

        async def run_loop(self, messages, max_iterations=6, **kwargs):
            captured["max_iterations"] = max_iterations

            class _Ev:
                state = "done"
                content = "facts"

            yield _Ev()

    monkeypatch.setattr(agent_module, "SageAgent", FakeSubagent)

    answer = await plan_preflight._run_scout_agent(object(), "目标", 9)
    assert answer == "facts"
    assert captured["max_iterations"] == 9


@pytest.mark.asyncio()
async def test_max_scout_iterations_from_settings_flows_to_scout(monkeypatch):
    """2026-10-27: 设置页 maxScoutIterations 经 run_plan_preflight 传给 _scout。"""
    client = FakeLLM(json.dumps({"need_clarify": False, "questions": []}))
    _enable(
        monkeypatch,
        client=client,
        plan_scout_enabled=True,
        max_scout_iterations=9,
    )
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )

    captured: dict = {}

    async def fake_scout(
        client, message, emit, clarifications, max_iterations=4, fallback_client=None,
        session_id=None, system_prompt=None,
    ):
        captured["max_iterations"] = max_iterations
        return "facts"

    monkeypatch.setattr(plan_preflight, "_scout", fake_scout)

    result = await plan_preflight.run_plan_preflight("目标", emit=None)
    assert captured["max_iterations"] == 9
    # 2026-10-28: result 现在包含 complexity 字段
    assert "scout_facts" in result
    assert result["scout_facts"] == "facts"
    assert "complexity" in result


# ---------------------------------------------------------------------------
# Planner prompt 渲染（plan_preflight 注入的具名 context）
# ---------------------------------------------------------------------------


def _bare_planner():
    from backend.orchestration.planner import Planner

    return Planner(
        task_registry=MagicMock(),
        team_registry=MagicMock(),
        llm_client=None,
        auto_configure=False,
    )


def test_decomposition_prompt_renders_preflight_sections():
    prompt = _bare_planner()._build_decomposition_prompt(
        "整理学习资料",
        {
            "clarifications": ["问: 交付格式？\n用户已回答:\n- Markdown 文档"],
            "scout_facts": "1. 工作区含 backend/ 目录",
            "custom": {"k": 1},
        },
    )
    assert "侦察发现" in prompt
    assert "1. 工作区含 backend/ 目录" in prompt
    assert "用户澄清结论" in prompt
    assert "Markdown 文档" in prompt
    assert "必须遵守" in prompt  # 拆解约束提示
    assert "其他上下文" in prompt  # 其余键维持 JSON dump
    assert '"k": 1' in prompt


def test_decomposition_prompt_without_preflight_context():
    prompt = _bare_planner()._build_decomposition_prompt("目标", None)
    assert "Context:\nNone" in prompt
    assert "侦察发现" not in prompt
    assert "用户澄清结论" not in prompt


# ---------------------------------------------------------------------------
# scout_deep 复杂任务路径（Phase 2: 2026-10-28）
# ---------------------------------------------------------------------------


_COMPLEX_RESPONSE = json.dumps(
    {"complexity": "complex", "research_needed": True, "reasoning": "需要深度调研"}
)
_NO_CLARIFY_JSON = json.dumps({"need_clarify": False, "questions": []})


@pytest.mark.asyncio()
async def test_complex_empty_scout_deep_falls_back_to_scout_lite(monkeypatch):
    """scout_deep 空报告（confidence=0）→ 不推 research_complete，回落 scout_lite。

    code review HIGH: 无搜索 key 时 scout_deep 恒返回空报告，此前仍会推
    research_complete 让前端弹空卡片；修复后应静默回落轻量侦察。
    """
    from backend.orchestration import scout_deep
    from backend.orchestration.research_report import ResearchReport

    client = FakeLLM(_COMPLEX_RESPONSE, _NO_CLARIFY_JSON)
    _enable(monkeypatch, client=client)
    monkeypatch.setattr(
        plan_preflight, "_resolve_preflight_workspace", lambda _sid: MagicMock()
    )

    async def _empty_research(**_kwargs):
        return ResearchReport(topic="调研认证系统的文献", confidence=0, estimated_effort="中")

    monkeypatch.setattr(scout_deep, "research", _empty_research)
    scout_calls = {"n": 0}

    async def _fake_scout_agent(_client, _goal, max_iterations=4, emit=None, session_id=None, system_prompt=None):
        scout_calls["n"] += 1
        return "1. 工作区含 backend/auth 目录"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", _fake_scout_agent)

    events: list = []
    result = await plan_preflight.run_plan_preflight(
        "调研认证系统的相关文献", emit=await _collect_emit(events), session_id="s1"
    )

    assert result is not None
    assert "research_report" not in result
    assert result.get("scout_facts") == "1. 工作区含 backend/auth 目录"
    assert scout_calls["n"] == 1
    assert not any(e.get("state") == "research_complete" for e in events)


@pytest.mark.asyncio()
async def test_complex_nonempty_scout_deep_emits_research_complete(monkeypatch):
    """scout_deep 有结果 → 推 research_complete 且不跑 scout_lite。"""
    from backend.orchestration import scout_deep
    from backend.orchestration.research_report import ResearchFinding, ResearchReport

    client = FakeLLM(_COMPLEX_RESPONSE, _NO_CLARIFY_JSON)
    _enable(monkeypatch, client=client)
    monkeypatch.setattr(
        plan_preflight, "_resolve_preflight_workspace", lambda _sid: MagicMock()
    )

    report = ResearchReport(
        topic="调研认证系统的文献",
        findings=[
            ResearchFinding(title="OAuth2 最佳实践", summary="用 PKCE", relevance="high")
        ],
        confidence=0.8,
        estimated_effort="中",
    )

    async def _ok_research(**_kwargs):
        return report

    monkeypatch.setattr(scout_deep, "research", _ok_research)

    async def _fail_scout_agent(*_args, **_kwargs):
        raise AssertionError("scout_lite 不应在 scout_deep 有结果时运行")

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", _fail_scout_agent)

    events: list = []
    result = await plan_preflight.run_plan_preflight(
        "调研认证系统的相关文献", emit=await _collect_emit(events), session_id="s1"
    )

    assert result is not None
    assert result["research_report"]["confidence"] == 0.8
    assert "OAuth2" in result["scout_facts"]
    research_events = [e for e in events if e.get("state") == "research_complete"]
    assert research_events, "expected research_complete event"
    evt = research_events[0]
    assert "facts" in evt
    assert isinstance(evt["facts"], list)
    assert len(evt["facts"]) == 1
    fact = evt["facts"][0]
    assert fact["title"] == "OAuth2 最佳实践"
    assert fact["summary"] == "用 PKCE"
    assert fact["relevance"] == "high"
    assert fact["sources"] == []


# ---------------------------------------------------------------------------
# 双键 emit（前端读 preflight_phase，后端原仅发 phase —— 修双键）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_preflight_events_emit_both_phase_keys(monkeypatch):
    """每个 orch_preflight 事件必须同时含 phase 和 preflight_phase，值相同。

    走复杂任务路径（complexity=complex + scout_deep 空报告回落 scout_lite），
    使四个 emit 点（complexity_classify / clarify / scout_deep / scout）全部触发，
    从而覆盖全部双键修复位点。
    """
    from backend.orchestration import scout_deep
    from backend.orchestration.research_report import ResearchReport

    client = FakeLLM(_COMPLEX_RESPONSE, _NO_CLARIFY_JSON)
    _enable(monkeypatch, client=client)
    monkeypatch.setattr(
        plan_preflight, "_resolve_preflight_workspace", lambda _sid: MagicMock()
    )
    monkeypatch.setattr(
        plan_preflight, "get_question_gate", lambda: UserQuestionGate()
    )

    async def _empty_research(**_kwargs):
        return ResearchReport(topic="调研认证系统的文献", confidence=0, estimated_effort="中")

    monkeypatch.setattr(scout_deep, "research", _empty_research)

    async def _fake_scout_agent(_client, _goal, max_iterations=4, session_id=None, system_prompt=None):
        return "1. 工作区含 backend/auth 目录"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", _fake_scout_agent)

    events: list = []
    await plan_preflight.run_plan_preflight(
        "调研认证系统的相关文献", emit=await _collect_emit(events), session_id="s1"
    )

    orch_events = [e for e in events if e.get("state") == "orch_preflight"]
    assert orch_events, "expected at least one orch_preflight event"
    for evt in orch_events:
        assert "phase" in evt, f"missing 'phase' key in {evt}"
        assert "preflight_phase" in evt, f"missing 'preflight_phase' key in {evt}"
        assert evt["phase"] == evt["preflight_phase"]

    # 四个 emit 点全部覆盖，确保修复无遗漏位点
    phases = {evt["phase"] for evt in orch_events}
    assert {"complexity_classify", "clarify", "scout_deep", "scout"} <= phases, phases


# ---------------------------------------------------------------------------
# Planner prompt — session_references 渲染（Task 6: 2026-12-02）
# ---------------------------------------------------------------------------


def test_build_decomposition_prompt_includes_session_references():
    """当 context 含非空 session_references 时，prompt 中出现「相关历史会话」段。"""
    refs = [
        {"session_id": "s1", "title": "编排优化", "created_at": "2026-12-01T00:00:00Z",
         "score": 1.5, "snippet": "编排优化"},
    ]
    prompt = _bare_planner()._build_decomposition_prompt(
        "优化编排",
        context={"session_references": refs},
    )
    assert "相关历史会话" in prompt
    assert "编排优化" in prompt
    assert "s1" in prompt


def test_build_decomposition_prompt_omits_section_when_empty():
    """session_references 为空列表时，不渲染该段。"""
    prompt = _bare_planner()._build_decomposition_prompt(
        "新任务",
        context={"session_references": []},
    )
    assert "相关历史会话" not in prompt
