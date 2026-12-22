# backend/tests/unit/test_literature_invalidation.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""失效传播（detect_stale_stages + navigator 回退）测试。"""
from __future__ import annotations

from pathlib import Path

from backend.literature.pipeline.commands import run_stage
from backend.literature.pipeline.invalidation import (
    MISSING_FILE_CODE,
    MODIFIED_OUTPUT_CODE,
    REQUEST_SUPERSEDED_CODE,
    STALE_CODE,
    detect_stale_stages,
)
from backend.literature.pipeline.navigator import next_step
from backend.literature.pipeline.transactions import prepare, record
from backend.literature.run_store import create_run, write_json


def _make_run(tmp_path: Path) -> Path:
    run = create_run(tmp_path, topic="inval topic", site_id="xueshu789")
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


def _record_search(rd: Path) -> None:
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req = prepare(rd, "search")
    payload = {
        "request_id": req.request_id,
        "artifacts": {
            "query_log.jsonl": [{"query": "q", "site_id": "s", "result_count": 1}],
            "papers.jsonl": [_paper("p1"), _paper("p2")],
        },
    }
    outcome = record(rd, "search", payload)
    assert outcome.code in ("ok", "idempotent")


def _write_evidence(rd: Path) -> None:
    lines = [
        '{"evidence_id": "ev-1", "paper_key": "p1", "kind": "finding", "text": "a"}',
        '{"evidence_id": "ev-2", "paper_key": "p2", "kind": "finding", "text": "b"}',
        '{"evidence_id": "ev-3", "paper_key": "p1", "kind": "quote", "text": "c"}',
    ]
    (rd / "evidence.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_no_recorded_stage_means_no_stale(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    assert detect_stale_stages(rd) == ()


def test_freshly_recorded_stage_not_stale(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _record_search(rd)
    assert detect_stale_stages(rd) == ()
    # 导航器直接推进到下一个阶段（evidence）。
    step = next_step(rd)
    assert step.stage == "evidence"


def test_input_change_marks_stage_stale_and_navigator_rewinds(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _record_search(rd)
    # 上游输入 scope.json 被改 → search receipt 失效。
    write_json(rd / "scope.json", {"answer": "范围改成 Y"})
    stale = detect_stale_stages(rd)
    assert [(s.stage, s.kind) for s in stale] == [("search", STALE_CODE)]
    assert stale[0].paths == ("scope.json",)
    step = next_step(rd)
    assert step.stage == "search"
    assert any(f.code == STALE_CODE for f in step.needs_work)


def test_output_modification_marks_modified_output(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _record_search(rd)
    papers = rd / "papers.jsonl"
    papers.write_text(
        papers.read_text(encoding="utf-8") + '{"paper_key":"p3"}\n',
        encoding="utf-8",
    )
    stale = detect_stale_stages(rd)
    assert [(s.stage, s.kind) for s in stale] == [
        ("search", MODIFIED_OUTPUT_CODE)
    ]
    assert stale[0].paths == ("papers.jsonl",)


def test_missing_recorded_output_marks_missing_file(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _record_search(rd)
    (rd / "query_log.jsonl").unlink()
    stale = detect_stale_stages(rd)
    assert [(s.stage, s.kind) for s in stale] == [
        ("search", MISSING_FILE_CODE)
    ]


def test_command_stage_stale_after_outline_change(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _record_search(rd)
    _write_evidence(rd)
    # 构造 outline.json + 分节稿，然后跑 assemble（命令阶段 receipt）。
    outline = {
        "title": "T",
        "sections": [
            {"id": "intro", "title": "引言", "summary": "s", "source_keys": ["p1"]}
        ],
    }
    write_json(rd / "outline.json", outline)
    (rd / "draft_sections").mkdir(parents=True, exist_ok=True)
    (rd / "draft_sections" / "intro.md").write_text(
        "## 引言\n\n正文 [cite:p1]", encoding="utf-8"
    )
    result = run_stage(rd, "assemble")
    assert result["ok"] is True
    assert detect_stale_stages(rd) == ()
    # 改 outline.json → assemble 的输入（outline.json）变了 → 失效。
    outline["sections"][0]["title"] = "引言（改）"
    write_json(rd / "outline.json", outline)
    stale = detect_stale_stages(rd)
    assert [(s.stage, s.kind) for s in stale] == [("assemble", STALE_CODE)]
    step = next_step(rd)
    assert step.stage == "assemble"
    assert any(f.code == STALE_CODE for f in step.needs_work)


def test_incomplete_receipt_is_not_treated_as_stale(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _record_search(rd)
    # validators 非 dict（两段写中途崩溃的 receipt）→ 不据此判 stale。
    receipt_path = rd / "provenance" / "search" / "receipt.json"
    receipt_path.write_text(
        '{"request_id": "x", "recorded_at": "t", "published": [], "validators": null}',
        encoding="utf-8",
    )
    assert detect_stale_stages(rd) == ()


def test_input_change_then_prepare_still_stale_superseded(
    tmp_path: Path,
) -> None:
    """改输入后重新 prepare（新 request_id）但未 record → 必须仍判 stale。"""
    rd = _make_run(tmp_path)
    _record_search(rd)
    write_json(rd / "scope.json", {"answer": "范围改成 Y"})
    new_request = prepare(rd, "search")  # 新 request_id，重写 request.json
    stale = detect_stale_stages(rd)
    assert [(s.stage, s.kind) for s in stale] == [
        ("search", REQUEST_SUPERSEDED_CODE)
    ]
    assert stale[0].paths == ("scope.json",)
    step = next_step(rd)
    assert step.stage == "search"
    assert any(f.code == REQUEST_SUPERSEDED_CODE for f in step.needs_work)
    # 用新 request 重录后 stale 清零。
    outcome = record(
        rd,
        "search",
        {
            "request_id": new_request.request_id,
            "artifacts": {
                "query_log.jsonl": [
                    {"query": "q", "site_id": "s", "result_count": 1}
                ],
                "papers.jsonl": [_paper("p1"), _paper("p2")],
            },
        },
    )
    assert outcome.code in ("ok", "idempotent")
    assert detect_stale_stages(rd) == ()
    assert next_step(rd).stage == "evidence"


def test_assemble_stale_after_draft_section_rewrite(tmp_path: Path) -> None:
    """分节稿重写后 assemble 必须失效（receipt 记录 draft_sections 输入）。"""
    rd = _make_run(tmp_path)
    _record_search(rd)
    _write_evidence(rd)
    write_json(
        rd / "outline.json",
        {
            "title": "T",
            "sections": [
                {
                    "id": "intro",
                    "title": "引言",
                    "summary": "s",
                    "source_keys": ["p1"],
                }
            ],
        },
    )
    (rd / "draft_sections").mkdir(parents=True, exist_ok=True)
    section_path = rd / "draft_sections" / "intro.md"
    section_path.write_text("## 引言\n\n正文 [cite:p1]", encoding="utf-8")
    assert run_stage(rd, "assemble")["ok"] is True
    assert detect_stale_stages(rd) == ()
    # 重写分节稿（outline.json 不变、draft.md 还是旧的）→ assemble 失效。
    section_path.write_text("## 引言\n\n改后的正文 [cite:p1]", encoding="utf-8")
    stale = detect_stale_stages(rd)
    assert [(s.stage, s.kind) for s in stale] == [("assemble", STALE_CODE)]
    assert "draft_sections/intro.md" in stale[0].paths
    step = next_step(rd)
    assert step.stage == "assemble"
    assert any(f.code == STALE_CODE for f in step.needs_work)
