# backend/tests/unit/test_literature_pipeline_validators.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线校验器 — 单元 + 契约测试。"""
from __future__ import annotations

from pathlib import Path
from typing import Tuple

from backend.literature.pipeline.phases import SCOPE_FILE, outline_sections
from backend.literature.pipeline.step_models import Step, sha256_file
from backend.literature.pipeline.validators import (
    MIN_EVIDENCE_COVERAGE,
    VALIDATORS,
    ValidationReport,
    ValidatorSpec,
    run_validators,
)
from backend.literature.run_store import append_jsonl, create_run, write_json


def _make_run(tmp_path: Path, topic: str = "test topic") -> Path:
    """创建带 contract_version 的 run_dir。"""
    run = create_run(tmp_path, topic=topic, site_id="xueshu789")
    return run.run_dir


# ── Step 5: validators ──────────────────────────────────────


def test_validators_registry_has_8_entries() -> None:
    assert len(VALIDATORS) == 8
    assert VALIDATORS["citation_keys_resolve"].severity == "fail"
    assert VALIDATORS["evidence_coverage"].severity == "warn"


def test_citation_keys_resolve_passes_when_no_draft(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    ok, findings = VALIDATORS["citation_keys_resolve"].check(rd)
    assert ok is True
    assert findings == ()


def test_citation_keys_resolve_fails_on_missing_key(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.run_store import load_run, record_papers, save_draft
    record_papers(load_run(rd), [{"paper_key": "p1", "title": "t", "authors": ["a"]}])
    save_draft(load_run(rd), "正文 [cite:p1, p_missing] 结束")
    ok, findings = VALIDATORS["citation_keys_resolve"].check(rd)
    assert ok is False
    assert any("p_missing" in f.message for f in findings)


def test_claims_verdicts_clean_passes_on_good_claims(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "claims.jsonl", [
        {"claim_id": "c1", "section": "s", "text": "t",
         "citation_keys": ["p1"], "verdict": "supported"},
    ])
    ok, _ = VALIDATORS["claims_verdicts_clean"].check(rd)
    assert ok is True


def test_claims_verdicts_clean_fails_on_unsupported(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "claims.jsonl", [
        {"claim_id": "c1", "section": "s", "text": "t",
         "citation_keys": [], "verdict": "unsupported"},
    ])
    ok, findings = VALIDATORS["claims_verdicts_clean"].check(rd)
    assert ok is False


def test_metadata_not_tampered_passes_without_papers(tmp_path: Path) -> None:
    """尚未发布过 papers.jsonl → 无可比对基准 → pass（FX-5 分支 1）。"""
    rd = _make_run(tmp_path)
    ok, _ = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is True


def test_outline_covers_draft_passes_when_no_outline(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    ok, _ = VALIDATORS["outline_covers_draft"].check(rd)
    assert ok is True


def test_outline_covers_draft_fails_when_section_missing(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "outline.json", {
        "title": "t",
        "sections": [{"id": "intro", "title": "引言"}],
    })
    ok, findings = VALIDATORS["outline_covers_draft"].check(rd)
    assert ok is False
    assert any("intro" in f.message for f in findings)


def test_run_validators_runs_phase_validators(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    report = run_validators(rd, "search")
    assert "metadata_not_tampered" in report.passed


# ── Task 5 修复轮 1：FX-11 补测试 ───────────────────────────────


def _seed_papers(rd: Path, keys: Tuple[str, ...]) -> None:
    from backend.literature.run_store import load_run, record_papers
    record_papers(
        load_run(rd),
        [{"paper_key": k, "title": f"title-{k}", "authors": ["a"]} for k in keys],
    )


def _seed_evidence(rd: Path, paper_key: str, evidence_id: str = "e1") -> None:
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "evidence.jsonl", [{
        "evidence_id": evidence_id,
        "paper_key": paper_key,
        "kind": "finding",
        "text": "证据正文",
    }])


def _seed_draft(rd: Path, text: str) -> None:
    from backend.literature.run_store import load_run, save_draft
    save_draft(load_run(rd), text)


def _seed_claims(rd: Path, verdicts: Tuple[str, ...]) -> None:
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "claims.jsonl", [
        {
            "claim_id": f"c{idx}",
            "section": "s",
            "text": "t",
            "citation_keys": [],
            "verdict": verdict,
        }
        for idx, verdict in enumerate(verdicts, start=1)
    ])


def _write_receipt(rd: Path, stage: str, receipt: dict) -> None:
    write_json(rd / "provenance" / stage / "receipt.json", receipt)


# ── evidence_keys_resolve ────────────────────────────────────


def test_evidence_keys_resolve_passes_when_evidence_points_to_known_paper(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _seed_evidence(rd, "p1")
    report = run_validators(rd, "evidence")
    assert "evidence_keys_resolve" in report.passed
    assert "evidence_keys_resolve" not in report.failed


def test_evidence_keys_resolve_fails_when_evidence_points_to_unknown_paper(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _seed_evidence(rd, "p_ghost")
    report = run_validators(rd, "evidence")
    assert "evidence_keys_resolve" in report.failed
    assert any(f.code == "evidence_keys_resolve" for f in report.findings)


# ── evidence_coverage ────────────────────────────────────────


def test_evidence_coverage_passes_at_threshold(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1", "p2"))
    _seed_evidence(rd, "p1")
    _seed_draft(rd, "正文 [cite:p1] 与 [cite:p2] 结束")
    report = run_validators(rd, "gates")
    assert "evidence_coverage" in report.passed
    assert "evidence_coverage" not in report.warned


def test_evidence_coverage_warns_below_threshold(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1", "p2", "p3"))
    _seed_evidence(rd, "p1")
    _seed_draft(rd, "正文 [cite:p1] [cite:p2] [cite:p3] 结束")
    report = run_validators(rd, "gates")
    assert "evidence_coverage" in report.warned
    assert any(f.code == "evidence_coverage" for f in report.findings)


def test_min_evidence_coverage_constant_is_half() -> None:
    assert MIN_EVIDENCE_COVERAGE == 0.5


# ── reference_style ──────────────────────────────────────────


def test_reference_style_passes_when_all_citations_resolve(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1", "p2"))
    _seed_draft(rd, "正文 [cite:p1] [cite:p2] 结束")
    report = run_validators(rd, "assemble")
    assert "reference_style" in report.passed
    assert "reference_style" not in report.warned


def test_reference_style_warns_on_partially_unresolvable_citations(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _seed_draft(rd, "正文 [cite:p1] [cite:p_ghost] 结束")
    report = run_validators(rd, "assemble")
    assert "reference_style" in report.warned
    assert any(f.code == "reference_style" for f in report.findings)


# ── claim_flagged ────────────────────────────────────────────


def test_claim_flagged_passes_without_flagged_claims(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_claims(rd, ("supported", "supported"))
    report = run_validators(rd, "gates")
    assert "claim_flagged" in report.passed
    assert "claim_flagged" not in report.warned


def test_claim_flagged_warns_on_flagged_claim(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_claims(rd, ("supported", "flagged"))
    report = run_validators(rd, "gates")
    assert "claim_flagged" in report.warned
    assert any(f.code == "claim_flagged" for f in report.findings)


# ── 崩溃回归（FX-2 / FX-4 / FX-5）────────────────────────────


def test_run_validators_survives_malformed_evidence_row(tmp_path: Path) -> None:
    """evidence.jsonl 缺 kind 字段 → 不抛异常，落 failed + finding。"""
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "evidence.jsonl", [{
        "evidence_id": "e1", "paper_key": "p1", "text": "缺 kind",
    }])
    report = run_validators(rd, "evidence")
    assert "evidence_keys_resolve" in report.failed
    assert any(f.code == "evidence_keys_resolve" for f in report.findings)


def test_run_validators_survives_malformed_claims_jsonl(tmp_path: Path) -> None:
    """claims.jsonl 含非法 JSON 行 → 不抛异常，返回 report。"""
    rd = _make_run(tmp_path)
    (rd / "claims.jsonl").write_text("{不是合法 JSON\n", encoding="utf-8")
    report = run_validators(rd, "gates")
    assert "claims_verdicts_clean" in report.failed
    assert "claim_flagged" in report.warned
    assert any(f.code == "claims_verdicts_clean" for f in report.findings)


def test_metadata_not_tampered_fails_when_papers_exist_without_provenance(
    tmp_path: Path,
) -> None:
    """papers.jsonl 已存在但找不到发布记录 → 失败闭合（FX-5 分支 2）。"""
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    report = run_validators(rd, "search")
    assert "metadata_not_tampered" in report.failed
    assert any(f.code == "metadata_not_tampered" for f in report.findings)


# ── FX-6：「最近 receipt」口径 ────────────────────────────────


def test_metadata_not_tampered_prefers_latest_recorded_at_over_stage_order(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    sha = sha256_file(rd / "papers.jsonl")
    assert sha is not None
    _write_receipt(rd, "aaa", {
        "recorded_at": "2026-02-01T00:00:00+00:00",
        "published": [{"path": "papers.jsonl", "sha256": sha}],
    })
    _write_receipt(rd, "zzz", {
        "recorded_at": "2026-01-01T00:00:00+00:00",
        "published": [{"path": "papers.jsonl", "sha256": "deadbeef"}],
    })
    ok, findings = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is True
    assert findings == ()


def test_metadata_not_tampered_falls_back_to_stage_name_without_recorded_at(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    sha = sha256_file(rd / "papers.jsonl")
    assert sha is not None
    _write_receipt(rd, "aaa", {
        "published": [{"path": "papers.jsonl", "sha256": "deadbeef"}],
    })
    _write_receipt(rd, "zzz", {
        "published": [{"path": "papers.jsonl", "sha256": sha}],
    })
    ok, _ = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is True


def test_metadata_not_tampered_fails_when_sha_mismatch(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _write_receipt(rd, "search", {
        "recorded_at": "2026-01-01T00:00:00+00:00",
        "published": [{"path": "papers.jsonl", "sha256": "deadbeef"}],
    })
    ok, findings = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is False
    assert any(f.code == "metadata_not_tampered" for f in findings)


# ── FX-3：尚未初始化 vs 读取失败 ─────────────────────────────


def test_validators_pass_when_run_not_initialized(tmp_path: Path) -> None:
    """run 目录没有 meta.json → 尚未初始化 → 无可校验对象 → pass。"""
    rd = tmp_path / "not-initialized"
    rd.mkdir()
    report = run_validators(rd, "gates")
    assert report.failed == ()
    assert report.warned == ()
    assert set(report.passed) == {
        "citation_keys_resolve",
        "claims_verdicts_clean",
        "evidence_keys_resolve",
        "metadata_not_tampered",
        "reference_style",
        "evidence_coverage",
        "claim_flagged",
    }


def test_validators_report_unreadable_when_meta_corrupted(tmp_path: Path) -> None:
    """meta.json 存在但内容损坏 → 「无法判定」finding，不是静默通过。"""
    rd = _make_run(tmp_path)
    (rd / "meta.json").write_text("{坏掉的 JSON", encoding="utf-8")
    report = run_validators(rd, "gates")
    assert "citation_keys_resolve" in report.failed
    assert any(
        f.code == "citation_keys_resolve" and "无法判定" in f.message
        for f in report.findings
    )


# ── FX-4：run_validators 兜住单个校验器崩溃 ──────────────────


def test_run_validators_contains_crashing_validator(
    tmp_path: Path, monkeypatch
) -> None:
    rd = _make_run(tmp_path)

    def _boom(run_dir: Path):
        raise RuntimeError("boom")

    monkeypatch.setitem(
        VALIDATORS,
        "claim_flagged",
        ValidatorSpec("claim_flagged", "warn", _boom),
    )
    report = run_validators(rd, "gates")
    assert "claim_flagged" in report.warned
    assert any(
        f.code == "claim_flagged" and "校验器执行异常" in f.message
        for f in report.findings
    )


# ── FXB-1 / FXB-2：损坏 outline.json 不得击穿校验层 / 导航层 ──


def _write_corrupt_outline(rd: Path) -> None:
    """写一份语法损坏的 outline.json（json.loads 会抛 JSONDecodeError）。"""
    (rd / "outline.json").write_text("{ not json", encoding="utf-8")


def _satisfy_up_to_evidence(rd: Path) -> None:
    """把 scope / search / evidence 三个阶段置为已满足。"""
    write_json(rd / SCOPE_FILE, {"answer": "是"})
    append_jsonl(rd / "query_log.jsonl", [{"query": "q1"}])
    append_jsonl(rd / "papers.jsonl", [
        {"paper_key": "p1", "title": "t1", "authors": ["a"]},
        {"paper_key": "p2", "title": "t2", "authors": ["a"]},
    ])
    append_jsonl(rd / "evidence.jsonl", [
        {
            "evidence_id": f"e{idx}",
            "paper_key": f"p{1 + idx % 2}",
            "kind": "finding",
            "text": "证据正文",
        }
        for idx in range(3)
    ])


def test_outline_sections_returns_empty_on_corrupt_json(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _write_corrupt_outline(rd)
    assert outline_sections(rd) == ()


def test_run_validators_survives_corrupt_outline_json(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _write_corrupt_outline(rd)
    report = run_validators(rd, "gates")
    assert isinstance(report, ValidationReport)


def test_run_validators_survives_structurally_invalid_outline_json(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "outline.json", {"sections": "oops"})
    report = run_validators(rd, "gates")
    assert isinstance(report, ValidationReport)


def test_next_step_survives_corrupt_outline_json(tmp_path: Path) -> None:
    from backend.literature.pipeline.navigator import next_step
    rd = _make_run(tmp_path)
    _write_corrupt_outline(rd)
    step = next_step(rd)
    assert isinstance(step, Step)


def test_next_step_survives_corrupt_outline_json_at_outline_stage(
    tmp_path: Path,
) -> None:
    """scope/search/evidence 已满足时，导航器会走到 outline 阶段的
    stage_satisfied —— 那里同样读 outline.json，损坏时不得抛异常。"""
    from backend.literature.pipeline.navigator import next_step
    rd = _make_run(tmp_path)
    _satisfy_up_to_evidence(rd)
    _write_corrupt_outline(rd)
    step = next_step(rd)
    assert isinstance(step, Step)
    assert step.stage == "outline"
