# backend/tests/unit/test_literature_pipeline_commands.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线确定性阶段 — 单元测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.literature.export import export_run
from backend.literature.pipeline.commands import run_stage
from backend.literature.pipeline.phases import (
    EXPORT_ARTIFACTS,
    GATE_ARTIFACTS,
    stage_satisfied,
)
from backend.literature.pipeline.recovery import (
    has_degraded_banner,
    mark_degraded,
    quality_failures,
)
from backend.literature.pipeline.step_models import Finding, PipelineError
from backend.literature.run_store import (
    create_run,
    load_run,
    record_evidence,
    record_papers,
    record_query,
    save_draft,
    save_outline,
    write_json,
)


def _make_run(tmp_path: Path, topic: str = "test topic") -> Path:
    """创建带 contract_version 的 run_dir。"""
    run = create_run(tmp_path, topic=topic, site_id="xueshu789")
    return run.run_dir


def _seed_clean_run(rd: Path) -> None:
    """造一个门禁干净（run_gates().ok == True）的 run。"""
    run = load_run(rd)
    record_query(run, "范围查询", "xueshu789", 1)
    record_papers(run, [
        {
            "paper_key": "p1",
            "title": "示例论文",
            "authors": ["张三"],
            "year": "2024",
            "venue": "示例期刊",
        },
        {"paper_key": "p2", "title": "第二篇", "authors": ["李四"]},
    ])
    record_evidence(run, [
        {"evidence_id": "e1", "paper_key": "p1", "kind": "finding", "text": "证据一"},
    ])
    save_outline(run, {
        "title": "综述",
        "sections": [{"id": "s1", "title": "背景", "source_keys": ["p1"]}],
    })
    save_draft(run, "# 综述\n\n背景 [cite:p1]。\n")


def _seed_failing_run(rd: Path) -> None:
    """造一个门禁失败（草稿引用未知文献）的 run。"""
    run = load_run(rd)
    record_query(run, "范围查询", "xueshu789", 1)
    record_papers(run, [{"paper_key": "p1", "title": "示例论文", "authors": ["张三"]}])
    save_outline(run, {"title": "综述", "sections": [{"id": "s1", "title": "背景"}]})
    save_draft(run, "# 综述\n\n引用未知 [cite:ghost]。\n")


def _seed_gate_artifacts(rd: Path, verification: dict) -> None:
    """写齐五份 GATE_ARTIFACTS；_gates_ok 只看存在性与 verification.ok。

    其余四份内容不被满足判定读取，空 JSON 即可。
    """
    write_json(rd / "verification.json", verification)
    (rd / "claims.jsonl").write_text("", encoding="utf-8")
    write_json(rd / "metadata_verification.json", {})
    write_json(rd / "ledger.json", {})
    write_json(rd / "export" / "rubric_review.json", {})


# ── assemble ─────────────────────────────────────────────────


def test_assemble_writes_draft_and_receipt(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "outline.json", {
        "title": "t",
        "sections": [
            {"id": "intro", "title": "引言"},
            {"id": "method", "title": "方法"},
        ],
    })
    (rd / "draft_sections").mkdir(parents=True, exist_ok=True)
    (rd / "draft_sections" / "intro.md").write_text("# 引言\n\n正文", encoding="utf-8")
    (rd / "draft_sections" / "method.md").write_text("# 方法\n\n正文", encoding="utf-8")

    result = run_stage(rd, "assemble")

    # 摘要形状 —— 绝不回传全文
    assert set(result.keys()) == {
        "stage", "ok", "artifacts", "errors", "warnings", "degraded",
    }
    assert result["stage"] == "assemble"
    assert result["ok"] is True
    assert result["degraded"] is False
    assert "draft.md" in result["artifacts"]
    draft = (rd / "draft.md").read_text(encoding="utf-8")
    assert "引言" in draft
    assert "方法" in draft

    receipt = json.loads(
        (rd / "provenance" / "assemble" / "receipt.json").read_text(encoding="utf-8")
    )
    assert receipt["command"] is True
    assert receipt["stage"] == "assemble"
    assert [out["path"] for out in receipt["outputs"]] == ["draft.md"]


def test_assemble_corrupt_outline_normalizes(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    (rd / "outline.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PipelineError, match="invalid_outline"):
        run_stage(rd, "assemble")


# ── run_stage 分派与错误归一 ──────────────────────────────────


def test_run_stage_unknown_stage(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError, match="unknown_stage"):
        run_stage(rd, "bogus")


def test_run_stage_non_command_stage(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError, match="not_command_stage"):
        run_stage(rd, "search")


def test_run_stage_invalid_meta_normalizes(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "meta.json", {"run_id": "x"})  # 缺 topic/site_id
    with pytest.raises(PipelineError, match="invalid_run"):
        run_stage(rd, "assemble")


# ── gates ────────────────────────────────────────────────────


def test_gates_produces_all_artifacts_and_receipt(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)

    result = run_stage(rd, "gates", [])

    assert result["ok"] is True
    assert result["degraded"] is False
    for artifact in GATE_ARTIFACTS:
        assert (rd / artifact).is_file(), artifact
    assert set(result["artifacts"]) == set(GATE_ARTIFACTS)

    receipt = json.loads(
        (rd / "provenance" / "gates" / "receipt.json").read_text(encoding="utf-8")
    )
    assert {out["path"] for out in receipt["outputs"]} == set(GATE_ARTIFACTS)
    assert receipt["inputs"][0]["path"] == "draft.md"


def test_gates_degraded_failed_validators_exact(tmp_path: Path) -> None:
    """R8-9: failed_validators 恰好只有 fail 级校验器名。"""
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)  # 门禁本身干净，避免混入 gate_checks
    mark_degraded(
        rd, "evidence", (Finding("evidence_keys_resolve", "证据键失效"),),
    )

    result = run_stage(rd, "gates", [])

    verification = json.loads((rd / "verification.json").read_text(encoding="utf-8"))
    assert verification["ok"] is False
    assert verification["failed_validators"] == ["evidence_keys_resolve"]
    assert verification["degraded"] is True
    assert result["ok"] is False
    assert result["degraded"] is True


def test_gates_predegraded_rerun_does_not_consume_budget(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)
    mark_degraded(
        rd, "evidence", (Finding("evidence_keys_resolve", "证据键失效"),),
    )
    before = quality_failures(rd, "gates")

    result = run_stage(rd, "gates", [])

    assert quality_failures(rd, "gates") == before
    assert result["degraded"] is True
    assert (rd / "provenance" / "gates" / "receipt.json").is_file()


def test_gates_failure_consumes_budget_then_degrades(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_failing_run(rd)

    first = run_stage(rd, "gates", [])
    assert first["ok"] is False
    assert first["degraded"] is False
    assert quality_failures(rd, "gates") == 1
    assert not (rd / "provenance" / "gates" / "receipt.json").is_file()

    second = run_stage(rd, "gates", [])
    assert second["degraded"] is True
    assert quality_failures(rd, "gates") == 2
    assert (rd / "provenance" / "gates" / "receipt.json").is_file()

    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "completed_degraded"
    verification = json.loads((rd / "verification.json").read_text(encoding="utf-8"))
    assert verification["ok"] is False
    assert verification["failed_validators"] == ["gate_checks"]


def test_gates_invalid_utf8_draft_normalizes(tmp_path: Path) -> None:
    """损坏草稿（非法 UTF-8）→ PipelineError(gates_failed)，不裸抛解码错误。"""
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)
    (rd / "draft.md").write_bytes(b"\xff\xfe\x00")

    with pytest.raises(PipelineError) as excinfo:
        run_stage(rd, "gates", [])

    assert excinfo.value.code == "gates_failed"


def test_stage_satisfied_gates_false_when_verification_not_ok(tmp_path: Path) -> None:
    """R8-12: 五份齐全但 verification.ok=false → gates 未满足（重发而非跳过）。"""
    rd = _make_run(tmp_path)
    _seed_gate_artifacts(rd, {"ok": False, "errors": ["引用失效"]})

    assert stage_satisfied(rd, "gates") is False


def test_stage_satisfied_gates_true_when_verification_ok(tmp_path: Path) -> None:
    """五份齐全且 verification.ok=true → gates 满足。"""
    rd = _make_run(tmp_path)
    _seed_gate_artifacts(rd, {"ok": True, "errors": []})

    assert stage_satisfied(rd, "gates") is True


def test_stage_satisfied_gates_true_for_degraded_run(tmp_path: Path) -> None:
    """降级 run 五份齐备即便 verification.ok=false，gates 也视为已收尾（仅对降级生效）。"""
    rd = _make_run(tmp_path)
    _seed_gate_artifacts(rd, {"ok": False, "failed_validators": ["evidence_keys_resolve"]})
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    meta["status"] = "completed_degraded"
    write_json(rd / "meta.json", meta)

    assert stage_satisfied(rd, "gates") is True
    # 同产物、状态改回 active → 放宽不生效，仍是 False。
    meta["status"] = "active"
    write_json(rd / "meta.json", meta)
    assert stage_satisfied(rd, "gates") is False


# ── export ───────────────────────────────────────────────────


def test_export_normal_run_writes_report_without_degraded(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)
    run_stage(rd, "gates", [])

    result = run_stage(rd, "export")

    assert result["ok"] is True
    assert result["degraded"] is False
    for artifact in EXPORT_ARTIFACTS:
        assert (rd / artifact).is_file(), artifact
    assert (rd / "export" / "verification_report.md").is_file()
    refs = json.loads((rd / "export" / "references.json").read_text(encoding="utf-8"))
    assert "degraded" not in refs

    receipt = json.loads(
        (rd / "provenance" / "export" / "receipt.json").read_text(encoding="utf-8")
    )
    assert {out["path"] for out in receipt["outputs"]} == set(EXPORT_ARTIFACTS)


def test_export_degraded_run_banner_references_and_idempotent(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)
    mark_degraded(
        rd, "evidence", (Finding("evidence_keys_resolve", "证据键失效"),),
    )
    run_stage(rd, "gates", [])

    first = run_stage(rd, "export")
    assert first["degraded"] is True

    report_md = (rd / "export" / "verification_report.md").read_text(encoding="utf-8")
    first_line = report_md.splitlines()[0]
    assert first_line.startswith(">")
    assert "降级交付" in first_line
    assert has_degraded_banner(report_md)
    assert report_md.count("降级交付") == 1

    refs = json.loads((rd / "export" / "references.json").read_text(encoding="utf-8"))
    assert refs.get("degraded") is True
    assert "entries" in refs  # 读-改-写不丢 entries

    # 再跑一次 export：横幅不叠加
    run_stage(rd, "export")
    report_md2 = (rd / "export" / "verification_report.md").read_text(encoding="utf-8")
    assert report_md2.count("降级交付") == 1


def test_export_stage_does_not_raise_when_gate_failed(tmp_path: Path) -> None:
    """export 走 allow_failed_gates=True，门禁失败也不抛错（R8-7）。"""
    rd = _make_run(tmp_path)
    _seed_failing_run(rd)
    run_stage(rd, "gates", [])  # 门禁失败（预算内，未降级）

    result = run_stage(rd, "export")

    assert result["ok"] is True
    for artifact in EXPORT_ARTIFACTS:
        assert (rd / artifact).is_file(), artifact


def test_export_stage_invalid_run_normalizes(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "meta.json", {})
    with pytest.raises(PipelineError, match="invalid_run"):
        run_stage(rd, "export")


# ── export_run allow_failed_gates（export 侧回归） ────────────


def test_export_run_allow_failed_gates_skips_gate_guard(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)
    run = load_run(rd)
    # 模拟 gates 阶段已落盘的干净报告；当前草稿的门禁会失败
    write_json(rd / "verification.json", {
        "ok": True, "errors": [], "warnings": [], "citations": ["p1"],
    })
    save_draft(run, "# 综述\n\n坏引用 [cite:missing]。\n")

    paths = export_run(run, allow_failed_gates=True)  # 不跑门禁、不抛错

    assert "@article{p1" in paths["bibtex"].read_text(encoding="utf-8")
    verification = json.loads((rd / "verification.json").read_text(encoding="utf-8"))
    assert verification["citations"] == ["p1"]  # 未被覆写


def test_export_run_allow_failed_gates_corrupt_verification(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_clean_run(rd)
    run = load_run(rd)
    (rd / "verification.json").write_text("{broken", encoding="utf-8")

    paths = export_run(run, allow_failed_gates=True)  # 损坏按空 citations 处理

    assert paths["bibtex"].is_file()
    assert paths["bibtex"].read_text(encoding="utf-8") == ""
