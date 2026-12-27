# ruff: noqa: UP006, UP007, UP035, UP045
"""审稿人 agent 化：raw_call 注入与回落 / 面板角色分派 / 路由接线。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.peer_review import agent_reviewer
from backend.peer_review.models import ReviewerRole
from backend.peer_review.reviewers import run_panel, run_reviewer
from backend.peer_review.router import create_peer_review_router
from backend.research_pipeline.artifacts import MemoryArtifactStore

PAPER = "实验设置：我们在三个数据集上对比基线方法。"


def _event(state, content=None, error=None):
    return SimpleNamespace(
        state=SimpleNamespace(value=state), content=content, error=error
    )


class _FakeAgent:
    def __init__(self, events):
        self.events = events
        self.calls = []

    async def run_loop(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        for event in self.events:
            yield event


def test_agent_reviewer_env_parsing(monkeypatch):
    monkeypatch.delenv("SAGE_AGENTIC_REVIEW", raising=False)
    assert agent_reviewer.agentic_enabled() is False
    monkeypatch.setenv("SAGE_AGENTIC_REVIEW", "1")
    monkeypatch.setenv("SAGE_AGENTIC_REVIEW_MAX_ITERATIONS", "3")
    monkeypatch.setenv("SAGE_AGENTIC_REVIEW_TIMEOUT", "30")
    assert agent_reviewer.agentic_enabled() is True
    assert agent_reviewer.max_iterations() == 3
    assert agent_reviewer.timeout_seconds() == 30.0


def test_review_with_tools_returns_loop_text():
    agent = _FakeAgent([_event("done", content="SUMMARY: ok")])
    text = asyncio.run(
        agent_reviewer.review_with_tools(
            ReviewerRole.DOMAIN,
            "评审提示",
            workspace_path="/ws",
            agent_factory=lambda _registry: agent,
        )
    )
    assert text == "SUMMARY: ok"
    messages = agent.calls[0][0]
    assert messages[0]["content"] == agent_reviewer.AGENT_REVIEWER_SYSTEM
    assert messages[1]["content"] == "评审提示"


def test_review_with_tools_missing_workspace_returns_none():
    assert (
        asyncio.run(
            agent_reviewer.review_with_tools(
                ReviewerRole.DOMAIN, "prompt", workspace_path=""
            )
        )
        is None
    )


def test_run_reviewer_prefers_raw_call():
    async def llm(_prompt):
        raise AssertionError("raw_call 成功时不应回落单发")

    async def raw(_prompt):
        return (
            "SUMMARY: via tools\n"
            "[MINOR] 小问题 | 详情 | 建议 | 位置 | 三个数据集上对比基线方法\n"
        )

    report = asyncio.run(
        run_reviewer(ReviewerRole.METHODOLOGY, PAPER, llm, raw_call=raw)
    )
    assert report.summary == "via tools"
    assert report.findings
    assert report.findings[0].evidence_ok is True


def test_run_reviewer_falls_back_when_raw_returns_none():
    calls = {"llm": 0}

    async def llm(_prompt):
        calls["llm"] += 1
        return "SUMMARY: single-shot\n"

    async def raw(_prompt):
        return None

    report = asyncio.run(
        run_reviewer(ReviewerRole.DOMAIN, PAPER, llm, raw_call=raw)
    )
    assert report.summary == "single-shot"
    assert calls["llm"] == 1


def test_run_reviewer_falls_back_when_raw_output_unparseable():
    calls = {"llm": 0}

    async def llm(_prompt):
        calls["llm"] += 1
        return "SUMMARY: fallback\n"

    async def raw(_prompt):
        return "我读了文件但没有发现问题。"  # 无 SUMMARY、无意见行

    report = asyncio.run(
        run_reviewer(ReviewerRole.DOMAIN, PAPER, llm, raw_call=raw)
    )
    assert report.summary == "fallback"
    assert calls["llm"] == 1


def test_run_reviewer_timeout_applies_to_raw_call():
    calls = {"llm": 0}

    async def llm(_prompt):
        calls["llm"] += 1
        return "SUMMARY: fallback\n"

    async def raw(_prompt):
        await asyncio.sleep(0.3)
        return "SUMMARY: slow\n"

    report = asyncio.run(
        run_reviewer(
            ReviewerRole.DOMAIN, PAPER, llm, timeout=0.05, raw_call=raw
        )
    )
    assert report.summary == "fallback"
    assert calls["llm"] == 1


def test_run_panel_uses_role_specific_raw_call():
    seen = []

    def factory(role):
        async def raw(prompt):
            seen.append((role, prompt))
            return f"SUMMARY: {role.value}\n"

        return raw

    async def llm(_prompt):
        raise AssertionError("unused")

    reports = asyncio.run(run_panel(PAPER, llm, raw_call_factory=factory))
    assert len(reports) == 4
    assert {role for role, _ in seen} == {report.role for report in reports}


def _seed_passport_under_sage(tmp_path):
    run_dir = (
        tmp_path
        / "ws"
        / ".sage"
        / "literature_runs"
        / "run-1"
        / "export"
        / "passport"
    )
    run_dir.mkdir(parents=True)
    (run_dir / "papers.jsonl").write_text(
        json.dumps({"paper_key": "p1", "title": "T", "abstract": "摘要。"}) + "\n",
        encoding="utf-8",
    )
    store = MemoryArtifactStore()
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )
    return store


def test_router_uses_agentic_reviewer_when_enabled(tmp_path, monkeypatch):
    store = _seed_passport_under_sage(tmp_path)
    captured = []

    async def fake_review(role, prompt, *, workspace_path, **_kwargs):
        captured.append((role, prompt, workspace_path))
        return f"SUMMARY: agentic {role.value}\n"

    monkeypatch.setattr(agent_reviewer, "agentic_enabled", lambda: True)
    monkeypatch.setattr(agent_reviewer, "review_with_tools", fake_review)

    async def llm(_prompt):
        return "SUMMARY: single\n"

    app = FastAPI()
    app.include_router(
        create_peer_review_router(
            llm_provider=lambda: llm, artifact_store=store
        )
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/peer-review/run",
        json={
            "project_id": "proj-1",
            "paper_title": "T",
            "paper_content": PAPER,
        },
    )
    assert resp.status_code == 200, resp.text
    assert len(captured) == 4
    workspaces = {workspace for _, _, workspace in captured}
    assert workspaces == {str((tmp_path / "ws").resolve())}
    assert any("文献证据摘录" in prompt for _, prompt, _ in captured)


def test_router_passes_max_iterations_to_agentic_reviewer(tmp_path, monkeypatch):
    store = _seed_passport_under_sage(tmp_path)
    captured_kwargs = []

    async def fake_review(role, prompt, *, workspace_path, **kwargs):
        captured_kwargs.append(kwargs)
        return f"SUMMARY: agentic {role.value}\n"

    monkeypatch.setattr(agent_reviewer, "agentic_enabled", lambda: True)
    monkeypatch.setattr(agent_reviewer, "review_with_tools", fake_review)

    async def llm(_prompt):
        return "SUMMARY: single\n"

    app = FastAPI()
    app.include_router(
        create_peer_review_router(llm_provider=lambda: llm, artifact_store=store)
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/peer-review/run",
        json={
            "project_id": "proj-1",
            "paper_title": "T",
            "paper_content": PAPER,
            "max_iterations": 7,
        },
    )
    assert resp.status_code == 200, resp.text
    assert captured_kwargs
    assert all(kw.get("max_iterations_override") == 7 for kw in captured_kwargs)


def test_router_rejects_bad_max_iterations(tmp_path, monkeypatch):
    store = _seed_passport_under_sage(tmp_path)

    async def llm(_prompt):
        return "SUMMARY: single\n"

    app = FastAPI()
    app.include_router(
        create_peer_review_router(llm_provider=lambda: llm, artifact_store=store)
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/peer-review/run",
        json={
            "project_id": "proj-1",
            "paper_title": "T",
            "paper_content": PAPER,
            "max_iterations": 0,
        },
    )
    assert resp.status_code == 422
