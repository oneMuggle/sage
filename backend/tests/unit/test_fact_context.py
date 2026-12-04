"""fact_context 单元测试（编排闭环 M12）。"""

from __future__ import annotations

from backend.orchestration.fact_context import format_fact_context, load_fact_context
from backend.orchestration.fact_ledger import STATUS_ACTIVE, STATUS_CONTESTED, Fact


def _fact(fact_id: str, subject: str, predicate: str, value: str, **kw) -> Fact:
    return Fact(
        fact_id=fact_id,
        scope="s1",
        subject=subject,
        predicate=predicate,
        value=value,
        source=kw.get("source"),
        confidence=kw.get("confidence", 0.8),
        status=kw.get("status", STATUS_ACTIVE),
        valid_from=1,
        created_at=1,
    )


def test_format_fact_context_marks_contested_and_source():
    text = format_fact_context(
        [
            _fact("f1", "sage", "uses", "FastAPI", source="backend/main.py:1"),
            _fact("f2", "db", "is", "SQLite", status=STATUS_CONTESTED),
        ]
    )
    assert "sage.uses = FastAPI" in text
    assert "来源: backend/main.py:1" in text
    assert "存在冲突" in text


def test_format_fact_context_empty_returns_empty_string():
    assert format_fact_context([]) == ""


def test_load_fact_context_without_session_returns_empty():
    assert load_fact_context(None) == ""


def test_load_fact_context_fail_open(monkeypatch):
    class Boom:
        def list_facts(self, **kwargs):
            raise RuntimeError("db down")

    monkeypatch.setattr(
        "backend.orchestration.fact_context._repo", lambda: Boom(), raising=False
    )
    assert load_fact_context("s1") == ""
