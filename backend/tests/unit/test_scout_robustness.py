"""侦察稳健性单测（2026-12-18）：模型路由 / 缓存隐私 scope / 零事实回退 / 未检查负证据。"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from backend.orchestration import llm_factory, plan_preflight
from backend.orchestration.orch_settings import OrchSettings
from backend.orchestration.research_router import SCOUT_STRUCTURED_OUTPUT_TEMPLATE
from backend.orchestration.scout_cache import ScoutCacheService, compute_cache_key
from backend.orchestration.scout_facts import (
    build_client_meta_json,
    parse_scout_facts,
    parse_structured_scout,
    to_detail,
)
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


def _settings(**overrides) -> OrchSettings:
    settings = OrchSettings()
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


_COMPLEXITY_MEDIUM = json.dumps(
    {"complexity": "medium", "research_needed": False, "reasoning": "test"}
)
_NO_CLARIFY = json.dumps({"need_clarify": False, "questions": []})


def _enable_preflight(monkeypatch, client, factory_calls=None, **settings_overrides):
    monkeypatch.setenv("SAGE_ORCH_PLAN_PREFLIGHT", "1")
    monkeypatch.setattr(
        plan_preflight,
        "load_orch_settings",
        lambda: _settings(**settings_overrides),
    )
    monkeypatch.setattr(llm_factory, "build_llm_client_from_settings", lambda: client)

    def fake_build_utility(task_type=None, required_capabilities=None):
        if factory_calls is not None:
            factory_calls.append((task_type, required_capabilities))
        return client

    monkeypatch.setattr(llm_factory, "build_utility_llm_client", fake_build_utility)
    monkeypatch.setattr(plan_preflight, "get_question_gate", lambda: UserQuestionGate())
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: None)


def _init_db(tmp_path, monkeypatch) -> None:
    from backend.data import database as db_mod

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


# ---------------------------------------------------------------------------
# 缓存键隐私 scope
# ---------------------------------------------------------------------------


class TestCacheKeyScope:
    def test_scope_changes_key_and_empty_scope_keeps_legacy_key(self) -> None:
        import hashlib

        legacy = hashlib.sha256(b"goal\x00fp").hexdigest()
        assert compute_cache_key("Goal", "fp") == legacy
        assert compute_cache_key("Goal", "fp", "") == legacy
        assert compute_cache_key("Goal", "fp", "sess-a") != compute_cache_key(
            "Goal", "fp", "sess-b"
        )
        assert compute_cache_key("Goal", "fp", "sess-a") != legacy

    def test_service_isolates_scope(self, tmp_path, monkeypatch) -> None:
        _init_db(tmp_path, monkeypatch)
        service = ScoutCacheService(ttl_hours=1.0)

        service.put("goal-x", "sess-A", {"facts": "A"}, fingerprint="fp")

        assert service.get("goal-x", fingerprint="fp", scope="sess-A") == {"facts": "A"}
        # 其它会话 / 缺省空 scope 均不命中（不串个性化记忆）。
        assert service.get("goal-x", fingerprint="fp", scope="sess-B") is None
        assert service.get("goal-x", fingerprint="fp") is None


@pytest.mark.asyncio()
async def test_scout_cache_wiring_passes_session_scope(monkeypatch):
    cache = MagicMock()
    cache.get.return_value = None
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: cache)

    async def fake_agent(*args, **kwargs):
        return "1. 侦察事实"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)

    async def _emit(event):
        return None

    result = await plan_preflight._scout(
        object(), "目标", _emit, [], session_id="sess-A"
    )
    assert result == "1. 侦察事实"
    assert cache.get.call_args.kwargs["scope"] == "sess-A"
    assert cache.put.call_args.kwargs["scope"] == "sess-A"


@pytest.mark.asyncio()
async def test_scout_cache_wiring_uses_global_scope_without_session(monkeypatch):
    cache = MagicMock()
    cache.get.return_value = None
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: cache)

    async def fake_agent(*args, **kwargs):
        return "1. 事实"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)

    async def _emit(event):
        return None

    await plan_preflight._scout(object(), "目标", _emit, [], session_id=None)
    assert cache.get.call_args.kwargs["scope"] == "global"
    assert cache.put.call_args.kwargs["scope"] == "global"


# ---------------------------------------------------------------------------
# scout 模型路由
# ---------------------------------------------------------------------------


class TestScoutRouting:
    def test_apply_auto_routing_overlay_forwards_required_capabilities(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(llm_factory, "load_routing_config", lambda: ("auto", 16000))
        monkeypatch.setattr(
            llm_factory, "resolve_chat_model", lambda *args, **kwargs: None
        )
        seen: dict = {}

        def fake_route(**kwargs):
            seen.update(kwargs)
            return "routed-model"

        monkeypatch.setattr(llm_factory, "resolve_routed_chat_model", fake_route)
        cfg = {"model": "global-model", "endpoint_id": "ep-1"}

        out = llm_factory.apply_auto_routing_overlay(
            cfg, task_type="analysis", required_capabilities=["tool_use"]
        )
        assert out["model"] == "routed-model"
        assert seen["task_type"] == "analysis"
        assert seen["required_capabilities"] == ["tool_use"]
        assert seen["endpoint_id"] == "ep-1"

    def test_apply_auto_routing_overlay_fail_safe_when_no_capable_model(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(llm_factory, "load_routing_config", lambda: ("auto", 16000))
        monkeypatch.setattr(
            llm_factory, "resolve_chat_model", lambda *args, **kwargs: None
        )
        monkeypatch.setattr(
            llm_factory, "resolve_routed_chat_model", lambda **kwargs: None
        )
        cfg = {"model": "global-model", "endpoint_id": "ep-1"}
        out = llm_factory.apply_auto_routing_overlay(
            cfg, task_type="analysis", required_capabilities=["tool_use"]
        )
        assert out is cfg

    def test_build_utility_llm_client_forwards_required_capabilities(
        self, monkeypatch
    ) -> None:
        seen: dict = {}
        monkeypatch.setattr(
            llm_factory, "load_llm_config_from_settings", lambda: {"model": "m"}
        )

        def spy_overlay(cfg, task_type=None, required_capabilities=None, **_kw):
            seen["task_type"] = task_type
            seen["required_capabilities"] = required_capabilities
            return cfg

        monkeypatch.setattr(llm_factory, "apply_auto_routing_overlay", spy_overlay)
        import backend.core.legacy.llm_client as legacy

        monkeypatch.setattr(legacy, "LLMConfig", dict)
        monkeypatch.setattr(legacy, "LLMClient", lambda cfg: cfg)

        client = llm_factory.build_utility_llm_client(
            task_type="analysis", required_capabilities=["tool_use"]
        )
        assert client is not None
        assert seen == {"task_type": "analysis", "required_capabilities": ["tool_use"]}


@pytest.mark.asyncio()
async def test_preflight_scout_client_requests_analysis_tool_use_routing(monkeypatch):
    calls: list = []
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable_preflight(monkeypatch, client, calls, plan_scout_enabled=True)

    async def fake_agent(*args, **kwargs):
        return "## 关键事实\n- 侦察事实内容足够长（来源：x）\n"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)
    result = await plan_preflight.run_plan_preflight("帮我总结这个项目的整体架构", emit=None)
    assert result is not None
    assert ("planning", None) in calls
    scout_calls = [c for c in calls if c[0] == "analysis"]
    assert scout_calls
    assert scout_calls[0][1] == ["tool_use"]


# ---------------------------------------------------------------------------
# code 零事实回退 explore
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_code_backend_zero_facts_falls_back_to_explore_scout(monkeypatch):
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable_preflight(monkeypatch, client, None, plan_scout_enabled=True)
    monkeypatch.setattr(plan_preflight, "build_impact_seed", lambda *a, **k: None)

    prompts: list = []

    async def fake_agent(
        llm_client,
        goal,
        max_iterations=None,
        emit=None,
        session_id=None,
        system_prompt=None,
    ):
        prompts.append(system_prompt)
        if len(prompts) == 1:
            return ""
        return "## 关键事实\n- 回退侦察事实内容足够长（来源：x）\n"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)
    result = await plan_preflight.run_plan_preflight(
        "重构 parse_config() 的超时处理", emit=None
    )
    assert result is not None
    # 首次为 code 专属侦察 prompt，回退为通用 explore（默认人设 → None）。
    assert len(prompts) == 2
    assert prompts[0] is not None
    assert "代码侦察员" in prompts[0]
    assert prompts[1] is None
    assert "回退侦察事实" in result.get("scout_facts", "")


@pytest.mark.asyncio()
async def test_web_backend_zero_facts_does_not_explore_fallback(monkeypatch):
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable_preflight(monkeypatch, client, None, plan_scout_enabled=True)

    calls = {"n": 0}

    async def fake_agent(*args, **kwargs):
        calls["n"] += 1
        return ""

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)
    result = await plan_preflight.run_plan_preflight("帮我总结这个项目的整体架构", emit=None)
    # web 后端零事实只走既有 deep 升级判断（medium 不升级），不做 explore 回退。
    assert calls["n"] == 1
    assert result is None or "scout_facts" not in (result or {})


@pytest.mark.asyncio()
async def test_code_zero_facts_timeout_skips_explore_fallback(monkeypatch):
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable_preflight(monkeypatch, client, None, plan_scout_enabled=True)
    monkeypatch.setattr(plan_preflight, "build_impact_seed", lambda *a, **k: None)

    calls = {"n": 0}

    async def fake_agent(*args, **kwargs):
        calls["n"] += 1
        raise TimeoutError()

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)
    result = await plan_preflight.run_plan_preflight(
        "重构 parse_config() 的超时处理", emit=None
    )
    # 超时不触发第二次 explore 回退（避免阻塞翻倍）。
    assert calls["n"] == 1
    assert result is None or "scout_facts" not in (result or {})


@pytest.mark.asyncio()
async def test_code_zero_positive_facts_but_unchecked_only_triggers_fallback(
    monkeypatch,
):
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable_preflight(monkeypatch, client, None, plan_scout_enabled=True)
    monkeypatch.setattr(plan_preflight, "build_impact_seed", lambda *a, **k: None)

    results = [
        "## 未检查\n- 未覆盖内容足够长\n",
        "## 关键事实\n- 回退正事实内容足够长（来源：x）\n",
    ]
    calls = {"n": 0}

    async def fake_agent(*args, **kwargs):
        calls["n"] += 1
        return results[min(calls["n"] - 1, len(results) - 1)]

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)
    result = await plan_preflight.run_plan_preflight(
        "重构 parse_config() 的超时处理", emit=None
    )
    assert calls["n"] == 2
    assert result is not None
    assert "回退正事实" in result.get("scout_facts", "")


@pytest.mark.asyncio()
async def test_explore_fallback_does_not_touch_scout_cache(monkeypatch):
    from unittest.mock import MagicMock

    cache = MagicMock()
    cache.get.return_value = None
    client = FakeLLM(_COMPLEXITY_MEDIUM, _NO_CLARIFY)
    _enable_preflight(monkeypatch, client, None, plan_scout_enabled=True)
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: cache)
    monkeypatch.setattr(plan_preflight, "build_impact_seed", lambda *a, **k: None)

    calls = {"n": 0}

    async def fake_agent(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return ""
        return "## 关键事实\n- 回退正事实内容足够长（来源：x）\n"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_agent)
    await plan_preflight.run_plan_preflight("重构 parse_config() 的超时处理", emit=None)
    assert calls["n"] == 2
    # 首次 code 尝试读缓存（miss、空结果不写）；explore 回退不读写缓存。
    assert cache.get.call_count == 1
    assert cache.put.call_count == 0


# ---------------------------------------------------------------------------
# 未检查负证据（UNKNOWN_NOT_CHECKED）
# ---------------------------------------------------------------------------


class TestUncheckedNegativeEvidence:
    def test_template_includes_unchecked_section(self) -> None:
        assert "## 未检查" in SCOUT_STRUCTURED_OUTPUT_TEMPLATE

    def test_unchecked_section_parsed_separately(self) -> None:
        raw = (
            "## 关键事实\n"
            "- 甲方事实内容足够长（来源：a）\n"
            "\n"
            "## 未检查\n"
            "- 未能核实缓存 TTL 的实际取值（来源：未覆盖）\n"
            "- 未检查：第三方接口超时行为\n"
        )
        out = parse_structured_scout(raw)
        assert out is not None
        assert [s["title"] for s in out["sections"]] == ["关键事实"]
        assert [f["text"] for f in out["facts"]] == ["甲方事实内容足够长"]
        assert out["unchecked"] == [
            {"text": "未能核实缓存 TTL 的实际取值", "source": "未覆盖"},
            {"text": "未检查：第三方接口超时行为", "source": ""},
        ]

    def test_unchecked_aliases_and_impact_brief_coexist(self) -> None:
        raw = (
            "## 关键事实\n"
            "- 甲方事实内容足够长（来源：a）\n"
            "## 未检查范围：\n"
            "- 未覆盖范围内容足够长\n"
            "## 影响简报\n"
            "- 不变量: A 不变\n"
        )
        out = parse_structured_scout(raw)
        assert out is not None
        assert "未检查范围" not in [s["title"] for s in out["sections"]]
        assert [u["text"] for u in out["unchecked"]] == ["未覆盖范围内容足够长"]
        assert all("A 不变" not in f["text"] for f in out["facts"])

        raw_alias = "## 关键事实\n- 甲方事实内容足够长\n## 未覆盖\n- 别名未覆盖内容足够长\n"
        out_alias = parse_structured_scout(raw_alias)
        assert out_alias is not None
        assert [u["text"] for u in out_alias["unchecked"]] == ["别名未覆盖内容足够长"]

    def test_unchecked_only_output_returns_empty_facts_with_unchecked(self) -> None:
        raw = "## 未检查\n- 全部未检查范围内容足够长\n"
        out = parse_structured_scout(raw)
        assert out == {
            "sections": [],
            "facts": [],
            "truncated": False,
            "unchecked": [{"text": "全部未检查范围内容足够长", "source": ""}],
        }
        assert parse_scout_facts(raw) == []
        detail = to_detail(raw)
        assert detail["facts"] == []
        assert detail["fact_count"] == 0
        assert detail["unchecked"] == [{"text": "全部未检查范围内容足够长", "source": ""}]

    def test_to_detail_omits_unchecked_key_when_absent(self) -> None:
        detail = to_detail("## 关键事实\n- 甲方事实内容足够长\n")
        assert "unchecked" not in detail

    def test_empty_unchecked_section_returns_empty_structure_without_leak(self) -> None:
        # 空的 `## 未检查` 标题不应回退 bullet 解析泄漏成正向事实。
        out = parse_structured_scout("## 未检查\n")
        assert out == {"sections": [], "facts": [], "truncated": False}
        detail = to_detail("## 未检查\n")
        assert detail["facts"] == []
        assert "unchecked" not in detail

    def test_nested_unchecked_inside_impact_brief_is_skipped(self) -> None:
        raw = (
            "## 关键事实\n"
            "- 甲方事实内容足够长（来源：a）\n"
            "## 影响简报\n"
            "- 不变量: A 不变\n"
            "### 未检查\n"
            "- 简报内子标题不应成为负证据\n"
            "## 未检查\n"
            "- 顶层未检查内容足够长\n"
        )
        out = parse_structured_scout(raw)
        assert out is not None
        assert [u["text"] for u in out["unchecked"]] == ["顶层未检查内容足够长"]

    def test_unchecked_dedup_and_cap(self) -> None:
        lines = ["- 未检查内容足够长"] * 3 + [
            f"- 未检查条目{i}内容足够长" for i in range(20)
        ]
        raw = "## 未检查\n" + "\n".join(lines) + "\n"
        out = parse_structured_scout(raw)
        assert out is not None
        unchecked = out["unchecked"]
        assert len(unchecked) == 12
        texts = [u["text"] for u in unchecked]
        assert texts.count("未检查内容足够长") == 1

    def test_build_client_meta_json_allows_unchecked_only_detail(self) -> None:
        meta = build_client_meta_json(
            {
                "facts": [],
                "fact_count": 0,
                "unchecked": [{"text": "未检查内容足够长", "source": ""}],
            }
        )
        assert meta is not None
        payload = json.loads(meta)
        assert payload["scout_facts"]["unchecked"][0]["text"] == "未检查内容足够长"
