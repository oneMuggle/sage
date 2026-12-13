"""事实账本注入 helper（2026-12-05）。

回归点：此前 ``legacy_routes`` 把事实回读写在 ``isinstance(preflight_context,
dict)`` 分支内 —— preflight 返回 None 时 planner 拿不到既有事实。
``attach_fact_context`` 把归一化 + 注入收敛为一步，供调用方无条件使用。
"""

from __future__ import annotations

from backend.orchestration import fact_context


def test_attach_fact_context_normalizes_none(monkeypatch):
    monkeypatch.setattr(
        fact_context, "load_fact_context", lambda sid: f"facts-for-{sid}"
    )

    out = fact_context.attach_fact_context(None, "s-1")

    assert out == {"fact_context": "facts-for-s-1"}


def test_attach_fact_context_does_not_mutate_input(monkeypatch):
    monkeypatch.setattr(fact_context, "load_fact_context", lambda _sid: "- a.b = c")
    original = {"scout_facts": "raw"}

    out = fact_context.attach_fact_context(original, "s-1")

    assert out is not original
    assert out["scout_facts"] == "raw"
    assert out["fact_context"] == "- a.b = c"
    assert "fact_context" not in original


def test_attach_fact_context_treats_non_dict_as_empty(monkeypatch):
    monkeypatch.setattr(fact_context, "load_fact_context", lambda _sid: "")

    out = fact_context.attach_fact_context("not-a-dict", "s-1")  # type: ignore[arg-type]

    assert out == {"fact_context": ""}


def test_attach_fact_context_overwrites_stale_value(monkeypatch):
    monkeypatch.setattr(fact_context, "load_fact_context", lambda _sid: "- fresh = 1")
    original = {"fact_context": "- stale = 0"}

    out = fact_context.attach_fact_context(original, "s-1")

    assert out["fact_context"] == "- fresh = 1"
    assert original["fact_context"] == "- stale = 0"
