"""新颖性核验（Scoop Check）测试：词项解析 / overlap / 双通道窗 / 降级 / 路由。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_ideation.models import IdeationSession, RQBrief, UserIntent
from backend.research_ideation.novelty_check import (
    CollisionCandidate,
    NoveltyQueryTerms,
    build_delta,
    compute_level,
    deterministic_query_terms,
    filter_and_score,
    level_label,
    parse_query_terms,
    run_novelty_check,
    score_overlap,
)
from backend.research_ideation.router import create_ideation_router
from backend.research_ideation.store import IdeationSessionRepository

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)  # noqa: UP017 — py38 兼容
TERMS = NoveltyQueryTerms(
    signature_terms=("retrieval augmented generation", "graph memory"),
    alias_terms=("memory graph",),
    axes=(("core_mechanism", "图记忆检索增强"),),
)


def test_parse_query_terms_valid_and_fenced():
    raw = json.dumps(
        {
            "axes": {"problem_framing": "p", "core_mechanism": "c"},
            "signature_terms": ["retrieval augmented generation", "graph memory", "graph memory"],
            "alias_terms": ["memory graph"],
        },
        ensure_ascii=False,
    )
    terms = parse_query_terms(raw)
    assert terms is not None
    assert terms.signature_terms == ("retrieval augmented generation", "graph memory")
    assert terms.alias_terms == ("memory graph",)
    assert dict(terms.axes)["core_mechanism"] == "c"

    fenced = "```json\n" + raw + "\n```"
    assert parse_query_terms(fenced) == terms


def test_parse_query_terms_rejects_invalid():
    assert parse_query_terms("not json") is None
    assert parse_query_terms(json.dumps({"signature_terms": [], "alias_terms": []})) is None


def test_deterministic_query_terms_falls_back_to_concepts():
    terms = deterministic_query_terms("研究 A", ["概念一", "概念二"])
    assert terms.signature_terms == ("概念一", "概念二")
    only_q = deterministic_query_terms("独自的研究问题", [])
    assert only_q.signature_terms == ("独自的研究问题",)


def test_score_overlap_levels():
    candidate = CollisionCandidate(
        title="Retrieval augmented generation with graph memory", year=2026
    )
    assert score_overlap(TERMS, candidate) == 2  # 命中两个 signature 词；alias 不在文本中
    exact = CollisionCandidate(title="graph memory", year=2026)
    assert score_overlap(TERMS, exact, "signature") == 4
    none = CollisionCandidate(title="unrelated topic", year=2026)
    assert score_overlap(TERMS, none) == 0
    # alias 通道只用 alias 词项
    alias_only = CollisionCandidate(
        title="A survey of memory graph methods", year=2024
    )
    assert score_overlap(TERMS, alias_only, "alias") == 1
    assert score_overlap(TERMS, alias_only, "signature") == 0


def test_compute_level_and_label():
    assert compute_level([]) == 5
    assert compute_level([0, 1]) == 4
    assert compute_level([2, 4]) == 1
    assert level_label(5) == "no_overlap"
    assert level_label(1) == "full_overlap"
    assert level_label(None) == "unverified"


def test_filter_and_score_double_channel_windows():
    candidates = [
        # 近 6 个月：signature 通道
        CollisionCandidate(title="graph memory for agents", year=2026, month=6),
        # 30 个月：alias 通道（alias 词项可命中）
        CollisionCandidate(title="memory graph survey", year=2024, month=6),
        # 超过 48 个月：丢弃
        CollisionCandidate(title="graph memory ancient", year=2020, month=1),
        # 无日期：保留
        CollisionCandidate(title="graph memory undated"),
        # 0 overlap：丢弃
        CollisionCandidate(title="completely unrelated", year=2026, month=11),
    ]
    scored = filter_and_score(candidates, TERMS, NOW)
    titles = [c.title for c in scored]
    assert "graph memory for agents" in titles
    assert "memory graph survey" in titles
    assert "graph memory undated" in titles
    assert "graph memory ancient" not in titles
    assert "completely unrelated" not in titles
    channels = {c.title: c.channel for c in scored}
    assert channels["graph memory for agents"] == "signature"
    assert channels["memory graph survey"] == "alias"
    assert channels["graph memory undated"] == "undated"
    # 排序按 overlap 降序
    overlaps = [c.overlap for c in scored]
    assert overlaps == sorted(overlaps, reverse=True)


def test_build_delta_mentions_top_prior():
    findings = [
        CollisionCandidate(title="graph memory for agents", year=2026, overlap=2)
    ]
    delta = build_delta(TERMS, findings)
    assert "graph memory for agents" in delta
    assert "overlap=2/4" in delta
    assert "图记忆检索增强" in delta


def test_run_novelty_check_with_llm_and_search():
    async def llm(prompt: str) -> str:
        assert "研究问题" in prompt
        return json.dumps(
            {
                "axes": {"core_mechanism": "图记忆检索增强"},
                "signature_terms": ["graph memory"],
                "alias_terms": ["memory graph"],
            }
        )

    def search(terms: NoveltyQueryTerms):
        assert terms.signature_terms == ("graph memory",)
        return [
            {"title": "graph memory for agents", "year": 2026, "month": 9, "source": "fake"},
            {"title": "unrelated", "year": 2026, "month": 9},
        ]

    report = asyncio.run(
        run_novelty_check(
            "图记忆增强的检索生成",
            ["graph memory"],
            llm_call=llm,
            search_fn=search,
            now=NOW,
        )
    )
    assert report.status == "checked"
    assert report.level == 4
    assert report.level_label == "low_overlap"
    assert report.max_overlap == 1
    assert [c.title for c in report.candidates] == ["graph memory for agents"]
    assert "graph memory for agents" in report.delta
    data = report.to_dict()
    assert data["status"] == "checked"
    assert data["terms"]["signature_terms"] == ["graph memory"]


def test_run_novelty_check_degrades_when_no_search():
    report = asyncio.run(
        run_novelty_check("研究问题", ["概念A"], search_fn=None, now=NOW)
    )
    assert report.status == "unverified"
    assert report.level is None
    assert any("no_search" in reason for reason in report.reasons)


def test_run_novelty_check_degrades_on_empty_results_and_search_error():
    def empty_search(terms):
        return []

    report = asyncio.run(
        run_novelty_check("研究问题", ["概念A"], search_fn=empty_search, now=NOW)
    )
    assert report.status == "unverified"
    assert any("no_candidates" in reason for reason in report.reasons)

    def broken_search(terms):
        raise RuntimeError("network down")

    failed = asyncio.run(
        run_novelty_check("研究问题", ["概念A"], search_fn=broken_search, now=NOW)
    )
    assert failed.status == "unverified"
    assert any("search_error" in reason for reason in failed.reasons)


def test_run_novelty_check_llm_error_falls_back_to_deterministic():
    async def broken_llm(prompt: str) -> str:
        raise RuntimeError("llm down")

    def search(terms: NoveltyQueryTerms):
        assert terms.signature_terms == ("概念A",)
        return [{"title": "关于概念A的研究", "year": 2026, "month": 11}]

    report = asyncio.run(
        run_novelty_check(
            "研究问题", ["概念A"], llm_call=broken_llm, search_fn=search, now=NOW
        )
    )
    assert report.status == "checked"
    assert any("llm_error" in reason for reason in report.reasons)
    assert report.candidates
    assert report.candidates[0].title == "关于概念A的研究"


# ── Router tests ───────────────────────────────────────────────────────


def _make_session(with_brief: bool) -> IdeationSession:
    brief = (
        RQBrief(
            research_question="图记忆增强检索",
            hypotheses=(),
            key_concepts=("graph memory",),
            method_hints=(),
            seed_literature=(),
            user_intent="exploratory",
        )
        if with_brief
        else None
    )
    return IdeationSession(
        id=uuid.uuid4(),
        workspace_id=None,
        status=UserIntent.BRIEF_READY if with_brief else UserIntent.EXPLORING,
        initial_direction="方向",
        turns=(),
        brief=brief,
    )


def _make_client(session: IdeationSession, search_fn):
    repo = MagicMock(spec=IdeationSessionRepository)
    repo.get.return_value = session
    agent = MagicMock()
    agent.llm_client = None
    app = FastAPI()
    app.include_router(
        create_ideation_router(lambda: repo, lambda: agent, search_fn=search_fn)
    )
    return TestClient(app)


def test_router_novelty_check_checked():
    session = _make_session(with_brief=True)

    def search(terms: NoveltyQueryTerms):
        return [{"title": "graph memory survey", "year": 2026, "month": 11}]

    client = _make_client(session, search)
    resp = client.post(
        "/api/v1/research-ideation/novelty-check",
        json={"session_id": str(session.id)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "checked"
    assert data["level"] is not None
    assert "reasons" in data


def test_router_novelty_check_requires_brief():
    session = _make_session(with_brief=False)
    client = _make_client(session, lambda terms: [])
    resp = client.post(
        "/api/v1/research-ideation/novelty-check",
        json={"session_id": str(session.id)},
    )
    assert resp.status_code == 409
    assert "RQ Brief" in resp.json()["detail"]


def test_router_novelty_check_bad_session_id():
    session = _make_session(with_brief=True)
    client = _make_client(session, lambda terms: [])
    resp = client.post(
        "/api/v1/research-ideation/novelty-check",
        json={"session_id": "not-a-uuid"},
    )
    assert resp.status_code == 400


def test_score_overlap_short_ascii_terms_use_word_boundary():
    terms = NoveltyQueryTerms(signature_terms=("AI",), alias_terms=())
    assert score_overlap(terms, CollisionCandidate(title="training data pipeline")) == 0
    assert score_overlap(terms, CollisionCandidate(title="an AI system for X")) == 1


def test_filter_empty_channel_falls_back_to_all_terms():
    terms = NoveltyQueryTerms(signature_terms=("graph memory",), alias_terms=())
    candidates = [CollisionCandidate(title="graph memory survey", year=2024, month=6)]
    scored = filter_and_score(candidates, terms, NOW)
    assert [c.title for c in scored] == ["graph memory survey"]
    assert scored[0].channel == "alias"
    assert scored[0].overlap == 1


def test_filter_alias_only_terms_score_recent_candidates():
    terms = NoveltyQueryTerms(signature_terms=(), alias_terms=("memory graph",))
    candidates = [
        CollisionCandidate(title="memory graph survey", year=2026, month=10)
    ]
    scored = filter_and_score(candidates, terms, NOW)
    assert [c.title for c in scored] == ["memory graph survey"]
    assert scored[0].channel == "signature"


def test_filter_missing_month_treated_as_recent():
    terms = NoveltyQueryTerms(signature_terms=("graph memory",), alias_terms=())
    candidates = [CollisionCandidate(title="graph memory 2026", year=2026, month=None)]
    scored = filter_and_score(candidates, terms, NOW)
    assert [c.channel for c in scored] == ["signature"]
