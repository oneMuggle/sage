# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M9 回归：成功证据反驳受阻类事实（作废仲裁）。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from backend.orchestration.fact_validity import (
    is_blocked_style_fact,
    retract_refuted_blocked_facts,
    retract_refuted_blocked_facts_for_run,
)

pytestmark = pytest.mark.unit


def _fact(fact_id: str, subject: str, value: str):
    return SimpleNamespace(fact_id=fact_id, subject=subject, value=value)


class _FakeRepo:
    def __init__(self, facts_by_scope):
        self.facts_by_scope = facts_by_scope
        self.retracted = []

    def list_facts(self, scope=None, status=None):
        return [
            f for f in self.facts_by_scope.get(scope, [])
            if status is None or getattr(f, "status", "active") == status
        ]

    def retract(self, fact_id: str, now_ms: int) -> bool:
        self.retracted.append((fact_id, now_ms))
        return True


def test_is_blocked_style_fact():
    assert is_blocked_style_fact(_fact("f1", "目标仓库读取", "path_outside_workspace 拒绝"))
    assert is_blocked_style_fact(_fact("f2", "仓库画像", "未能核实"))
    assert is_blocked_style_fact(_fact("f3", "项目记忆", "记忆管理器未初始化"))
    assert not is_blocked_style_fact(_fact("f4", "README.md", "# Sage\n本地优先助手"))


def test_retract_only_blocked_facts_in_scope():
    repo = _FakeRepo(
        {
            "s-1": [
                _fact("f-blocked", "目标仓库读取", "path_outside_workspace"),
                _fact("f-unverified", "仓库画像", "未能核实"),
                _fact("f-good", "README.md", "# Sage 内容"),
            ]
        }
    )
    n = retract_refuted_blocked_facts(repo, "s-1", reason="test", now_ms=111)
    assert n == 2
    assert {fid for fid, _ in repo.retracted} == {"f-blocked", "f-unverified"}
    assert all(ts == 111 for _, ts in repo.retracted)


def test_retract_fail_open_on_repo_error():
    class _Boom:
        def list_facts(self, **kwargs):
            raise RuntimeError("db down")

    assert retract_refuted_blocked_facts(_Boom(), "s-1", reason="x") == 0
    assert retract_refuted_blocked_facts(_FakeRepo({}), "", reason="x") == 0


def test_retract_for_run_clears_run_and_session_scopes(tmp_path, monkeypatch):
    from backend.data import database as db_mod
    from backend.data.orch_run_repo import OrchRun, OrchRunRepository

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "fv.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    now = int(time.time() * 1000)
    OrchRunRepository().upsert(
        OrchRun(
            run_id="orch-fv",
            session_id="s-fv",
            status="running",
            created_at=now,
            plan_json="{}",
        )
    )
    repo = _FakeRepo(
        {
            "orch-fv": [_fact("r-blocked", "读取", "被拒绝")],
            "s-fv": [
                _fact("s-blocked", "目标仓库读取", "path_outside_workspace"),
                _fact("s-good", "facts", "普通事实"),
            ],
        }
    )
    n = retract_refuted_blocked_facts_for_run(repo, "orch-fv", reason="read_ok")
    assert n == 2
    assert {fid for fid, _ in repo.retracted} == {"r-blocked", "s-blocked"}
