"""分节写作 / 汇编 REST 端点测试（真实 store + 假 writer/outline agent）。"""

from __future__ import annotations

import dataclasses
import json
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.literature.passport import export_passport
from backend.literature.run_store import create_run
from backend.research_ideation.models import (
    IdeationSession,
    RQBrief,
    UserIntent,
)
from backend.research_ideation.store import IdeationSessionRepository
from backend.research_writing.models import (
    SectionPlan,
    WritingOutline,
)
from backend.research_writing.router import create_writing_router
from backend.research_writing.section_writer import (
    SectionDraft,
    count_words,
    verify_section_citations,
)
from backend.research_writing.store import WritingSessionRepository

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-writing"


class _FakeOutlineAgent:
    async def select_template(self, brief, papers):
        return "imrad"

    async def generate_outline(
        self, session, brief, template, papers, outline_hint=None, claims=None
    ):
        return WritingOutline(
            title="LLM 幻觉检测综述",
            sections=(
                SectionPlan(
                    id="methodology",
                    title="方法",
                    summary="介绍检测方法",
                    source_keys=("p1",),
                    order=2,
                ),
                SectionPlan(
                    id="results",
                    title="结果",
                    summary="报告实验结果",
                    source_keys=("p1",),
                    order=3,
                ),
                SectionPlan(
                    id="discussion",
                    title="讨论",
                    summary="讨论局限与展望",
                    source_keys=("p1", "p2", "p3"),
                    order=4,
                ),
            ),
            rejected_keys=(),
        )


class _FakeSectionWriter:
    async def generate(
        self,
        brief,
        plan,
        template_section=None,
        papers=(),
        claims=None,
        extra_instruction=None,
        fulltext_hits=(),
        style_profile=None,
    ):
        content = f"{plan.title}正文，引用 [cite:p1]。"
        requires = (
            template_section.requires_citations
            if template_section is not None
            else True
        )
        min_sources = (
            template_section.min_sources if template_section is not None else 1
        )
        verification = verify_section_citations(
            content, plan.source_keys, requires, min_sources
        )
        return SectionDraft(
            content=content,
            word_count=count_words(content),
            verification=verification,
        )


@pytest.fixture()
def env(tmp_path: Path):
    database = Database(str(tmp_path / "writing.db"))
    database.init_db()
    writing_repo = WritingSessionRepository(database)
    writing_repo.ensure_schema()
    ideation_repo = IdeationSessionRepository(database)
    ideation_repo.ensure_schema()

    workspace = tmp_path / "ws"
    run_root = workspace / ".sage" / "literature_runs"
    run_root.mkdir(parents=True)
    run = create_run(
        run_root, topic="LLM 幻觉检测", site_id="test-site", run_id="run-1"
    )
    papers = [
        {"paper_key": key, "title": f"Paper {key}", "authors": []}
        for key in ("p1", "p2", "p3")
    ]
    (run.run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(row) for row in papers) + "\n", encoding="utf-8"
    )
    passport_dir = export_passport(run, make_zip=False)["paths"]["dir"]

    ideation_id = uuid.uuid4()
    ideation_session = IdeationSession(
        id=ideation_id,
        workspace_id=None,
        status=UserIntent.BRIEF_READY,
        initial_direction="LLM 幻觉检测",
        turns=(),
        brief=RQBrief(
            research_question="LLM 幻觉检测综述",
            hypotheses=(),
            key_concepts=(),
            method_hints=(),
            seed_literature=(),
            user_intent="goal_oriented",
        ),
    )
    ideation_repo.create(ideation_session)
    # create() 不序列化 brief（仅 update 落盘），补一次 update。
    ideation_repo.update(ideation_session)

    app = FastAPI()
    app.include_router(
        create_writing_router(
            lambda: writing_repo,
            lambda: ideation_repo,
            lambda: _FakeOutlineAgent(),
            section_writer_factory=lambda: _FakeSectionWriter(),
        )
    )
    client = TestClient(app)
    return {
        "client": client,
        "writing_repo": writing_repo,
        "workspace": str(workspace),
        "passport_dir": passport_dir,
        "ideation_id": str(ideation_id),
    }


def _create_session(client, env) -> dict:
    resp = client.post(
        f"{BASE}/sessions",
        json={
            "ideation_session_id": env["ideation_id"],
            "passport_dir": env["passport_dir"],
            "workspace_path": env["workspace"],
            "template_id": "imrad",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _to_writing(client, session_id: str) -> None:
    resp = client.post(f"{BASE}/sessions/{session_id}/outline", json={})
    assert resp.status_code == 200, resp.text
    resp = client.post(f"{BASE}/sessions/{session_id}/outline/confirm", json={})
    assert resp.status_code == 200, resp.text


def test_section_flow_and_assemble(env):
    client = env["client"]
    session = _create_session(client, env)
    assert session["status"] == "drafting"
    _to_writing(client, session["id"])

    writing = client.get(f"{BASE}/sessions/{session['id']}").json()
    assert writing["status"] == "writing"
    assert {row["section_id"] for row in writing["sections"]} == {
        "methodology",
        "results",
        "discussion",
    }

    # 方法（无引用要求）：生成 → 确认
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/methodology/generate"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "drafted"
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/methodology/confirm"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "reviewed"

    # 结果（无引用要求）：保存 → 确认
    resp = client.put(
        f"{BASE}/sessions/{session['id']}/sections/results",
        json={"content": "结果正文 [cite:p1]。"},
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(f"{BASE}/sessions/{session['id']}/sections/results/confirm")
    assert resp.status_code == 200, resp.text

    # 讨论（min_sources=3）：不足 → 422；补足 → 200
    resp = client.put(
        f"{BASE}/sessions/{session['id']}/sections/discussion",
        json={"content": "讨论 [cite:p1]。"},
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/discussion/confirm"
    )
    assert resp.status_code == 422
    resp = client.put(
        f"{BASE}/sessions/{session['id']}/sections/discussion",
        json={"content": "讨论 [cite:p1] 与 [cite:p2] 与 [cite:p3]。"},
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/discussion/confirm"
    )
    assert resp.status_code == 200, resp.text

    # 汇编
    resp = client.post(f"{BASE}/sessions/{session['id']}/assemble")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "assembled"
    assert data["draft"].startswith("# LLM 幻觉检测综述")
    assert "## 方法" in data["draft"]

    listed = client.get(
        f"{BASE}/sessions", params={"workspace_path": env["workspace"]}
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def test_generate_section_uses_agentic_writer_when_enabled(env, monkeypatch):
    from backend.research_writing import agent_writer

    async def _fake_agentic(_brief, plan, **_kwargs):
        content = "智能体正文 [cite:p1]。"
        return SectionDraft(
            content=content,
            word_count=count_words(content),
            verification=verify_section_citations(
                content, plan.source_keys, False, 0
            ),
        )

    monkeypatch.setattr(agent_writer, "agentic_enabled", lambda: True)
    monkeypatch.setattr(
        agent_writer, "write_section_with_tools", _fake_agentic
    )
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])

    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/methodology/generate"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == "智能体正文 [cite:p1]。"


def test_generate_section_falls_back_when_agentic_returns_none(env, monkeypatch):
    from backend.research_writing import agent_writer

    async def _fake_agentic(*_args, **_kwargs):
        return None

    monkeypatch.setattr(agent_writer, "agentic_enabled", lambda: True)
    monkeypatch.setattr(
        agent_writer, "write_section_with_tools", _fake_agentic
    )
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])

    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/methodology/generate"
    )
    assert resp.status_code == 200, resp.text
    # 回退到假 writer 的固定正文
    assert resp.json()["content"] == "方法正文，引用 [cite:p1]。"


def test_confirm_rejects_unknown_citation(env):
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])

    resp = client.put(
        f"{BASE}/sessions/{session['id']}/sections/methodology",
        json={"content": "方法 [cite:ghost]。"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["verification"]["unknown_keys"] == ["ghost"]
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/methodology/confirm"
    )
    assert resp.status_code == 422


def test_assemble_rejects_pending_sections(env):
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])

    resp = client.post(f"{BASE}/sessions/{session['id']}/assemble")
    assert resp.status_code == 409
    assert "尚未确认" in resp.json()["detail"]


def test_section_dto_carries_quality_report(env):
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])

    # discussion 模板节 requires_citations=True：
    # 铺垫开场 + 强断言无引用都应提示
    resp = client.put(
        f"{BASE}/sessions/{session['id']}/sections/discussion",
        json={"content": "值得注意的是，模型会编造事实。所有模型都会产生幻觉。"},
    )
    assert resp.status_code == 200, resp.text
    quality = resp.json()["quality"]
    assert quality is not None
    assert quality["clean"] is False
    assert quality["counts"].get("throat_clearing") == 1
    assert quality["counts"].get("uncited_strong_claim") == 1

    # methodology 模板节 requires_citations=False：同款强断言不提示引用
    resp = client.put(
        f"{BASE}/sessions/{session['id']}/sections/methodology",
        json={"content": "所有方法都有效。"},
    )
    assert resp.status_code == 200, resp.text
    quality = resp.json()["quality"]
    assert quality is not None
    assert "uncited_strong_claim" not in quality["counts"]

    # GET session 时每节同样携带读时派生的 quality
    writing = client.get(f"{BASE}/sessions/{session['id']}").json()
    rows = {row["section_id"]: row for row in writing["sections"]}
    assert rows["discussion"]["quality"]["counts"].get("throat_clearing") == 1
    assert rows["methodology"]["quality"]["clean"] is True


def test_pending_section_quality_is_none(env):
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])

    writing = client.get(f"{BASE}/sessions/{session['id']}").json()
    assert writing["sections"]
    for row in writing["sections"]:
        assert row["quality"] is None


def test_quality_degrades_gracefully_when_template_missing(env):
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])
    resp = client.put(
        f"{BASE}/sessions/{session['id']}/sections/discussion",
        json={"content": "所有模型都会产生幻觉。"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["quality"]["counts"].get("uncited_strong_claim") == 1

    # 模板在创建后被移除：读时不抛错；模板节缺失按"必须引用"从严
    # （与引用核验共用 _resolve_citation_requirements），质量提示照常输出
    writing_repo = env["writing_repo"]
    stored = writing_repo.get(uuid.UUID(session["id"]))
    writing_repo.update_session(dataclasses.replace(stored, template_id="gone"))

    writing = client.get(f"{BASE}/sessions/{session['id']}").json()
    rows = {row["section_id"]: row for row in writing["sections"]}
    quality = rows["discussion"]["quality"]
    assert quality is not None
    assert quality["counts"].get("uncited_strong_claim") == 1


def test_generate_section_passes_max_iterations_override(env, monkeypatch):
    from backend.research_writing import agent_writer

    captured = {}

    async def _fake_agentic(_brief, plan, **kwargs):
        captured.update(kwargs)
        content = "智能体正文 [cite:p1]。"
        return SectionDraft(
            content=content,
            word_count=count_words(content),
            verification=verify_section_citations(content, plan.source_keys, False, 0),
        )

    monkeypatch.setattr(agent_writer, "agentic_enabled", lambda: True)
    monkeypatch.setattr(agent_writer, "write_section_with_tools", _fake_agentic)
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])

    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/methodology/generate",
        json={"max_iterations": 9},
    )
    assert resp.status_code == 200, resp.text
    assert captured["max_iterations_override"] == 9


def test_generate_section_rejects_bad_max_iterations(env):
    client = env["client"]
    session = _create_session(client, env)
    _to_writing(client, session["id"])
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/sections/methodology/generate",
        json={"max_iterations": 0},
    )
    assert resp.status_code == 422
