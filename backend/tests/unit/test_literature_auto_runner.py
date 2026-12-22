# backend/tests/unit/test_literature_auto_runner.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""LLM 步骤自动执行器（auto_runner）+ /auto 端点测试。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.literature.pipeline.auto_runner import (
    MAX_AUTO_STEPS,
    build_stage_messages,
    parse_stage_result,
    run_auto,
)
from backend.literature.pipeline.navigator import next_step
from backend.literature.pipeline.transactions import prepare, record
from backend.literature.router import create_literature_router
from backend.literature.run_store import create_run, write_json

BASE = "/api/v1/literature-runs"
_RID_RE = re.compile(r"request_id: (lit-[^\s]+)")


def _make_run(tmp_path: Path) -> Path:
    run = create_run(tmp_path, topic="auto topic", site_id="xueshu789")
    return run.run_dir


def _paper(key: str) -> dict:
    return {
        "paper_key": key,
        "title": f"Title {key}",
        "authors": ["A"],
        "year": "2024",
        "venue": "V",
        "doi": "",
        "url": "",
    }


def _search_artifacts() -> dict:
    return {
        "query_log.jsonl": [{"query": "q", "site_id": "s", "result_count": 1}],
        "papers.jsonl": [_paper("p1"), _paper("p2")],
    }


def _rid_from_messages(messages) -> str:
    match = _RID_RE.search(messages[0]["content"])
    assert match is not None
    return match.group(1)


class _OkLLM:
    """从 system 消息取 request_id，返回合法 search 结果。"""

    async def __call__(self, messages):
        rid = _rid_from_messages(messages)
        return json.dumps(
            {"request_id": rid, "artifacts": _search_artifacts()}
        )


# ── build_stage_messages ────────────────────────────────────


def test_build_stage_messages_includes_prompt_inputs_and_protocol(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    request = prepare(rd, "search")
    messages = build_stage_messages(rd, "search", request)
    assert len(messages) == 2
    system = messages[0]["content"]
    assert request.request_id in system
    assert "search" in system
    assert "query_log.jsonl" in system
    user = messages[1]["content"]
    assert "## 提示词" in user
    assert "聚焦 X" in user  # scope.json 输入内容
    assert "输入文件：scope.json" in user


def test_build_stage_messages_truncates_long_inputs(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "x" * 500})
    request = prepare(rd, "search")
    messages = build_stage_messages(rd, "search", request, max_input_chars=50)
    user = messages[1]["content"]
    assert "已截断" in user


# ── parse_stage_result ──────────────────────────────────────


def test_parse_stage_result_fenced_and_missing_request_id_filled() -> None:
    raw = '```json\n{"artifacts": {"papers.jsonl": []}}\n```'
    payload, err = parse_stage_result(raw, "lit-1")
    assert err is None
    assert payload == {"request_id": "lit-1", "artifacts": {"papers.jsonl": []}}


def test_parse_stage_result_mismatched_request_id_rejected() -> None:
    raw = json.dumps({"request_id": "lit-OTHER", "artifacts": {}})
    payload, err = parse_stage_result(raw, "lit-1")
    assert payload is None
    assert err is not None
    assert err.startswith("request_id_mismatch")


def test_parse_stage_result_non_json_or_bad_shape() -> None:
    assert parse_stage_result("not json", "lit-1")[1].startswith("parse_error")
    assert parse_stage_result("[1,2]", "lit-1")[1].startswith("parse_error")
    assert parse_stage_result(
        '{"artifacts": 3}', "lit-1"
    )[1].startswith("parse_error")


# ── run_auto ─────────────────────────────────────────────────


def test_run_auto_stops_on_user_step(tmp_path: Path) -> None:
    import asyncio

    rd = _make_run(tmp_path)
    result = asyncio.run(run_auto(rd, _OkLLM(), max_steps=2))
    assert result["steps"] == []
    assert result["stopped_reason"] == "user_step_required"
    assert result["next"]["kind"] == "user_step"


def test_run_auto_executes_llm_step_end_to_end(tmp_path: Path) -> None:
    import asyncio

    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    result = asyncio.run(run_auto(rd, _OkLLM(), max_steps=1))
    assert result["stopped_reason"] == "max_steps"
    assert result["steps"] == [
        {
            "stage": "search",
            "kind": "llm",
            "code": "ok",
            "ok": True,
            "findings": [],
            "degraded": False,
        }
    ]
    assert result["next"]["stage"] == "evidence"
    assert (rd / "papers.jsonl").is_file()


def test_run_auto_stops_on_parse_error(tmp_path: Path) -> None:
    import asyncio

    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})

    async def bad(messages):
        return "这不是 JSON"

    result = asyncio.run(run_auto(rd, bad, max_steps=2))
    assert result["stopped_reason"] == "parse_error"
    assert result["steps"][0]["code"] == "parse_error"
    assert result["next"]["stage"] == "search"


def test_run_auto_stops_on_request_id_mismatch(tmp_path: Path) -> None:
    import asyncio

    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})

    async def wrong_rid(messages):
        return json.dumps({"request_id": "lit-WRONG", "artifacts": {}})

    result = asyncio.run(run_auto(rd, wrong_rid, max_steps=1))
    assert result["stopped_reason"] == "request_id_mismatch"
    assert result["steps"][0]["code"] == "request_id_mismatch"
    assert next_step(rd).stage == "search"  # 未发布任何产物


def test_run_auto_runs_command_stage(tmp_path: Path) -> None:
    import asyncio

    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    request = prepare(rd, "search")
    outcome = record(
        rd,
        "search",
        {"request_id": request.request_id, "artifacts": _search_artifacts()},
    )
    assert outcome.ok
    (rd / "evidence.jsonl").write_text(
        "\n".join(
            [
                '{"evidence_id": "ev-1", "paper_key": "p1", "kind": "finding", "text": "a"}',
                '{"evidence_id": "ev-2", "paper_key": "p2", "kind": "finding", "text": "b"}',
                '{"evidence_id": "ev-3", "paper_key": "p1", "kind": "quote", "text": "c"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    write_json(
        rd / "outline.json",
        {
            "title": "T",
            "sections": [
                {"id": "intro", "title": "引言", "summary": "s", "source_keys": ["p1"]}
            ],
        },
    )
    (rd / "draft_sections").mkdir(parents=True, exist_ok=True)
    (rd / "draft_sections" / "intro.md").write_text(
        "## 引言\n\n正文 [cite:p1]", encoding="utf-8"
    )
    assert next_step(rd).stage == "assemble"
    result = asyncio.run(run_auto(rd, _OkLLM(), max_steps=1))
    assert result["stopped_reason"] == "max_steps"
    assert result["steps"][0]["kind"] == "command"
    assert result["steps"][0]["code"] == "ok"
    assert result["next"]["stage"] == "gates"


def test_run_auto_rejects_out_of_range_max_steps(tmp_path: Path) -> None:
    import asyncio

    rd = _make_run(tmp_path)
    with pytest.raises(ValueError, match="max_steps"):
        asyncio.run(run_auto(rd, _OkLLM(), max_steps=0))
    with pytest.raises(ValueError, match="max_steps"):
        asyncio.run(run_auto(rd, _OkLLM(), max_steps=MAX_AUTO_STEPS + 1))


def test_run_auto_stops_with_run_locked_reason(tmp_path: Path) -> None:
    """锁被外部持有 → prepare 抛 run_locked → stopped_reason 明确为 run_locked。"""
    import asyncio

    from backend.literature.run_lock import acquire_run_lock

    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    result = None
    with acquire_run_lock(rd, pid=999999):
        result = asyncio.run(run_auto(rd, _OkLLM(), max_steps=1))
    assert result is not None
    assert result["stopped_reason"] == "run_locked"
    assert result["steps"][0]["code"] == "run_locked"
    assert result["steps"][0]["ok"] is False


# ── /auto 端点 ──────────────────────────────────────────────


class _FakeChatClient:
    async def chat(self, messages):
        rid = _rid_from_messages(messages)
        return SimpleNamespace(
            content=json.dumps(
                {"request_id": rid, "artifacts": _search_artifacts()}
            )
        )


def _make_client(provider=None) -> TestClient:
    app = FastAPI()
    app.include_router(create_literature_router(llm_provider=provider))
    return TestClient(app)


def _create_run_http(client: TestClient, workspace: Path) -> str:
    resp = client.post(
        BASE,
        json={
            "workspace_path": str(workspace),
            "topic": "LLM 幻觉检测",
            "site_id": "test-site",
        },
    )
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    resp = client.post(
        f"{BASE}/{run_id}/scope",
        json={"workspace_path": str(workspace), "answer": "范围"},
    )
    assert resp.status_code == 200, resp.text
    return run_id


def test_auto_endpoint_returns_503_without_llm(tmp_path: Path) -> None:
    client = _make_client(None)
    run_id = _create_run_http(client, tmp_path)
    resp = client.post(
        f"{BASE}/{run_id}/auto",
        json={"workspace_path": str(tmp_path), "max_steps": 1},
    )
    assert resp.status_code == 503


def test_auto_endpoint_runs_search_step(tmp_path: Path) -> None:
    client = _make_client(lambda: _FakeChatClient())
    run_id = _create_run_http(client, tmp_path)
    resp = client.post(
        f"{BASE}/{run_id}/auto",
        json={"workspace_path": str(tmp_path), "max_steps": 1},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["steps"][0]["stage"] == "search"
    assert body["steps"][0]["code"] == "ok"
    assert body["next"]["stage"] == "evidence"


def test_auto_endpoint_validates_max_steps(tmp_path: Path) -> None:
    client = _make_client(lambda: _FakeChatClient())
    run_id = _create_run_http(client, tmp_path)
    resp = client.post(
        f"{BASE}/{run_id}/auto",
        json={"workspace_path": str(tmp_path), "max_steps": 99},
    )
    assert resp.status_code == 400
