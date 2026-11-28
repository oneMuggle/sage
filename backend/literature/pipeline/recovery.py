# ruff: noqa: UP006, UP007, UP035, UP045
"""有界恢复 — 质量预算 + 降级标记。

磁盘持久化，重启不清零。
"""
from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from backend.literature.run_store import read_json, write_json

from .step_models import Finding

QUALITY_BUDGET = 2


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()  # noqa: UP017 — datetime.timezone.utc for Py3.8/3.10 compat


def _state_path(run_dir: Path) -> Path:
    return Path(run_dir) / "provenance" / "_recovery.json"


def load_state(run_dir: Path) -> Dict[str, Any]:
    raw = read_json(_state_path(run_dir), default={}) or {}
    if not isinstance(raw, dict):
        raw = {}
    stages = raw.get("stages", {}) or {}
    return {"stages": stages}


def _stage_state(run_dir: Path, stage: str) -> Dict[str, Any]:
    state = load_state(run_dir)
    return state["stages"].get(stage, {"used": 0, "budget": QUALITY_BUDGET})


def quality_failures(run_dir: Path, stage: str) -> int:
    return int(_stage_state(run_dir, stage).get("used", 0))


def note_quality_failure(
    run_dir: Path, stage: str,
) -> Tuple[int, bool]:
    """记录一次质量失败。返回 (used, exhausted)。"""
    state = load_state(run_dir)
    stage_state = state["stages"].setdefault(
        stage, {"used": 0, "budget": QUALITY_BUDGET}
    )
    stage_state["used"] = stage_state.get("used", 0) + 1
    write_json(_state_path(run_dir), state)
    used = stage_state["used"]
    return (used, used >= QUALITY_BUDGET)


def write_findings(
    run_dir: Path, stage: str, findings: Tuple[Finding, ...],
) -> None:
    """把 findings 写入 provenance/<stage>/findings.json 供 next 展示。"""
    prov = Path(run_dir) / "provenance" / stage
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "findings.json", {
        "findings": [f.to_dict() for f in findings],
    })


def clear_findings(run_dir: Path, stage: str) -> None:
    """成功发布后清除 findings。"""
    write_findings(run_dir, stage, ())


def mark_degraded(
    run_dir: Path, stage: str, findings: Tuple[Finding, ...],
) -> None:
    """标记 run 为 completed_degraded，写降级记录。"""
    rd = Path(run_dir)
    meta = read_json(rd / "meta.json", default={}) or {}
    meta["status"] = "completed_degraded"
    write_json(rd / "meta.json", meta)
    write_json(rd / "provenance" / "degraded.json", {
        "stage": stage,
        "marked_at": _now_iso(),
        "findings": [f.to_dict() for f in findings],
    })


def assert_degraded_complete(
    run_dir: Path,
) -> Tuple[bool, Tuple[str, ...]]:
    """检查降级五项标记是否齐全。返回 (ok, missing)。"""
    rd = Path(run_dir)
    missing: List[str] = []
    meta = read_json(rd / "meta.json", default={}) or {}
    if meta.get("status") != "completed_degraded":
        missing.append("meta.status != completed_degraded")
    vg = read_json(rd / "verification.json", default={}) or {}
    if vg.get("ok") is not False:
        missing.append("verification.json.ok != false")
    if not (rd / "provenance" / "degraded.json").is_file():
        missing.append("degraded.json missing")
    vrp = rd / "export" / "verification_report.md"
    if vrp.is_file():
        text = vrp.read_text(encoding="utf-8")
        if "⚠️ 降级交付" not in text:
            missing.append("verification_report.md 缺降级横幅")
    else:
        missing.append("export/verification_report.md missing")
    refs = read_json(rd / "export" / "references.json", default={}) or {}
    if refs.get("degraded") is not True:
        missing.append("references.json.degraded != true")
    return (not missing, tuple(missing))
