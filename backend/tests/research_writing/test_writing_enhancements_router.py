"""写作增强端点测试：风格校准 / 双语摘要 / 材料缺口派生 / 单环节双语摘要。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.literature.passport import export_passport
from backend.literature.run_store import create_run
from backend.research_ideation.models import IdeationSession, RQBrief, UserIntent
from backend.research_ideation.store import IdeationSessionRepository
from backend.research_writing.models import SectionPlan, WritingOutline
from backend.research_writing.router import create_writing_router
from backend.research_writing.section_writer import (
    SectionDraft,
    count_words,
    verify_section_citations,
)
from backend.research_writing.store import WritingSessionRepository

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-writing"


class _ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        return SimpleNamespace(content=self.responses.pop(0))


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
                    order=0,
                ),
                SectionPlan(
                    id="results",
                    title="结果",
                    summary="报告实验结果",
                    source_keys=("p1",),
                    order=1,
                ),
            ),
            rejected_keys=(),
        )


class _FakeSectionWriter:
    def __init__(self):
        self.llm = None
        self.last_style_profile = None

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
        self.last_style_profile = style_profile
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


def _abstract_payload() -> dict:
    return {
        "zh": {"abstract": "中文摘要正文。", "keywords": ["检索增强", "幻觉检测"]},
        "en": {"abstract": "English abstract text.", "keywords": ["RAG"]},
    }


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
    ideation_repo.update(ideation_session)

    writer = _FakeSectionWriter()
    app = FastAPI()
    app.include_router(
        create_writing_router(
            lambda: writing_repo,
            lambda: ideation_repo,
            lambda: _FakeOutlineAgent(),
            section_writer_factory=lambda: writer,
        )
    )
    client = TestClient(app)
    return {
        "client": client,
        "writer": writer,
        "writing_repo": writing_repo,
        "workspace": str(workspace),
        "passport_dir": passport_dir,
        "ideation_id": str(ideation_id),
    }


def _import_session(client, env, draft: str = "# 标题\n\n正文 [cite:p1]。") -> dict:
    resp = client.post(
        f"{BASE}/sessions/import",
        json={"workspace_path": env["workspace"], "draft": draft},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _create_writing_session(client, env) -> str:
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
    session_id = resp.json()["id"]
    assert (
        client.post(f"{BASE}/sessions/{session_id}/outline", json={}).status_code
        == 200
    )
    assert (
        client.post(
            f"{BASE}/sessions/{session_id}/outline/confirm", json={}
        ).status_code
        == 200
    )
    return session_id


def test_style_profile_set_persist_and_clear(env):
    client = env["client"]
    session = _import_session(client, env)
    sample = "The study found results. However, it may vary."

    resp = client.post(
        f"{BASE}/sessions/{session['id']}/style-profile",
        json={"samples": [sample]},
    )
    assert resp.status_code == 200, resp.text
    profile = resp.json()["style_profile"]
    assert profile["sample_count"] == 1
    terms = [item["term"] for item in profile["transition_terms"]]
    assert "however" in terms

    fetched = client.get(f"{BASE}/sessions/{session['id']}").json()
    assert fetched["style_profile"]["sample_count"] == 1

    cleared = client.delete(f"{BASE}/sessions/{session['id']}/style-profile")
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["style_profile"] is None
    assert (
        client.get(f"{BASE}/sessions/{session['id']}").json()["style_profile"]
        is None
    )


def test_style_profile_rejects_empty_samples_and_unknown_session(env):
    client = env["client"]
    session = _import_session(client, env)
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/style-profile", json={"samples": []}
    )
    assert resp.status_code == 400
    resp = client.post(
        f"{BASE}/sessions/{uuid.uuid4()}/style-profile",
        json={"samples": ["样本。"]},
    )
    assert resp.status_code == 404


def test_style_profile_passed_to_section_writer(env):
    client = env["client"]
    writer = env["writer"]
    session_id = _create_writing_session(client, env)

    # 未校准时透传 None
    resp = client.post(
        f"{BASE}/sessions/{session_id}/sections/methodology/generate"
    )
    assert resp.status_code == 200, resp.text
    assert writer.last_style_profile is None

    resp = client.post(
        f"{BASE}/sessions/{session_id}/style-profile",
        json={"samples": ["The study found results. However, it may vary."]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["style_profile"] is not None

    resp = client.post(f"{BASE}/sessions/{session_id}/sections/results/generate")
    assert resp.status_code == 200, resp.text
    assert writer.last_style_profile is not None
    assert writer.last_style_profile["sample_count"] == 1


def test_session_dto_derives_material_gaps_from_draft(env):
    client = env["client"]
    session = _import_session(
        client,
        env,
        draft="# 标题\n\n方法部分 [MATERIAL GAP: 缺少实验参数] 待补。",
    )
    gaps = session["material_gaps"]
    assert len(gaps) == 1
    assert gaps[0]["note"] == "缺少实验参数"
    assert "MATERIAL GAP" in gaps[0]["snippet"]
    assert gaps[0]["paragraph"] == 1

    fetched = client.get(f"{BASE}/sessions/{session['id']}").json()
    assert len(fetched["material_gaps"]) == 1


def test_bilingual_abstract_session_flow(env):
    client = env["client"]
    writer = env["writer"]
    session = _import_session(client, env)
    llm = _ScriptedLLM([json.dumps(_abstract_payload(), ensure_ascii=False)])
    writer.llm = llm

    resp = client.post(
        f"{BASE}/sessions/{session['id']}/bilingual-abstract", json={}
    )
    assert resp.status_code == 200, resp.text
    abstract = resp.json()["bilingual_abstract"]
    assert abstract["language_pair"] == "zh-en"
    assert abstract["zh"]["abstract"] == "中文摘要正文。"
    assert abstract["en"]["keywords"] == ["RAG"]
    assert len(llm.calls) == 1
    assert "正文" in llm.calls[0][1]["content"]

    fetched = client.get(f"{BASE}/sessions/{session['id']}").json()
    assert fetched["bilingual_abstract"]["zh"]["abstract"] == "中文摘要正文。"


def test_bilingual_abstract_session_errors(env):
    client = env["client"]
    writer = env["writer"]
    session = _import_session(client, env)

    # 非法语言对 → 400
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/bilingual-abstract",
        json={"language_pair": "fr-en"},
    )
    assert resp.status_code == 400
    # 无 LLM → 503
    writer.llm = None
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/bilingual-abstract", json={}
    )
    assert resp.status_code == 503
    # 解析失败 → 422
    writer.llm = _ScriptedLLM(["not json"])
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/bilingual-abstract", json={}
    )
    assert resp.status_code == 422
    # 未汇编（空稿）→ 409
    drafting_id = client.post(
        f"{BASE}/sessions",
        json={
            "ideation_session_id": env["ideation_id"],
            "passport_dir": env["passport_dir"],
            "workspace_path": env["workspace"],
            "template_id": "imrad",
        },
    ).json()["id"]
    resp = client.post(
        f"{BASE}/sessions/{drafting_id}/bilingual-abstract", json={}
    )
    assert resp.status_code == 409
    # 未知会话 → 404
    resp = client.post(
        f"{BASE}/sessions/{uuid.uuid4()}/bilingual-abstract", json={}
    )
    assert resp.status_code == 404


def test_reassemble_with_changed_draft_invalidates_bilingual_abstract(env):
    client = env["client"]
    writer = env["writer"]
    session_id = _create_writing_session(client, env)
    for section_id in ("methodology", "results"):
        resp = client.post(
            f"{BASE}/sessions/{session_id}/sections/{section_id}/generate"
        )
        assert resp.status_code == 200, resp.text
        resp = client.post(
            f"{BASE}/sessions/{session_id}/sections/{section_id}/confirm"
        )
        assert resp.status_code == 200, resp.text
    resp = client.post(f"{BASE}/sessions/{session_id}/assemble")
    assert resp.status_code == 200, resp.text
    writer.llm = _ScriptedLLM([json.dumps(_abstract_payload(), ensure_ascii=False)])
    resp = client.post(
        f"{BASE}/sessions/{session_id}/bilingual-abstract", json={}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["bilingual_abstract"] is not None

    resp = client.put(
        f"{BASE}/sessions/{session_id}/sections/results",
        json={"content": "新结果正文，引用 [cite:p1]。"},
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(
        f"{BASE}/sessions/{session_id}/sections/results/confirm"
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(f"{BASE}/sessions/{session_id}/assemble")
    assert resp.status_code == 200, resp.text
    assert resp.json()["bilingual_abstract"] is None


def test_standalone_bilingual_abstract_success_and_errors(env):
    client = env["client"]
    writer = env["writer"]
    writer.llm = _ScriptedLLM([json.dumps(_abstract_payload(), ensure_ascii=False)])
    resp = client.post(
        f"{BASE}/standalone/bilingual-abstract", json={"draft": "稿件正文。"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["language_pair"] == "zh-en"
    assert data["zh"]["abstract"] == "中文摘要正文。"
    assert data["en"]["abstract"] == "English abstract text."

    assert (
        client.post(
            f"{BASE}/standalone/bilingual-abstract", json={"draft": "  "}
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"{BASE}/standalone/bilingual-abstract",
            json={"draft": "稿件。", "language_pair": "fr-en"},
        ).status_code
        == 400
    )
    writer.llm = None
    assert (
        client.post(
            f"{BASE}/standalone/bilingual-abstract", json={"draft": "稿件。"}
        ).status_code
        == 503
    )
    writer.llm = _ScriptedLLM(["not json"])
    assert (
        client.post(
            f"{BASE}/standalone/bilingual-abstract", json={"draft": "稿件。"}
        ).status_code
        == 422
    )
