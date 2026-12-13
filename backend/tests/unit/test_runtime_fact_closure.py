"""C2/C6（2026-12-05）：运行期事实回写与 scout 文本事实入账。

覆盖：
- ``load_fact_context`` 合并 run/session scope（run 优先 + 去重 + 隔离）；
- ``ingest_runtime_tool_facts`` 从工具 JSON 结果入账 run scope（0.8）；
- ``ingest_scout_text_facts`` 从自由文本入账（0.6，最多 10 条，拆不出跳过）；
- ``SubagentEventSink`` 工具结果触发 run 级事实回写。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.data import database as db_mod
from backend.data.fact_ledger_repository import FactLedgerRepository
from backend.orchestration import fact_context, scout_fact_pipeline
from backend.orchestration.fact_ledger import NormalizedFact, make_fact


def _init_db(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "facts.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


def _enabled_loader():
    return SimpleNamespace(fact_ledger_enabled=True)


def _record(scope: str, subject: str, predicate: str, value: str, confidence: float):
    repo = FactLedgerRepository()
    repo.record(
        candidate=make_fact(
            scope=scope,
            normalized=NormalizedFact(subject=subject, predicate=predicate, value=value),
            fact_id=f"fact-{scope}-{subject}-{predicate}",
            confidence=confidence,
            now_ms=1,
        )
    )


class TestFactContextRunScope:
    def test_merges_run_first_and_dedupes(self, tmp_path, monkeypatch):
        _init_db(tmp_path, monkeypatch)
        _record("run-1", "app", "uses", "run-value", 0.8)
        _record("s-1", "app", "uses", "session-value", 0.6)
        _record("s-1", "db", "is", "sqlite", 1.0)

        out = fact_context.load_fact_context("s-1", run_id="run-1")

        assert "run-value" in out
        assert "session-value" not in out  # 同 (subject, predicate) run 优先
        assert "sqlite" in out

    def test_other_run_is_isolated(self, tmp_path, monkeypatch):
        _init_db(tmp_path, monkeypatch)
        _record("run-2", "secret", "is", "other-run", 0.8)

        out = fact_context.load_fact_context("s-1", run_id="run-1")

        assert "other-run" not in out


class TestRuntimeToolFacts:
    def test_ingests_run_scoped_facts_with_high_confidence(self, tmp_path, monkeypatch):
        _init_db(tmp_path, monkeypatch)
        content = (
            '{"title": "Sage", "url": "https://example.com/sage",'
            ' "snippet": "agent desktop app"}'
        )

        scout_fact_pipeline.ingest_runtime_tool_facts(
            "run-1", "web_search", content, settings_loader=_enabled_loader
        )

        facts, _ = FactLedgerRepository().list_facts(scope="run-1", limit=10)
        assert facts
        assert all(f.confidence == pytest.approx(0.8) for f in facts)
        assert all(f.source == "web_search" for f in facts)

    def test_disabled_or_empty_is_noop(self, tmp_path, monkeypatch):
        _init_db(tmp_path, monkeypatch)

        scout_fact_pipeline.ingest_runtime_tool_facts(
            None, "web_search", "{}", settings_loader=_enabled_loader
        )
        scout_fact_pipeline.ingest_runtime_tool_facts(
            "run-1",
            "web_search",
            "{}",
            settings_loader=lambda: SimpleNamespace(fact_ledger_enabled=False),
        )

        facts, _ = FactLedgerRepository().list_facts(scope="run-1", limit=10)
        assert facts == []


class TestScoutTextFacts:
    def test_ingests_parseable_lines_with_low_confidence(self, tmp_path, monkeypatch):
        _init_db(tmp_path, monkeypatch)
        text = "- Python版本: 3.10\n- 项目使用 FastAPI\n- ？？？\n"

        scout_fact_pipeline.ingest_scout_text_facts(
            "s-1", text, settings_loader=_enabled_loader
        )

        facts, _ = FactLedgerRepository().list_facts(scope="s-1", limit=10)
        assert 1 <= len(facts) <= 2
        assert all(f.confidence == pytest.approx(0.6) for f in facts)
        assert all(f.source == "scout" for f in facts)

    def test_caps_at_limit(self, tmp_path, monkeypatch):
        _init_db(tmp_path, monkeypatch)
        lines = "\n".join(f"- key{i}: value{i}" for i in range(20))

        scout_fact_pipeline.ingest_scout_text_facts(
            "s-1", lines, settings_loader=_enabled_loader
        )

        facts, _ = FactLedgerRepository().list_facts(scope="s-1", limit=50)
        assert len(facts) <= scout_fact_pipeline.SCOUT_TEXT_FACT_LIMIT


@pytest.mark.asyncio()
async def test_subagent_sink_ingests_runtime_facts(tmp_path, monkeypatch):
    _init_db(tmp_path, monkeypatch)
    monkeypatch.setattr(scout_fact_pipeline, "load_orch_settings", _enabled_loader)

    from backend.core.legacy.agent_state import AgentEvent, AgentState
    from backend.orchestration.subagent_events import SubagentEventSink

    sink = SubagentEventSink(
        run_id="run-sink",
        task_id="t1",
        entity_task_id="t1",
        agent_id="researcher",
        goal="g",
        emit_chat=lambda _event: None,
    )
    evt = AgentEvent(
        state=AgentState.OBSERVING,
        iteration=1,
        tool_result=SimpleNamespace(
            tool_call_id="tc-1",
            content='{"title": "T", "url": "https://example.com/x", "snippet": "S"}',
            is_error=False,
        ),
    )
    # 先发 tool_call 让 sink 记录在飞工具名（事实提取器按工具名白名单筛选）。
    call_evt = AgentEvent(
        state=AgentState.ACTING,
        iteration=1,
        tool_call=SimpleNamespace(
            id="tc-1", name="web_search", arguments={"query": "x"}
        ),
    )

    await sink(call_evt)  # type: ignore[arg-type]
    await sink(evt)  # type: ignore[arg-type]

    facts, _ = FactLedgerRepository().list_facts(scope="run-sink", limit=10)
    assert facts
