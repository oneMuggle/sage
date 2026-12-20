"""定稿 AI 使用声明测试：venue 归一化 / uses 派生 / 渲染 / 端点。"""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.research_writing.ai_disclosure import (
    DEFAULT_TOOL_NAME_EN,
    DEFAULT_TOOL_NAME_ZH,
    VENUE_PROFILES,
    affected_sections,
    collect_disclosure_uses,
    list_venue_options,
    normalize_venue,
    render_ai_disclosure,
)
from backend.research_writing.disclosure_router import create_ai_disclosure_router
from backend.research_writing.models import (
    SectionPlan,
    SectionState,
    SectionStatus,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
)
from backend.research_writing.router import create_writing_router
from backend.research_writing.store import WritingSessionRepository

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-writing"


def _outline() -> WritingOutline:
    return WritingOutline(
        title="论文标题",
        sections=(
            SectionPlan(
                id="intro",
                title="引言",
                summary="研究背景",
                source_keys=("p1",),
                order=0,
            ),
            SectionPlan(
                id="methods",
                title="方法",
                summary="研究方法",
                source_keys=("p1",),
                order=1,
            ),
        ),
    )


def _session(**overrides) -> WritingSession:
    base = WritingSession(
        id=uuid.uuid4(),
        workspace_id="project-1",
        workspace_path="/ws",
        ideation_session_id=None,
        passport_dir=None,
        template_id="imrad",
        title="论文标题",
        status=WritingSessionStatus.ASSEMBLED,
        outline=None,
        sections=(),
        draft="",
    )
    return dataclasses.replace(base, **overrides)


def _store_session(repo: WritingSessionRepository, **overrides) -> WritingSession:
    session = _session(**overrides)
    repo.create(session)
    for state in session.sections:
        repo.update_section(session.id, state)
    repo.update_session(session)
    return session


def test_venue_profiles_cover_common_list_and_aliases():
    keys = [profile.key for profile in VENUE_PROFILES]
    assert keys[0] == "generic"
    assert len(keys) == 16  # 15 个 venue + 通用
    for expected in (
        "nature",
        "science",
        "ieee",
        "elsevier",
        "icmje",
        "jama",
        "bmj",
        "nejm",
        "plos",
        "frontiers",
        "iclr",
        "neurips",
        "acl",
        "zhhlzzs",
        "eyescience",
    ):
        assert expected in keys

    assert normalize_venue("Nature") == "nature"
    assert normalize_venue("  the lancet ") == "elsevier"
    assert normalize_venue("EMNLP") == "acl"
    assert normalize_venue("中华护理杂志社") == "zhhlzzs"
    assert normalize_venue("国际眼科杂志") == "eyescience"
    with pytest.raises(ValueError, match="不支持的 venue"):
        normalize_venue("unknown-venue")
    with pytest.raises(ValueError, match="venue 必填"):
        normalize_venue("   ")

    options = list_venue_options()
    assert options[0]["key"] == "generic"
    assert {option["language"] for option in options} == {"en", "zh"}


def test_collect_disclosure_uses_from_session_and_artifacts():
    assert collect_disclosure_uses(_session()) == ()

    rich = _session(
        outline=_outline(),
        sections=(
            SectionState(
                section_id="intro",
                position=0,
                status=SectionStatus.REVIEWED,
                content="引言正文",
            ),
        ),
        bilingual_abstract={"zh": {"abstract": "x"}},
        style_profile={"sample_count": 1},
    )
    assert collect_disclosure_uses(rich) == (
        "outline",
        "drafting",
        "bilingual_abstract",
        "style_profile",
    )

    artifacts = [
        SimpleNamespace(kind=kind)
        for kind in (
            "passport",
            "review_report",
            "revision_delta",
            "integrity_report",
            "presentation",
            "process_record",
        )
    ]
    assert collect_disclosure_uses(_session(), artifacts) == (
        "literature_search",
        "peer_review_simulation",
        "revision_assistance",
        "integrity_check",
        "presentation",
        "process_reflection",
    )


def test_affected_sections_from_outline():
    assert affected_sections(_session()) == ()
    assert affected_sections(_session(outline=_outline())) == ("引言", "方法")
    assert affected_sections(_session(outline=_outline()), max_items=1) == ("引言",)
    # 按 order 排序（即使存储顺序乱）
    unordered = WritingOutline(
        title="t",
        sections=(
            SectionPlan(
                id="methods", title="方法", summary="", source_keys=(), order=1
            ),
            SectionPlan(
                id="intro", title="引言", summary="", source_keys=(), order=0
            ),
        ),
    )
    assert affected_sections(_session(outline=unordered)) == ("引言", "方法")


@pytest.mark.parametrize(
    "profile", VENUE_PROFILES, ids=[profile.key for profile in VENUE_PROFILES]
)
def test_render_ai_disclosure_replaces_all_placeholders(profile):
    payload = render_ai_disclosure(
        ("outline", "drafting"),
        ("引言", "方法"),
        venue=profile.key,
        tool_name="MyTool 1.0",
    )
    statement = payload["statement"]
    assert "MyTool 1.0" in statement
    assert "{" not in statement
    assert "}" not in statement
    assert payload["venue"] == profile.key
    assert payload["venue_name"]
    assert payload["placement"]
    assert payload["required_elements"]
    assert payload["authorship_rule"]
    assert [use["key"] for use in payload["uses"]] == ["outline", "drafting"]


def test_render_language_defaults_and_fallbacks():
    en = render_ai_disclosure(("drafting",), (), venue="nature")
    assert DEFAULT_TOOL_NAME_EN in en["statement"]
    assert "the manuscript" in en["statement"]
    assert "section drafting assistance" in en["statement"]

    zh = render_ai_disclosure(("drafting",), (), venue="zhhlzzs")
    assert DEFAULT_TOOL_NAME_ZH in zh["statement"]
    assert "生成式人工智能技术应用声明" in zh["statement"]
    assert "分节草稿撰写" in zh["statement"]
    assert "稿件正文" in zh["statement"]
    assert zh["language"] == "zh"
    assert zh["uses"] == [{"key": "drafting", "label": "分节草稿撰写"}]

    zh2 = render_ai_disclosure(("outline",), ("引言",), venue="eyescience")
    assert "引言" in zh2["statement"]

    with pytest.raises(ValueError, match="未知的 AI 使用类别"):
        render_ai_disclosure(("weird",), (), venue="generic")


def test_render_tool_name_with_placeholder_not_resubstituted():
    payload = render_ai_disclosure(
        ("outline",), (), venue="generic", tool_name="{sections}"
    )
    assert "{sections}" in payload["statement"]


@pytest.fixture()
def env(tmp_path: Path):
    database = Database(str(tmp_path / "writing.db"))
    database.init_db()
    repo = WritingSessionRepository(database)
    repo.ensure_schema()
    app = FastAPI()
    app.include_router(
        create_writing_router(lambda: repo, lambda: None, lambda: None)
    )
    client = TestClient(app)
    return {"client": client, "repo": repo}


def test_venues_endpoint_lists_profiles(env):
    resp = env["client"].get(f"{BASE}/ai-disclosure/venues")
    assert resp.status_code == 200, resp.text
    keys = [item["key"] for item in resp.json()]
    assert len(keys) == len(VENUE_PROFILES)
    assert "generic" in keys
    assert "nature" in keys
    assert "zhhlzzs" in keys


def test_ai_disclosure_endpoint_renders_from_session_facts(env):
    session = _store_session(
        env["repo"],
        outline=_outline(),
        sections=(
            SectionState(
                section_id="intro",
                position=0,
                status=SectionStatus.REVIEWED,
                content="引言正文",
            ),
        ),
    )
    resp = env["client"].post(
        f"{BASE}/sessions/{session.id}/ai-disclosure",
        json={"venue": "nature", "tool_name": "GPT-4o"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["venue"] == "nature"
    assert data["language"] == "en"
    assert "GPT-4o" in data["statement"]
    assert "outline generation" in data["statement"]
    assert "section drafting assistance" in data["statement"]
    assert [use["key"] for use in data["uses"]] == ["outline", "drafting"]
    assert data["placement"]
    assert data["required_elements"]
    assert data["authorship_rule"]
    assert data["source_url"].startswith("https://www.nature.com")

    # 缺省 body → generic
    resp = env["client"].post(
        f"{BASE}/sessions/{session.id}/ai-disclosure", json={}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["venue"] == "generic"

    # 完全不带 body / venue 显式 null → 同样按默认 generic
    resp = env["client"].post(f"{BASE}/sessions/{session.id}/ai-disclosure")
    assert resp.status_code == 200, resp.text
    assert resp.json()["venue"] == "generic"
    resp = env["client"].post(
        f"{BASE}/sessions/{session.id}/ai-disclosure", json={"venue": None}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["venue"] == "generic"


def test_ai_disclosure_endpoint_errors(env):
    client = env["client"]
    plain = _store_session(env["repo"])
    resp = client.post(f"{BASE}/sessions/{plain.id}/ai-disclosure", json={})
    assert resp.status_code == 409

    busy = _store_session(env["repo"], outline=_outline())
    resp = client.post(
        f"{BASE}/sessions/{busy.id}/ai-disclosure", json={"venue": "bad"}
    )
    assert resp.status_code == 400

    resp = client.post(f"{BASE}/sessions/{uuid.uuid4()}/ai-disclosure", json={})
    assert resp.status_code == 404


def test_ai_disclosure_uses_artifact_lister_and_fail_open(env):
    repo = env["repo"]
    session = _store_session(repo)
    seen = []

    async def _lister(project_id):
        seen.append(project_id)
        return [
            SimpleNamespace(kind="review_report"),
            SimpleNamespace(kind="integrity_report"),
        ]

    app = FastAPI()
    app.include_router(
        create_ai_disclosure_router(lambda: repo, artifact_lister=_lister)
    )
    client = TestClient(app)

    resp = client.post(
        f"/sessions/{session.id}/ai-disclosure", json={"venue": "generic"}
    )
    assert resp.status_code == 200, resp.text
    assert seen == ["project-1"]
    keys = [use["key"] for use in resp.json()["uses"]]
    assert keys == ["peer_review_simulation", "integrity_check"]

    async def _boom(project_id):
        raise RuntimeError("db down")

    failing_app = FastAPI()
    failing_app.include_router(
        create_ai_disclosure_router(lambda: repo, artifact_lister=_boom)
    )
    failing_client = TestClient(failing_app)
    # 产物链读取失败 fail-open：只用会话事实（有 outline → 200）
    outlined = _store_session(repo, outline=_outline())
    resp = failing_client.post(
        f"/sessions/{outlined.id}/ai-disclosure", json={"venue": "generic"}
    )
    assert resp.status_code == 200, resp.text
    assert [use["key"] for use in resp.json()["uses"]] == ["outline"]
