# backend/tests/unit/test_literature_pipeline_transactions.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线事务 — 单元 + 契约测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.literature.pipeline.step_models import PipelineError
from backend.literature.pipeline.transactions import prepare, read_request
from backend.literature.run_store import create_run, write_json


def _make_run(tmp_path: Path, topic: str = "test topic") -> Path:
    """创建带 contract_version 的 run_dir。"""
    run = create_run(tmp_path, topic=topic, site_id="xueshu789")
    return run.run_dir


# ── Step 4: transactions.prepare ─────────────────────────────


def test_prepare_writes_request_and_prompt(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req = prepare(rd, "search")
    assert req.stage == "search"
    assert req.request_id.startswith("lit-")
    assert req.prompt_path == "provenance/search/prompt.md"
    assert (rd / "provenance" / "search" / "request.json").is_file()
    assert (rd / "provenance" / "search" / "prompt.md").is_file()


def test_prepare_idempotent_when_inputs_unchanged(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req1 = prepare(rd, "search")
    req2 = prepare(rd, "search")
    assert req1.request_id == req2.request_id


def test_prepare_new_request_id_when_inputs_change(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req1 = prepare(rd, "search")
    write_json(rd / "scope.json", {"answer": "聚焦 Y"})
    req2 = prepare(rd, "search")
    assert req1.request_id != req2.request_id


def test_prepare_raises_when_input_missing(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError, match="missing_input"):
        prepare(rd, "search")


def test_read_request_returns_none_when_missing(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert read_request(rd, "search") is None


def test_read_request_returns_written_request(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    loaded = read_request(rd, "search")
    assert loaded is not None
    assert loaded.request_id == req.request_id
