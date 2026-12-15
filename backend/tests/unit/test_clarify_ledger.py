"""P2-N：澄清决策账本（clarify_ledger）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.orchestration import clarify_ledger as cl, fact_ledger as fl

pytestmark = pytest.mark.unit


def _entries():
    return (
        cl.ClarifyEntry(
            question="交付什么格式？",
            status=cl.STATUS_ANSWERED,
            answer="用户已回答:\n- Markdown 文档",
        ),
        cl.ClarifyEntry(question="范围包含附录吗？", status=cl.STATUS_SKIPPED),
        cl.ClarifyEntry(question="目标读者是谁？", status=cl.STATUS_UNANSWERED),
    )


def test_format_conclusions_three_statuses():
    lines = cl.format_conclusions(_entries())
    assert len(lines) == 3
    assert lines[0].startswith("问: 交付什么格式？")
    assert "Markdown 文档" in lines[0]
    assert "用户跳过" in lines[1]
    assert "范围包含附录吗？" in lines[1]
    assert "合理默认值" in lines[1]
    assert "超时" in lines[2]
    assert "合理默认值" in lines[2]


def test_outcome_len_bool_and_conclusions():
    assert not cl.ClarifyOutcome()
    assert len(cl.ClarifyOutcome(_entries())) == 3
    assert bool(cl.ClarifyOutcome(_entries()))
    assert cl.ClarifyOutcome(_entries()).conclusions == cl.format_conclusions(
        _entries()
    )


def test_to_normalized_facts_predicates_and_clipping():
    long_q = "长问题" * 200
    entries = [
        cl.ClarifyEntry(question="Q1", status=cl.STATUS_ANSWERED, answer="A1"),
        cl.ClarifyEntry(question="Q2", status=cl.STATUS_SKIPPED),
        cl.ClarifyEntry(question="Q3", status=cl.STATUS_UNANSWERED),
        cl.ClarifyEntry(question="", status=cl.STATUS_ANSWERED, answer="x"),
        cl.ClarifyEntry(question=long_q, status=cl.STATUS_ANSWERED, answer="A"),
    ]
    facts = cl.to_normalized_facts(entries)
    assert len(facts) == 4
    assert facts[0].predicate == cl.PREDICATE_CLARIFIED
    assert facts[0].value == "A1"
    assert facts[1].predicate == cl.PREDICATE_ASSUMED
    assert facts[1].value == cl.ASSUMED_VALUE
    assert facts[2].predicate == cl.PREDICATE_ASSUMED
    assert len(facts[3].subject) <= fl.MAX_SUBJECT_CHARS


def test_confidence_for():
    answered = cl.ClarifyEntry(question="q", status=cl.STATUS_ANSWERED, answer="a")
    skipped = cl.ClarifyEntry(question="q", status=cl.STATUS_SKIPPED)
    assert cl.confidence_for(answered) == 1.0
    assert cl.confidence_for(skipped) == 0.5


def test_ingest_clarify_facts_records_with_confidence(monkeypatch):
    recorded = []

    class _FakeRepo:
        def record(self, candidate):
            recorded.append(candidate)
            return (None, candidate)

    from backend.data import fact_ledger_repository as repo_mod

    monkeypatch.setattr(repo_mod, "FactLedgerRepository", _FakeRepo)

    count = cl.ingest_clarify_facts(
        "s-clarify",
        _entries(),
        settings_loader=lambda: SimpleNamespace(fact_ledger_enabled=True),
    )

    assert count == 3
    assert [c.predicate for c in recorded] == ["clarified", "assumed", "assumed"]
    assert [c.confidence for c in recorded] == [1.0, 0.5, 0.5]
    assert all(c.scope == "s-clarify" for c in recorded)


def test_ingest_clarify_facts_respects_gate_and_fails_open():
    enabled = SimpleNamespace(fact_ledger_enabled=True)
    disabled = SimpleNamespace(fact_ledger_enabled=False)
    assert cl.ingest_clarify_facts(None, _entries(), settings_loader=lambda: enabled) == 0
    assert cl.ingest_clarify_facts("s", _entries(), settings_loader=lambda: disabled) == 0
    assert cl.ingest_clarify_facts("s", (), settings_loader=lambda: enabled) == 0

    def _boom():
        raise RuntimeError("db down")

    assert cl.ingest_clarify_facts("s", _entries(), settings_loader=_boom) == 0
