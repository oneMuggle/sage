"""定稿演示文稿（汇报 / 海报 PPT）测试：prompt / 解析 / LLM 抽取 / PPTX 构建 / 路由。"""

from __future__ import annotations

import base64
import dataclasses
import json
import uuid
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.research_pipeline.handoff import validate_stage_kind
from backend.research_writing.presentation import (
    MAX_BULLET_CHARS,
    MAX_BULLETS,
    MAX_NOTES_CHARS,
    PPTX_MIME,
    PresentationParseError,
    build_pptx_from_outline,
    build_presentation_messages,
    generate_presentation_outline,
    normalize_presentation_kind,
    parse_presentation_outline,
    presentation_filename,
)
from backend.research_writing.router import create_writing_router
from backend.research_writing.store import WritingSessionRepository

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-writing"


def _talk_payload(slide_count: int = 4) -> dict:
    slides = [
        {
            "title": f"第{index + 1}页",
            "bullets": [f"要点{index}", "要点二"],
            "notes": f"备注{index}",
        }
        for index in range(slide_count)
    ]
    return {"title": "汇报标题", "slides": slides}


def _poster_payload() -> dict:
    return {
        "title": "海报标题",
        "slides": [
            {
                "title": "海报",
                "bullets": ["研究问题：x", "方法：y", "结果：z", "结论：w"],
                "notes": "",
            }
        ],
    }


class _ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        return SimpleNamespace(content=self.responses.pop(0))


def _slide_texts(slide) -> list:
    return [
        shape.text_frame.text
        for shape in slide.shapes
        if getattr(shape, "has_text_frame", False)
    ]


def test_normalize_presentation_kind():
    assert normalize_presentation_kind("talk") == "talk"
    assert normalize_presentation_kind(" POSTER ") == "poster"
    with pytest.raises(ValueError, match="不支持的 kind"):
        normalize_presentation_kind("slides")


def test_build_messages_talk_and_poster():
    talk = build_presentation_messages("稿件正文。", "talk")
    assert "演示文稿大纲" in talk[0]["content"]
    assert "严格 JSON" in talk[0]["content"]
    assert "稿件正文" in talk[1]["content"]

    poster = build_presentation_messages("稿件正文。", "poster")
    assert "海报" in poster[0]["content"]
    assert "恰好 1 页" in poster[0]["content"]

    with pytest.raises(ValueError, match="不支持的 kind"):
        build_presentation_messages("正文", "bad")


def test_parse_outline_valid_and_truncation():
    payload = {
        "title": " 汇报 ",
        "slides": [
            {
                "title": " 第一页 ",
                "bullets": [f"要点{i}" for i in range(12)] + [3, "  ", "补充"],
                "notes": "长备注" * 800,
            },
            {"title": "第二页", "bullets": ["补充要点"]},
            {"title": "第三页", "bullets": ["x" * 400]},
        ],
    }
    raw = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    outline = parse_presentation_outline(raw, "talk")
    assert outline["kind"] == "talk"
    assert outline["title"] == "汇报"
    assert len(outline["slides"]) == 3
    first = outline["slides"][0]
    assert first["title"] == "第一页"
    assert len(first["bullets"]) == MAX_BULLETS
    assert len(first["notes"]) == MAX_NOTES_CHARS
    assert outline["slides"][1]["bullets"] == ["补充要点"]
    assert len(outline["slides"][2]["bullets"][0]) == MAX_BULLET_CHARS

    # 标题页（首页）缺 bullets 默认空数组
    title_only = {
        "title": "t",
        "slides": [
            {"title": "标题页"},
            {"title": "内容一", "bullets": ["a"]},
            {"title": "内容二", "bullets": ["b"]},
        ],
    }
    parsed = parse_presentation_outline(json.dumps(title_only), "talk")
    assert parsed["slides"][0]["bullets"] == []


def test_parse_outline_rejects_invalid():
    with pytest.raises(PresentationParseError, match="解析失败"):
        parse_presentation_outline("not json", "talk")
    with pytest.raises(PresentationParseError, match="对象"):
        parse_presentation_outline(json.dumps(["a"]), "talk")
    with pytest.raises(PresentationParseError, match="title"):
        parse_presentation_outline(
            json.dumps({"title": " ", "slides": [1]}), "talk"
        )
    with pytest.raises(PresentationParseError, match="slides"):
        parse_presentation_outline(
            json.dumps({"title": "t", "slides": []}), "talk"
        )
    # talk 页数边界
    with pytest.raises(PresentationParseError, match="talk"):
        parse_presentation_outline(json.dumps(_talk_payload(2)), "talk")
    with pytest.raises(PresentationParseError, match="talk"):
        parse_presentation_outline(json.dumps(_talk_payload(21)), "talk")
    # poster 必须恰好 1 页
    with pytest.raises(PresentationParseError, match="poster"):
        parse_presentation_outline(json.dumps(_talk_payload(3)), "poster")
    # 单页结构错误
    bad_slide = {"title": "t", "slides": [{"title": " "}]}
    with pytest.raises(PresentationParseError, match="title"):
        parse_presentation_outline(json.dumps(bad_slide), "poster")
    bad_bullets = {"title": "t", "slides": [{"title": "页", "bullets": "bad"}]}
    with pytest.raises(PresentationParseError, match="bullets"):
        parse_presentation_outline(json.dumps(bad_bullets), "poster")
    bad_item = {"title": "t", "slides": ["bad"]}
    with pytest.raises(PresentationParseError, match="对象"):
        parse_presentation_outline(json.dumps(bad_item), "poster")
    # poster 空要点 / talk 内容页缺要点拒绝
    empty_poster = {"title": "t", "slides": [{"title": "海报"}]}
    with pytest.raises(PresentationParseError, match="poster"):
        parse_presentation_outline(json.dumps(empty_poster), "poster")
    no_bullets = _talk_payload(4)
    no_bullets["slides"][2]["bullets"] = []
    with pytest.raises(PresentationParseError, match="缺少要点"):
        parse_presentation_outline(json.dumps(no_bullets), "talk")


@pytest.mark.asyncio()
async def test_generate_outline_with_fake_llm():
    llm = _ScriptedLLM([json.dumps(_talk_payload(), ensure_ascii=False)])
    outline = await generate_presentation_outline(llm, "稿件正文。", "talk")
    assert len(outline["slides"]) == 4
    assert len(llm.calls) == 1
    assert "稿件正文" in llm.calls[0][1]["content"]

    with pytest.raises(PresentationParseError, match="解析失败"):
        await generate_presentation_outline(
            _ScriptedLLM(["not json"]), "稿件", "talk"
        )
    with pytest.raises(RuntimeError, match="空响应"):
        await generate_presentation_outline(_ScriptedLLM([""]), "稿件", "talk")

    class _BoomLLM:
        async def chat(self, messages):
            raise ConnectionError("boom")

    with pytest.raises(RuntimeError, match="生成失败"):
        await generate_presentation_outline(_BoomLLM(), "稿件", "talk")


def test_build_pptx_from_outline_roundtrip(tmp_path: Path):
    from pptx import Presentation

    outline = parse_presentation_outline(
        json.dumps(_talk_payload(4), ensure_ascii=False), "talk"
    )
    path = build_pptx_from_outline(outline, output_dir=str(tmp_path))
    assert path.exists()
    assert path.stat().st_size > 0
    prs = Presentation(str(path))
    assert len(prs.slides) == 4
    assert prs.slides[0].shapes.title.text == "第1页"
    assert prs.slides[1].shapes.title.text == "第2页"
    assert prs.slides[0].notes_slide.notes_text_frame.text == "备注0"
    assert any(
        "要点0" in text and "要点二" in text
        for text in _slide_texts(prs.slides[0])
    )

    poster_outline = parse_presentation_outline(
        json.dumps(_poster_payload(), ensure_ascii=False), "poster"
    )
    poster_path = build_pptx_from_outline(
        poster_outline, output_dir=str(tmp_path)
    )
    poster_prs = Presentation(str(poster_path))
    assert len(poster_prs.slides) == 1
    assert poster_prs.slides[0].shapes.title.text == "海报"
    poster_texts = _slide_texts(poster_prs.slides[0])
    assert any(
        "研究问题：x" in text and "结论：w" in text for text in poster_texts
    )


def test_presentation_filename_sanitizes():
    assert presentation_filename("A/B:C 标题", "talk") == "A B C 标题-slides.pptx"
    assert presentation_filename("A\x00B\x1f C", "talk") == "A B C-slides.pptx"
    assert presentation_filename("", "poster") == "presentation-poster.pptx"


@pytest.fixture()
def env(tmp_path: Path):
    database = Database(str(tmp_path / "writing.db"))
    database.init_db()
    repo = WritingSessionRepository(database)
    repo.ensure_schema()
    writer = SimpleNamespace(llm=None)
    app = FastAPI()
    app.include_router(
        create_writing_router(
            lambda: repo,
            lambda: None,
            lambda: None,
            section_writer_factory=lambda: writer,
        )
    )
    client = TestClient(app)
    return {
        "client": client,
        "repo": repo,
        "writer": writer,
        "workspace": str(tmp_path / "ws"),
    }


def _imported_session(client, env, draft: str = "# 标题\n\n正文内容。") -> dict:
    resp = client.post(
        f"{BASE}/sessions/import",
        json={"workspace_path": env["workspace"], "draft": draft},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_presentation_endpoint_talk_and_poster(env):
    from pptx import Presentation

    client = env["client"]
    writer = env["writer"]
    session = _imported_session(client, env)
    writer.llm = _ScriptedLLM(
        [json.dumps(_talk_payload(4), ensure_ascii=False)]
    )

    resp = client.post(
        f"{BASE}/sessions/{session['id']}/presentation", json={}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["kind"] == "talk"
    assert data["mime"] == PPTX_MIME
    assert data["slide_count"] == 4
    assert data["title"] == "汇报标题"
    assert data["filename"].endswith("-slides.pptx")
    prs = Presentation(BytesIO(base64.b64decode(data["content_base64"])))
    assert len(prs.slides) == 4

    writer.llm = _ScriptedLLM(
        [json.dumps(_poster_payload(), ensure_ascii=False)]
    )
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/presentation",
        json={"kind": "poster"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["kind"] == "poster"
    assert data["slide_count"] == 1
    assert data["filename"].endswith("-poster.pptx")
    poster_prs = Presentation(BytesIO(base64.b64decode(data["content_base64"])))
    assert len(poster_prs.slides) == 1
    assert poster_prs.slides[0].shapes.title.text == "海报"


def test_presentation_endpoint_errors(env):
    client = env["client"]
    writer = env["writer"]
    session = _imported_session(client, env)

    # 非法 kind → 400
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/presentation", json={"kind": "bad"}
    )
    assert resp.status_code == 400
    # 无 LLM → 503
    writer.llm = None
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/presentation", json={}
    )
    assert resp.status_code == 503
    # 解析失败 → 422
    writer.llm = _ScriptedLLM(["not json"])
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/presentation", json={}
    )
    assert resp.status_code == 422

    # LLM 异常 → 502
    class _Boom:
        async def chat(self, messages):
            raise RuntimeError("upstream down")

    writer.llm = _Boom()
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/presentation", json={}
    )
    assert resp.status_code == 502
    # 未汇编（空 draft）→ 409
    stored = env["repo"].get(uuid.UUID(session["id"]))
    env["repo"].update_session(dataclasses.replace(stored, draft=""))
    writer.llm = _ScriptedLLM(
        [json.dumps(_talk_payload(), ensure_ascii=False)]
    )
    resp = client.post(
        f"{BASE}/sessions/{session['id']}/presentation", json={}
    )
    assert resp.status_code == 409
    # 未知会话 → 404
    resp = client.post(
        f"{BASE}/sessions/{uuid.uuid4()}/presentation", json={}
    )
    assert resp.status_code == 404


def test_handoff_allows_presentation_under_finalize():
    assert validate_stage_kind("finalize", "presentation").value == "finalize"
    with pytest.raises(ValueError, match="不允许产物"):
        validate_stage_kind("ideation", "presentation")
