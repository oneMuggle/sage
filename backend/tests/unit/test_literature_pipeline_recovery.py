# backend/tests/unit/test_literature_pipeline_recovery.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线恢复 — 单元 + 契约测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.literature.pipeline.recovery import (
    QUALITY_BUDGET,
    assert_degraded_complete,
    clear_findings,
    degraded_banner_line,
    has_degraded_banner,
    load_state,
    mark_degraded,
    note_quality_failure,
    quality_failures,
    write_findings,
)
from backend.literature.pipeline.step_models import Finding, PipelineError
from backend.literature.run_store import create_run, write_json


def _make_run(tmp_path: Path, topic: str = "test topic") -> Path:
    """创建带 contract_version 的 run_dir。"""
    run = create_run(tmp_path, topic=topic, site_id="xueshu789")
    return run.run_dir


# ── Step 6: recovery ────────────────────────────────────────


def test_quality_budget_is_two() -> None:
    assert QUALITY_BUDGET == 2


def test_note_quality_failure_increments_and_exhausts(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert quality_failures(rd, "search") == 0
    used1, exhausted1 = note_quality_failure(rd, "search")
    assert used1 == 1
    assert exhausted1 is False
    used2, exhausted2 = note_quality_failure(rd, "search")
    assert used2 == 2
    assert exhausted2 is True


def test_write_and_clear_findings(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_findings(rd, "search", (Finding(code="x", message="y"),))
    p = rd / "provenance" / "search" / "findings.json"
    assert p.is_file()
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert len(raw["findings"]) == 1
    clear_findings(rd, "search")
    raw2 = json.loads(p.read_text(encoding="utf-8"))
    assert raw2["findings"] == []


def test_mark_degraded_sets_meta_status(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    mark_degraded(rd, "search", ())
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "completed_degraded"
    assert (rd / "provenance" / "degraded.json").is_file()


# ── Step 6 修复轮 1: recovery 的降级判定与容错 ─────────────────


def test_load_state_on_empty_run_dir(tmp_path: Path) -> None:
    """FX6-7：load_state 必须有直接断言（空目录 → 空 stages）。"""
    assert load_state(tmp_path) == {"stages": {}}


def test_load_state_after_note_quality_failure(tmp_path: Path) -> None:
    """FX6-7：load_state 必须有直接断言（记录失败后能读回 used / budget）。"""
    rd = _make_run(tmp_path)
    note_quality_failure(rd, "search")
    stage_state = load_state(rd)["stages"]["search"]
    assert stage_state["used"] == 1
    assert stage_state["budget"] == QUALITY_BUDGET


def test_degraded_banner_line_matches_task8_r8_3_text() -> None:
    """FX6-1：横幅首行必须与 Task 8 R8-3 固定文案逐字一致。"""
    assert degraded_banner_line() == (
        "> ⚠️ **降级交付**：本流水线存在质量校验失败，"
        "产物保留供人工审阅，但**不应作为最终结论引用**。"
    )


@pytest.mark.parametrize(
    "text",
    [
        "> ⚠️ **降级交付**：本流水线存在质量校验失败。",
        "> ⚠ **降级交付**：本流水线存在质量校验失败。",
        "> ⚠️ 降级交付：本流水线存在质量校验失败。",
        "## ⚠️ **降级交付**",
        "`⚠️ 降级交付`",
    ],
)
def test_has_degraded_banner_tolerates_markdown_decoration(text: str) -> None:
    """FX6-1：判定对加粗 / 引用 / 反引号 / emoji 变体不敏感。"""
    assert has_degraded_banner(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "普通正文，没有横幅。",
        "降级交付",  # 缺少 ⚠ → 不算有横幅
        "> ⚠️ 只是警告，没有降级标记。",
    ],
)
def test_has_degraded_banner_rejects_text_without_marker(text: str) -> None:
    assert has_degraded_banner(text) is False


def _write_fully_degraded_run(rd: Path) -> None:
    """铺齐降级五项标记（meta / verification / degraded.json / 横幅 / references）。"""
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    meta["status"] = "completed_degraded"
    write_json(rd / "meta.json", meta)
    write_json(rd / "verification.json", {
        "ok": False,
        "failed_validators": ["bad_key"],
    })
    write_json(rd / "provenance" / "degraded.json", {
        "stage": "search",
        "findings": [],
    })
    export = rd / "export"
    export.mkdir(parents=True, exist_ok=True)
    (export / "verification_report.md").write_text(
        degraded_banner_line() + "\n\n正文\n", encoding="utf-8"
    )
    write_json(export / "references.json", {"degraded": True})


def test_assert_degraded_complete_when_all_markers_present(tmp_path: Path) -> None:
    """FX6-8 场景 1：五项齐全 → ok is True 且 missing 为空。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    ok, missing = assert_degraded_complete(rd)
    assert ok is True
    assert missing == ()


def test_assert_degraded_complete_when_banner_missing(tmp_path: Path) -> None:
    """FX6-8 场景 2：横幅缺失 → ok is False 且 missing 指出缺横幅。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    (rd / "export" / "verification_report.md").write_text(
        "没有横幅的正文\n", encoding="utf-8"
    )
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("verification_report.md 缺降级横幅" in m for m in missing)


def test_assert_degraded_complete_when_failed_validators_empty(
    tmp_path: Path,
) -> None:
    """FX6-8 场景 3：failed_validators 为空 → ok is False 且 missing 指出该项。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    write_json(rd / "verification.json", {"ok": False, "failed_validators": []})
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("failed_validators" in m for m in missing)


def test_assert_degraded_complete_when_failed_validators_absent(
    tmp_path: Path,
) -> None:
    """FX6-2：failed_validators 字段缺失同样算缺失。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    write_json(rd / "verification.json", {"ok": False})
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("failed_validators" in m for m in missing)


def test_assert_degraded_complete_survives_corrupt_verification_json(
    tmp_path: Path,
) -> None:
    """FX6-3：损坏的 verification.json 不得击穿恢复路径。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    (rd / "verification.json").write_text("{not json", encoding="utf-8")
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("verification.json.ok != false" in m for m in missing)


def test_assert_degraded_complete_survives_corrupt_meta_json(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    (rd / "meta.json").write_text("{not json", encoding="utf-8")
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("meta.status" in m for m in missing)


def test_mark_degraded_rejects_missing_meta(tmp_path: Path) -> None:
    """FX6-3：meta.json 缺失 → PipelineError，且不得伪造 meta.json。"""
    rd = tmp_path / "no-meta-run"
    rd.mkdir(parents=True, exist_ok=True)
    with pytest.raises(PipelineError) as excinfo:
        mark_degraded(rd, "search", ())
    assert excinfo.value.code == "meta_missing"
    assert not (rd / "meta.json").exists()
    assert not (rd / "provenance" / "degraded.json").exists()


def test_mark_degraded_rejects_corrupt_meta_without_overwriting(
    tmp_path: Path,
) -> None:
    """FX6-3：meta.json 损坏 → PipelineError，且原文件不被覆盖。"""
    rd = _make_run(tmp_path)
    (rd / "meta.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PipelineError) as excinfo:
        mark_degraded(rd, "search", ())
    assert excinfo.value.code == "meta_corrupt"
    assert (rd / "meta.json").read_text(encoding="utf-8") == "{not json"


def test_mark_degraded_rejects_non_object_meta(tmp_path: Path) -> None:
    """FX6-3：meta.json 不是 JSON 对象 → PipelineError(meta_corrupt)。"""
    rd = _make_run(tmp_path)
    write_json(rd / "meta.json", ["not", "an", "object"])
    with pytest.raises(PipelineError) as excinfo:
        mark_degraded(rd, "search", ())
    assert excinfo.value.code == "meta_corrupt"


def test_mark_degraded_preserves_meta_identity_fields(tmp_path: Path) -> None:
    """FX6-3：降级标记不得抹掉 meta 的身份信息。"""
    rd = _make_run(tmp_path, topic="保留我")
    mark_degraded(rd, "search", ())
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    assert meta["topic"] == "保留我"
    assert meta["run_id"]
    assert meta["status"] == "completed_degraded"


def test_load_state_survives_corrupt_recovery_json(tmp_path: Path) -> None:
    """FX6-3：损坏的 _recovery.json → 空 stages，不抛异常。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    (prov / "_recovery.json").write_text("{not json", encoding="utf-8")
    assert load_state(rd) == {"stages": {}}


def test_note_quality_failure_survives_non_numeric_used(tmp_path: Path) -> None:
    """FX6-4：used 是字符串 / None 时不得抛 TypeError。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {"search": {"used": "1"}}})
    used, exhausted = note_quality_failure(rd, "search")
    assert used == 2
    assert exhausted is True


def test_quality_failures_survives_non_numeric_used(tmp_path: Path) -> None:
    """FX6-4：quality_failures 遇 None 不得抛 TypeError。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {"search": {"used": None}}})
    assert quality_failures(rd, "search") == 0


def test_load_state_survives_non_dict_stages(tmp_path: Path) -> None:
    """FX6-5：stages 是列表 → 按空处理。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": ["search"]})
    assert load_state(rd) == {"stages": {}}


def test_note_quality_failure_survives_non_dict_stage_member(tmp_path: Path) -> None:
    """FX6-5：stages 成员是列表 → 用新的 dict 覆盖，不得原地修改。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {"search": ["oops"]}})
    used, exhausted = note_quality_failure(rd, "search")
    assert used == 1
    assert exhausted is False
    assert load_state(rd)["stages"]["search"]["used"] == 1


def test_note_quality_failure_drops_unknown_top_level_keys(tmp_path: Path) -> None:
    """FX6-6：本模块独占 _recovery.json，除 stages 外的顶层键回写时丢弃。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {}, "unknown": 1})
    note_quality_failure(rd, "search")
    raw = json.loads((prov / "_recovery.json").read_text(encoding="utf-8"))
    assert "unknown" not in raw
    assert "stages" in raw
