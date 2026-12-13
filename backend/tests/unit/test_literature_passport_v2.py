"""Task 4：passport v2 证据累积区（语料 / 实验溯源 / claim 审计）。

覆盖：
- corpus.build_corpus_entries 按真实 query_log 形状关联检索式溯源
- corpus.build_claim_audit 提取语义分类、支撑级别与证据定位符
- export_passport 产出 schema v2 manifest，三个累积区缺文件时为空
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.literature.corpus import build_claim_audit, build_corpus_entries
from backend.literature.models import PaperRecord
from backend.literature.pipeline_models import Claim, ClaimVerdict, EvidenceRecord

pytestmark = pytest.mark.unit


def _paper_row(key: str = "p1", **overrides: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "paper_key": key,
        "title": "示例论文",
        "authors": ["张三"],
        "year": "2024",
        "source_site": "demo",
        "source_query": "机器学习 综述",
    }
    row.update(overrides)
    return row


def _query_row(query: str = "机器学习 综述", site_id: str = "demo") -> Dict[str, Any]:
    return {
        "query": query,
        "site_id": site_id,
        "result_count": 3,
        "note": None,
        "transport": "browser",
        "fallback_reason": "",
        "backend_id": "",
        "at": "2026-12-03T09:30:00+00:00",
    }


class TestCorpusEntries:
    def test_entries_link_queries_by_source_query(self) -> None:
        entries = build_corpus_entries([_paper_row()], [_query_row()])
        assert len(entries) == 1
        assert entries[0]["paper_key"] == "p1"
        assert entries[0]["discovered_by"] == ["q1"]

    def test_entries_do_not_link_other_site_queries(self) -> None:
        entries = build_corpus_entries([_paper_row()], [_query_row(site_id="other")])
        assert entries[0]["discovered_by"] == []

    def test_entries_without_source_query_have_no_provenance(self) -> None:
        entries = build_corpus_entries([_paper_row(source_query=None)], [_query_row()])
        assert entries[0]["discovered_by"] == []
        assert entries[0]["source_query"] is None

    def test_entries_are_sorted_by_paper_key(self) -> None:
        entries = build_corpus_entries([_paper_row("p2"), _paper_row("p1")], [_query_row()])
        assert [item["paper_key"] for item in entries] == ["p1", "p2"]
        assert [item["corpus_entry_id"] for item in entries] == ["c1", "c2"]

    def test_entries_carry_inclusion_criterion(self) -> None:
        entries = build_corpus_entries(
            [_paper_row()], [_query_row()], inclusion_criterion="聚焦大模型综述"
        )
        assert entries[0]["inclusion_criterion"] == "聚焦大模型综述"

    def test_entries_accept_paper_objects(self) -> None:
        paper = PaperRecord(
            paper_key="p9",
            title="对象论文",
            source_site="demo",
            source_query="机器学习 综述",
        )
        entries = build_corpus_entries([paper], [_query_row()])
        assert entries[0]["paper_key"] == "p9"
        assert entries[0]["discovered_by"] == ["q1"]

    def test_entries_skip_rows_without_paper_key(self) -> None:
        entries = build_corpus_entries([{"title": "缺 key"}, _paper_row()], [_query_row()])
        assert [item["paper_key"] for item in entries] == ["p1"]


class TestClaimAudit:
    def _claim(self, **overrides: Any) -> Claim:
        params: Dict[str, Any] = {
            "claim_id": "c0001",
            "section": "intro",
            "text": "干预显著提升了准确率",
            "citation_keys": ("k1",),
            "verdict": ClaimVerdict.SUPPORTED,
            "notes": "[semantic:none] [level:supported]",
        }
        params.update(overrides)
        return Claim(**params)

    def _evidence(self) -> List[EvidenceRecord]:
        return [
            EvidenceRecord(
                evidence_id="e1",
                paper_key="k1",
                kind="finding",
                text="片段",
                locator="p.5",
                quote="片段",
            )
        ]

    def test_audit_carries_locators(self) -> None:
        audit = build_claim_audit([self._claim()], self._evidence())
        assert audit[0]["claim_id"] == "c0001"
        assert audit[0]["semantic_class"] == "none"
        assert audit[0]["locators"][0]["evidence_id"] == "e1"
        assert audit[0]["locators"][0]["locator"] == "p.5"

    def test_audit_reads_support_level(self) -> None:
        audit = build_claim_audit([self._claim()], self._evidence())
        assert audit[0]["support_level"] == "supported"
        assert audit[0]["semantic_graded"] is True

    def test_audit_marks_ungraded_claims(self) -> None:
        audit = build_claim_audit([self._claim(notes="")], self._evidence())
        assert audit[0]["semantic_class"] == "none"
        assert audit[0]["semantic_graded"] is False
        assert audit[0]["support_level"] == "supported"

    def test_audit_accepts_dict_rows(self) -> None:
        audit = build_claim_audit(
            [
                {
                    "claim_id": "c1",
                    "verdict": "flagged",
                    "citation_keys": ["k1"],
                    "notes": "[semantic:partial_scope] [level:weak]",
                }
            ],
            [
                {
                    "evidence_id": "e1",
                    "paper_key": "k1",
                    "kind": "finding",
                    "text": "片段",
                    "locator": "p.1",
                    "quote": None,
                }
            ],
        )
        assert audit[0]["semantic_class"] == "partial_scope"
        assert audit[0]["support_level"] == "weak"
        assert audit[0]["locators"][0]["quote"] is None

    def test_audit_without_evidence_has_empty_locators(self) -> None:
        audit = build_claim_audit([self._claim()], [])
        assert audit[0]["locators"] == []


class TestPassportV2:
    def _seed(self, tmp_path: Path):
        from backend.literature.run_store import (
            create_run,
            record_papers,
            save_draft,
            write_json,
        )

        run = create_run(tmp_path / "runs", "综述", "demo", run_id="r1")
        record_papers(run, [_paper_row()])
        save_draft(run, "# 综述\n\n正文 [cite:p1]\n")
        (run.run_dir / "evidence.jsonl").write_text(
            json.dumps(
                {
                    "evidence_id": "e1",
                    "paper_key": "p1",
                    "kind": "finding",
                    "text": "片段",
                    "locator": "p.3",
                    "quote": "片段",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        (run.run_dir / "claims.jsonl").write_text(
            json.dumps(
                {
                    "claim_id": "c1",
                    "section": "body",
                    "text": "结论 [cite:p1]",
                    "citation_keys": ["p1"],
                    "verdict": "supported",
                    "notes": "[semantic:none] [level:supported]",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        write_json(run.run_dir / "scope.json", {"answer": "聚焦大模型综述"})
        return run

    def test_manifest_contains_three_accumulators(self, tmp_path: Path) -> None:
        from backend.literature.passport import export_passport

        run = self._seed(tmp_path)
        manifest = export_passport(run, make_zip=False)

        assert manifest["schema_version"] == "2"
        assert manifest["literature_corpus"][0]["paper_key"] == "p1"
        assert (
            manifest["literature_corpus"][0]["inclusion_criterion"] == "聚焦大模型综述"
        )
        assert manifest["claim_audit_results"][0]["claim_id"] == "c1"
        assert manifest["experiment_provenance"] == []

    def test_manifest_collects_provenance_artifacts(self, tmp_path: Path) -> None:
        from backend.literature.passport import export_passport

        run = self._seed(tmp_path)
        stage_dir = run.run_dir / "provenance" / "search"
        stage_dir.mkdir(parents=True)
        (stage_dir / "receipt.json").write_text('{"ok": true}', encoding="utf-8")

        manifest = export_passport(run, make_zip=False)
        entries = manifest["experiment_provenance"]
        assert len(entries) == 1
        assert entries[0]["stage"] == "search"
        assert entries[0]["artifact"] == "receipt.json"
        assert len(entries[0]["sha256"]) == 64
        assert entries[0]["bytes"] > 0

    def test_manifest_tolerates_missing_artifacts(self, tmp_path: Path) -> None:
        from backend.literature.passport import export_passport
        from backend.literature.run_store import create_run

        run = create_run(tmp_path / "runs", "综述", "demo", run_id="r2")
        manifest = export_passport(run, make_zip=False)

        assert manifest["literature_corpus"] == []
        assert manifest["claim_audit_results"] == []
        assert manifest["experiment_provenance"] == []
