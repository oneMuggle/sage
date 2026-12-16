"""单环节大纲生成端点（POST /api/v1/research-writing/standalone/outline）测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.literature.models import PaperRecord
from backend.research_writing.outline import OutlineArchitect
from backend.research_writing.router import create_writing_router

BASE = "/api/v1/research-writing"
STANDALONE = f"{BASE}/standalone/outline"


def _outline_json() -> str:
    return json.dumps(
        {
            "title": "单环节大纲",
            "sections": [
                {
                    "id": "methodology",
                    "title": "方法",
                    "summary": "介绍方法",
                    "source_keys": ["p1"],
                },
                {
                    "id": "results",
                    "title": "结果",
                    "summary": "报告结果",
                    "source_keys": ["p1", "ghost"],
                },
            ],
        },
        ensure_ascii=False,
    )


class _ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        return SimpleNamespace(content=self.responses.pop(0))


def _client(agent_factory, provider=None) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_writing_router(
            lambda: None,
            lambda: None,
            agent_factory,
            standalone_papers_provider=provider,
        )
    )
    return TestClient(app)


def _post(client: TestClient, **body):
    return client.post(STANDALONE, json=body)


def test_standalone_outline_with_explicit_template_and_project_pool():
    llm = _ScriptedLLM([_outline_json()])
    provider_calls = []

    async def provider(project_id):
        provider_calls.append(project_id)
        return (
            [PaperRecord(paper_key="p1", title="Paper p1")],
            [{"text": "claim 文本", "verdict": "supported"}],
            {"outline": "hint"},
        )

    client = _client(lambda: OutlineArchitect(llm), provider=provider)
    resp = _post(
        client,
        research_question="LLM 幻觉检测综述",
        template_id="imrad",
        project_id="proj-1",
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["title"] == "单环节大纲"
    assert data["template_id"] == "imrad"
    assert data["paper_count"] == 1
    assert data["rejected_keys"] == ["ghost"]
    first, second = data["sections"]
    assert first["source_keys"] == ["p1"]
    assert second["source_keys"] == ["p1"]
    assert provider_calls == ["proj-1"]
    prompt = llm.calls[0][-1]["content"]
    assert "Paper p1" in prompt
    assert "claim 文本" in prompt
    assert "hint" in prompt


def test_standalone_outline_auto_selects_template():
    llm = _ScriptedLLM([json.dumps({"template_id": "imrad"}), _outline_json()])
    client = _client(lambda: OutlineArchitect(llm))
    resp = _post(client, research_question="我的研究问题")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["template_id"] == "imrad"
    assert data["paper_count"] == 0
    assert len(llm.calls) == 2


def test_standalone_outline_rejects_empty_question():
    client = _client(lambda: OutlineArchitect(_ScriptedLLM([])))
    resp = _post(client, research_question="   ")
    assert resp.status_code == 400


def test_standalone_outline_rejects_unknown_template():
    client = _client(lambda: OutlineArchitect(_ScriptedLLM([])))
    resp = _post(client, research_question="问题", template_id="nope")
    assert resp.status_code == 400


def test_standalone_outline_without_project_uses_empty_pool():
    called = []

    async def provider(project_id):
        called.append(project_id)
        return ([PaperRecord(paper_key="p1", title="Paper p1")], [], None)

    llm = _ScriptedLLM([_outline_json()])
    client = _client(lambda: OutlineArchitect(llm), provider=provider)
    resp = _post(client, research_question="问题", template_id="imrad")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["paper_count"] == 0
    assert called == []
    # 无文献池：池外 key 全被过滤
    assert data["sections"][0]["source_keys"] == []
    assert data["rejected_keys"] == ["ghost", "p1"]


def test_standalone_outline_provider_failure_falls_back_to_empty_pool():
    async def provider(project_id):
        raise RuntimeError("passport 损坏")

    llm = _ScriptedLLM([_outline_json()])
    client = _client(lambda: OutlineArchitect(llm), provider=provider)
    resp = _post(
        client, research_question="问题", template_id="imrad", project_id="proj-1"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["paper_count"] == 0


def test_standalone_outline_invalid_llm_json_returns_422():
    llm = _ScriptedLLM(["not json"])
    client = _client(lambda: OutlineArchitect(llm))
    resp = _post(client, research_question="问题", template_id="imrad")
    assert resp.status_code == 422


def test_standalone_outline_invalid_section_id_returns_422():
    """LLM 返回合法 JSON 但 section id 非法 → 422（而不是 500）。"""
    llm = _ScriptedLLM(
        [
            json.dumps(
                {
                    "title": "T",
                    "sections": [
                        {
                            "id": "1. Introduction",
                            "title": "引言",
                            "summary": "",
                            "source_keys": [],
                        }
                    ],
                },
                ensure_ascii=False,
            )
        ]
    )
    client = _client(lambda: OutlineArchitect(llm))
    resp = _post(client, research_question="问题", template_id="imrad")
    assert resp.status_code == 422


def test_standalone_outline_llm_unavailable_503():
    def factory():
        raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")

    client = _client(factory)
    resp = _post(client, research_question="问题", template_id="imrad")
    assert resp.status_code == 503
