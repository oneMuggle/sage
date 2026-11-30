"""M3 完整性门禁测试：跨产物一致性审计。

覆盖：
- 干净运行 → ok
- 门禁未通过 / claims 异常 / 元数据异常 → error 或 warning
- 未知引用（claim / evidence / metadata / ledger）
- 陈旧账本（supported claim 未入账）
- 产物损坏
- run_integrity_gate 落盘
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _new_run(tmp_path: Path):
    from backend.literature.run_store import create_run

    return create_run(tmp_path / "runs", "综述", "xueshu789", run_id="r1")


def _seed_paper(run, key: str = "p1") -> None:
    from backend.literature.run_store import record_papers

    record_papers(
        run,
        [{"paper_key": key, "title": "示例论文", "authors": ["张三"], "year": "2024"}],
    )


def _write_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _seed_clean_artifacts(run) -> None:
    rd = run.run_dir
    _seed_paper(run)
    _write_json(
        rd / "verification.json", {"ok": True, "errors": [], "warnings": [], "citations": ["p1"]}
    )
    _write_json(
        rd / "metadata_verification.json",
        {
            "min_consensus": 2,
            "items": [{"paper_key": "p1", "status": "verified", "matched": 2, "checks": []}],
            "verified": 1,
            "partial": 0,
            "unverified": 0,
            "skipped": 0,
        },
    )
    (rd / "claims.jsonl").write_text(
        json.dumps(
            {
                "claim_id": "c1",
                "section": "body",
                "text": "结论 [cite:p1]",
                "citation_keys": ["p1"],
                "verdict": "supported",
                "notes": "",
                "metadata_schema_ok": True,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    _write_json(
        rd / "ledger.json",
        {
            "count": 1,
            "entries": [
                {
                    "entry_id": "claim:c1:p1",
                    "paper_key": "p1",
                    "source_type": "claim",
                    "claim_id": "c1",
                }
            ],
        },
    )


class TestAuditCleanRun:
    def test_clean_run_passes(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        report = audit_run(run)
        assert report.ok is True
        assert report.errors == []
        assert "verification.json" in report.checked_artifacts
        assert "claims.jsonl" in report.checked_artifacts

    def test_missing_artifacts_only_warnings(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_paper(run)
        report = audit_run(run)
        assert report.ok is True
        codes = {issue.code for issue in report.issues}
        assert {
            "gate_report_missing",
            "claims_missing",
            "metadata_report_missing",
            "ledger_missing",
        } <= codes

    def test_empty_papers_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        report = audit_run(run)
        assert report.ok is False
        assert "papers_empty" in {issue.code for issue in report.issues}


class TestAuditGate:
    def test_gate_failure_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        _write_json(
            run.run_dir / "verification.json",
            {"ok": False, "errors": ["草稿引用未知文献: ghost"], "warnings": [], "citations": []},
        )
        report = audit_run(run)
        assert report.ok is False
        assert any(issue.code == "gate_not_passed" for issue in report.issues)

    def test_corrupted_artifact_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        (run.run_dir / "verification.json").write_text("{not json", encoding="utf-8")
        report = audit_run(run)
        assert report.ok is False
        assert "artifact_corrupted" in {issue.code for issue in report.issues}


class TestAuditClaims:
    def test_unresolved_claim_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        (run.run_dir / "claims.jsonl").write_text(
            json.dumps(
                {
                    "claim_id": "c2",
                    "section": "body",
                    "text": "x [cite:ghost]",
                    "citation_keys": ["ghost"],
                    "verdict": "unresolved",
                    "notes": "未知引用: ghost",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        report = audit_run(run)
        assert report.ok is False
        codes = {issue.code for issue in report.issues}
        assert "claim_unresolved" in codes
        assert "claim_unknown_paper" in codes

    def test_flagged_claim_is_warning(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        (run.run_dir / "claims.jsonl").write_text(
            json.dumps(
                {
                    "claim_id": "c2",
                    "section": "body",
                    "text": "x [cite:p1]",
                    "citation_keys": ["p1"],
                    "verdict": "flagged",
                    "notes": "待核验",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        report = audit_run(run)
        assert report.ok is True
        assert any(issue.code == "claim_flagged" for issue in report.issues)


class TestAuditMetadata:
    def test_unverified_metadata_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        _write_json(
            run.run_dir / "metadata_verification.json",
            {
                "items": [{"paper_key": "p1", "status": "unverified", "matched": 0, "checks": []}],
                "verified": 0,
                "partial": 0,
                "unverified": 1,
                "skipped": 0,
            },
        )
        report = audit_run(run)
        assert report.ok is False
        assert "metadata_unverified" in {issue.code for issue in report.issues}

    def test_skipped_metadata_is_warning_only(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        _write_json(
            run.run_dir / "metadata_verification.json",
            {
                "items": [{"paper_key": "p1", "status": "skipped", "matched": 0, "checks": []}],
                "verified": 0,
                "partial": 0,
                "unverified": 0,
                "skipped": 1,
            },
        )
        report = audit_run(run)
        assert report.ok is True
        assert "metadata_skipped" in {issue.code for issue in report.issues}

    def test_metadata_entry_for_unknown_paper_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        _write_json(
            run.run_dir / "metadata_verification.json",
            {
                "items": [{"paper_key": "ghost", "status": "verified", "matched": 2, "checks": []}],
                "verified": 1,
                "partial": 0,
                "unverified": 0,
                "skipped": 0,
            },
        )
        report = audit_run(run)
        assert report.ok is False
        assert "metadata_unknown_paper" in {issue.code for issue in report.issues}


class TestAuditCrossArtifacts:
    def test_stale_ledger_is_warning(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        _write_json(run.run_dir / "ledger.json", {"count": 0, "entries": []})
        report = audit_run(run)
        assert report.ok is True
        assert "ledger_stale" in {issue.code for issue in report.issues}

    def test_ledger_unknown_paper_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        _write_json(
            run.run_dir / "ledger.json",
            {
                "count": 2,
                "entries": [
                    {
                        "entry_id": "claim:c1:p1",
                        "paper_key": "p1",
                        "source_type": "claim",
                        "claim_id": "c1",
                    },
                    {"entry_id": "x", "paper_key": "ghost", "source_type": "external"},
                ],
            },
        )
        report = audit_run(run)
        assert report.ok is False
        assert "ledger_unknown_paper" in {issue.code for issue in report.issues}

    def test_evidence_unknown_paper_is_error(self, tmp_path: Path):
        from backend.literature.integrity import audit_run

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        (run.run_dir / "evidence.jsonl").write_text(
            json.dumps(
                {
                    "evidence_id": "e1",
                    "paper_key": "ghost",
                    "kind": "quote",
                    "text": "片段",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        report = audit_run(run)
        assert report.ok is False
        assert "evidence_unknown_paper" in {issue.code for issue in report.issues}


class TestRunIntegrityGate:
    def test_writes_report_file(self, tmp_path: Path):
        from backend.literature.integrity import INTEGRITY_REPORT_FILE, run_integrity_gate

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        report = run_integrity_gate(run)
        assert report.ok is True
        path = run.run_dir / INTEGRITY_REPORT_FILE
        assert path.is_file()
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["ok"] is True
        assert payload["error_count"] == 0
        assert "generated_at" in payload

    def test_cli_exit_code(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
        from backend.literature.cli import main

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        code = main(["integrity-gate", "--run", str(run.run_dir)])
        assert code == 0
        out = json.loads(capsys.readouterr().out.strip())
        assert out["ok"] is True

    def test_cli_nonzero_on_failure(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
        from backend.literature.cli import main

        run = _new_run(tmp_path)
        _seed_clean_artifacts(run)
        _write_json(
            run.run_dir / "verification.json",
            {"ok": False, "errors": ["缺少草稿 draft.md"], "warnings": [], "citations": []},
        )
        code = main(["integrity-gate", "--run", str(run.run_dir)])
        assert code == 1
        out = json.loads(capsys.readouterr().out.strip())
        assert out["ok"] is False
