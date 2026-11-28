# ruff: noqa: UP006, UP007, UP035, UP045
"""有界恢复 — 质量预算 + 降级标记。

磁盘持久化，重启不清零。
"""
from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from backend.literature.run_store import read_json, write_json

from .step_models import Finding, PipelineError

QUALITY_BUDGET = 2

# 降级横幅的**唯一文本来源**。写出侧（Task 8 的 export stage）与判定侧
# （assert_degraded_complete）共用，杜绝二次漂移。
DEGRADED_BANNER_ICON = "⚠️"  # 写出形态（含 emoji 变体选择符 U+FE0F）
DEGRADED_BANNER_MARKER = "降级交付"
_WARNING_SIGN = "⚠"  # U+26A0 WARNING SIGN，不含变体选择符
_VARIATION_SELECTOR_16 = "️"  # U+FE0F VARIATION SELECTOR-16


def degraded_banner_line() -> str:
    """降级交付横幅首行。写出侧与判定侧共用同一常量，避免文本漂移。"""
    return (
        f"> {DEGRADED_BANNER_ICON} **{DEGRADED_BANNER_MARKER}**："
        "本流水线存在质量校验失败，产物保留供人工审阅，"
        "但**不应作为最终结论引用**。"
    )


def has_degraded_banner(text: str) -> bool:
    """判断文本是否带降级横幅（对 markdown 装饰与 emoji 变体不敏感）。"""
    normalized = text.replace("*", "").replace("`", "").replace(">", "").replace("#", "")
    normalized = normalized.replace(_VARIATION_SELECTOR_16, "")
    return _WARNING_SIGN in normalized and DEGRADED_BANNER_MARKER in normalized


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()  # noqa: UP017 — datetime.timezone.utc for Py3.8/3.10 compat


def _read_json_safe(path: Path, default: Any = None) -> Any:
    """读 JSON；文件缺失或语法损坏时返回 default，绝不抛异常。"""
    try:
        return read_json(path, default=default)
    except (ValueError, OSError):
        return default


def _read_meta_strict(rd: Path) -> Dict[str, Any]:
    """读 meta.json。缺失或损坏时抛 PipelineError —— 绝不伪造或覆盖 meta。"""
    path = rd / "meta.json"
    if not path.is_file():
        raise PipelineError("meta_missing", "meta.json 不存在，无法标记降级")
    try:
        raw = read_json(path)
    except (ValueError, OSError) as exc:
        raise PipelineError("meta_corrupt", f"meta.json 损坏: {exc}") from exc
    if not isinstance(raw, dict):
        raise PipelineError("meta_corrupt", "meta.json 不是 JSON 对象")
    return raw


def _as_int(value: Any, default: int = 0) -> int:
    """取整数；非数值或 None 时返回 default。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _state_path(run_dir: Path) -> Path:
    return Path(run_dir) / "provenance" / "_recovery.json"


def load_state(run_dir: Path) -> Dict[str, Any]:
    """读恢复状态。

    本文件（``provenance/_recovery.json``）由 recovery 模块独占；只有 ``stages``
    会被保留，其余顶层键在回写时丢弃。``stages`` 及其成员必须是 dict，否则按缺省
    处理（不抛异常）。
    """
    raw = _read_json_safe(_state_path(run_dir), default={}) or {}
    if not isinstance(raw, dict):
        raw = {}
    stages = raw.get("stages")
    if not isinstance(stages, dict):
        stages = {}
    return {"stages": stages}


def _stage_state(run_dir: Path, stage: str) -> Dict[str, Any]:
    state = load_state(run_dir)
    stage_state = state["stages"].get(stage)
    if not isinstance(stage_state, dict):
        return {"used": 0, "budget": QUALITY_BUDGET}
    return stage_state


def quality_failures(run_dir: Path, stage: str) -> int:
    return _as_int(_stage_state(run_dir, stage).get("used", 0))


def note_quality_failure(
    run_dir: Path, stage: str,
) -> Tuple[int, bool]:
    """记录一次质量失败。返回 (used, exhausted)。"""
    state = load_state(run_dir)
    stage_state = state["stages"].get(stage)
    if not isinstance(stage_state, dict):
        stage_state = {"used": 0, "budget": QUALITY_BUDGET}
        state["stages"][stage] = stage_state
    stage_state["used"] = _as_int(stage_state.get("used", 0)) + 1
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
    """标记 run 为 completed_degraded，写降级记录。

    meta.json 缺失或损坏时抛 ``PipelineError`` —— 绝不伪造或覆盖 meta。
    """
    rd = Path(run_dir)
    meta = _read_meta_strict(rd)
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
    """检查降级五项标记是否齐全。返回 (ok, missing)。

    只读检查器：读全部标记，但一项都不写。
    """
    rd = Path(run_dir)
    missing: List[str] = []
    meta = _read_json_safe(rd / "meta.json", default={}) or {}
    if not isinstance(meta, dict):
        meta = {}
    if meta.get("status") != "completed_degraded":
        missing.append("meta.status != completed_degraded")
    vg = _read_json_safe(rd / "verification.json", default={}) or {}
    if not isinstance(vg, dict):
        vg = {}
    if vg.get("ok") is not False:
        missing.append("verification.json.ok != false")
    failed_validators = vg.get("failed_validators")
    if not isinstance(failed_validators, list) or not failed_validators:
        missing.append("verification.json.failed_validators 为空")
    if not (rd / "provenance" / "degraded.json").is_file():
        missing.append("degraded.json missing")
    vrp = rd / "export" / "verification_report.md"
    if vrp.is_file():
        try:
            text = vrp.read_text(encoding="utf-8")
        except (OSError, ValueError):
            text = ""
        if not has_degraded_banner(text):
            missing.append("verification_report.md 缺降级横幅")
    else:
        missing.append("export/verification_report.md missing")
    refs = _read_json_safe(rd / "export" / "references.json", default={}) or {}
    if not isinstance(refs, dict):
        refs = {}
    if refs.get("degraded") is not True:
        missing.append("references.json.degraded != true")
    return (not missing, tuple(missing))
