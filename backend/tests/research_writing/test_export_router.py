"""导出端点（/sessions/{id}/export）与 DOCX 渲染测试。"""

from __future__ import annotations

import base64
import dataclasses
import io
import json
import uuid
from pathlib import Path

import pytest
from docx import Document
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
from backend.research_writing.docx_export import render_docx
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
                    order=0,
                ),
                SectionPlan(
                    id="results",
                    title="结果",
                    summary="报告实验结果",
                    source_keys=("p1",),
                    order=1,
                ),
                SectionPlan(
                    id="discussion",
                    title="讨论",
                    summary="讨论局限与展望",
                    source_keys=("p1", "p2", "p3"),
                    order=2,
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
        {
            "paper_key": "p1",
            "title": "Paper p1",
            "authors": ["Alice Zhang"],
            "year": "2020",
            "venue": "Venue p1",
            "doi": "10.1000/p1",
        },
        {
            "paper_key": "p2",
            "title": "Paper p2",
            "authors": ["Bo Li", "Chen Wu"],
            "year": "2021",
            "venue": "Venue p2",
        },
        {
            "paper_key": "p3",
            "title": "Paper p3",
            "authors": ["Dan Zhao"],
            "year": "2022",
            "venue": "Venue p3",
        },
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


def _create_session(client, env) -> str:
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
    return resp.json()["id"]


def _to_writing(client, session_id: str) -> None:
    resp = client.post(f"{BASE}/sessions/{session_id}/outline", json={})
    assert resp.status_code == 200, resp.text
    resp = client.post(f"{BASE}/sessions/{session_id}/outline/confirm", json={})
    assert resp.status_code == 200, resp.text


def _prepare_assembled(client, env) -> str:
    session_id = _create_session(client, env)
    _to_writing(client, session_id)
    resp = client.post(f"{BASE}/sessions/{session_id}/sections/methodology/generate")
    assert resp.status_code == 200, resp.text
    resp = client.post(f"{BASE}/sessions/{session_id}/sections/methodology/confirm")
    assert resp.status_code == 200, resp.text
    for section_id, content in (
        ("results", "结果 [cite:p1]。"),
        ("discussion", "讨论 [cite:p1] [cite:p2] [cite:p3]。"),
    ):
        resp = client.put(
            f"{BASE}/sessions/{session_id}/sections/{section_id}",
            json={"content": content},
        )
        assert resp.status_code == 200, resp.text
        resp = client.post(
            f"{BASE}/sessions/{session_id}/sections/{section_id}/confirm"
        )
        assert resp.status_code == 200, resp.text
    resp = client.post(f"{BASE}/sessions/{session_id}/assemble")
    assert resp.status_code == 200, resp.text
    return session_id


def test_export_before_assemble_returns_409(env):
    client = env["client"]
    session_id = _create_session(client, env)
    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "apa", "format": "markdown"},
    )
    assert resp.status_code == 409
    assert "尚未汇编" in resp.json()["detail"]


def test_export_markdown_apa(env):
    client = env["client"]
    session_id = _prepare_assembled(client, env)
    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "apa", "format": "markdown"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["filename"].endswith(".md")
    assert data["mime"].startswith("text/markdown")
    assert data["style"] == "apa"
    assert data["format"] == "markdown"
    assert data["reference_count"] == 3
    assert data["unknown_keys"] == []

    text = base64.b64decode(data["content_base64"]).decode("utf-8")
    assert "(Zhang, 2020)" in text
    assert "## References" in text
    assert "Alice Zhang (2020). Paper p1." in text
    assert "Bo Li, & Chen Wu (2021). Paper p2." in text
    assert "[cite:" not in text


def test_export_docx_ieee(env):
    client = env["client"]
    session_id = _prepare_assembled(client, env)
    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "ieee", "format": "docx"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["filename"].endswith(".docx")
    assert "wordprocessingml" in data["mime"]
    assert data["style"] == "ieee"
    assert data["format"] == "docx"
    assert data["reference_count"] == 3

    raw = base64.b64decode(data["content_base64"])
    assert raw[:2] == b"PK"
    doc = Document(io.BytesIO(raw))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "LLM 幻觉检测综述" in full_text
    assert "[1]" in full_text
    assert "References" in full_text
    assert "Paper p1" in full_text


def test_export_defaults_to_apa_docx(env):
    client = env["client"]
    session_id = _prepare_assembled(client, env)
    resp = client.post(f"{BASE}/sessions/{session_id}/export", json={})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["style"] == "apa"
    assert data["format"] == "docx"


def test_export_latex_bundle(env):
    client = env["client"]
    session_id = _prepare_assembled(client, env)
    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "apa", "format": "latex"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["filename"].endswith(".tex")
    assert data["mime"] == "application/x-tex"
    assert data["format"] == "latex"
    assert data["reference_count"] == 3
    tex = base64.b64decode(data["content_base64"]).decode("utf-8")
    assert "\\documentclass{article}" in tex
    assert "\\cite{" in tex
    assert "filecontents*" in tex
    assert "\\bibliography{references}" in tex


def test_export_reports_unknown_keys(env):
    client = env["client"]
    session_id = _prepare_assembled(client, env)
    repo = env["writing_repo"]
    session = repo.get(uuid.UUID(session_id))
    updated = dataclasses.replace(session, draft="正文 [cite:p1] 与 [cite:ghost]。")
    repo.update_session(updated)

    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "ieee", "format": "markdown"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["unknown_keys"] == ["ghost"]
    assert data["reference_count"] == 1
    text = base64.b64decode(data["content_base64"]).decode("utf-8")
    assert "[cite:ghost]" in text
    assert "[1]" in text


def test_export_invalid_style_and_format(env):
    client = env["client"]
    session_id = _prepare_assembled(client, env)
    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "mla", "format": "markdown"},
    )
    assert resp.status_code == 400
    assert "不支持的引文格式" in resp.json()["detail"]
    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "apa", "format": "pdf"},
    )
    assert resp.status_code == 400
    assert "不支持的导出格式" in resp.json()["detail"]


def test_render_docx_inline_styles():
    raw = render_docx(
        "# 标题\n\n正文 **加粗** 和 *斜体*。\n\n## References\n\n[1] Entry"
    )
    doc = Document(io.BytesIO(raw))
    texts = [p.text for p in doc.paragraphs]
    assert "标题" in texts
    assert any(p.style.name.startswith("Heading") for p in doc.paragraphs)
    body = next(p for p in doc.paragraphs if p.text.startswith("正文"))
    assert body.text == "正文 加粗 和 斜体。"
    assert any(run.bold and run.text == "加粗" for run in body.runs)
    assert any(run.italic and run.text == "斜体" for run in body.runs)
    assert "References" in texts
    assert "[1] Entry" in texts


def test_import_draft_creates_assembled_session(env):
    client = env["client"]
    resp = client.post(
        f"{BASE}/sessions/import",
        json={
            "workspace_path": env["workspace"],
            "workspace_id": "project-x",
            "draft": "# 我的已有稿件\n\n正文第一段 [cite:p1]。",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "assembled"
    assert data["title"] == "我的已有稿件"
    assert data["draft"].startswith("# 我的已有稿件")
    assert data["sections"] == []
    assert data["outline"] is None
    assert data["template_id"] is None

    listed = client.get(
        f"{BASE}/sessions", params={"workspace_path": env["workspace"]}
    )
    assert listed.status_code == 200
    assert any(item["id"] == data["id"] for item in listed.json())


def test_import_draft_rejects_empty_content(env):
    client = env["client"]
    resp = client.post(
        f"{BASE}/sessions/import",
        json={"workspace_path": env["workspace"], "draft": "   "},
    )
    assert resp.status_code == 400
    assert "稿件内容不能为空" in resp.json()["detail"]


def test_import_draft_title_derivation(env):
    client = env["client"]
    resp = client.post(
        f"{BASE}/sessions/import",
        json={"workspace_path": env["workspace"], "draft": "纯文本第一行是标题\n第二行"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "纯文本第一行是标题"

    resp = client.post(
        f"{BASE}/sessions/import",
        json={
            "workspace_path": env["workspace"],
            "title": "手动标题",
            "draft": "# 正文标题\n\n内容",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "手动标题"


def test_export_imported_draft_without_passport(env):
    client = env["client"]
    resp = client.post(
        f"{BASE}/sessions/import",
        json={
            "workspace_path": env["workspace"],
            "draft": "# 导入稿\n\n正文 [cite:ghost]。",
        },
    )
    assert resp.status_code == 200, resp.text
    session_id = resp.json()["id"]

    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "apa", "format": "markdown"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["reference_count"] == 0
    assert data["unknown_keys"] == ["ghost"]
    text = base64.b64decode(data["content_base64"]).decode("utf-8")
    assert "[cite:ghost]" in text
    assert "## References" not in text


def test_export_imported_draft_with_passport(env):
    client = env["client"]
    resp = client.post(
        f"{BASE}/sessions/import",
        json={
            "workspace_path": env["workspace"],
            "passport_dir": env["passport_dir"],
            "draft": "正文 [cite:p1]。",
        },
    )
    assert resp.status_code == 200, resp.text
    session_id = resp.json()["id"]

    resp = client.post(
        f"{BASE}/sessions/{session_id}/export",
        json={"style": "apa", "format": "markdown"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["reference_count"] == 1
    assert data["unknown_keys"] == []
    text = base64.b64decode(data["content_base64"]).decode("utf-8")
    assert "(Zhang, 2020)" in text
    assert "Alice Zhang (2020). Paper p1." in text
