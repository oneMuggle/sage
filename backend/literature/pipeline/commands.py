# ruff: noqa: UP006, UP007, UP035, UP045
"""确定性阶段：assemble / gates / export。

没有 LLM 参与，纯确定性执行。三个阶段统一返回摘要（绝不回传产物正文）。
"""
from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from backend.literature.export import export_run
from backend.literature.gates import extract_claims, run_gates, verify_claims
from backend.literature.integrity import run_integrity_gate
from backend.literature.ledger import build_ledger
from backend.literature.pipeline_models import GateReport, outline_from_dict
from backend.literature.report import build_verification_report
from backend.literature.rubric import review_run
from backend.literature.run_store import (
    atomic_write_text,
    list_evidence,
    list_papers,
    load_run,
    read_draft,
    read_json,
    save_claims,
    save_draft,
    write_json,
)
from backend.literature.verify import apply_evidence_support, verify_run_metadata

from .phases import (
    DRAFT_DIR,
    EXPORT_ARTIFACTS,
    GATE_ARTIFACTS,
    find_phase,
    outline_sections,
)
from .recovery import (
    degraded_banner_line,
    has_degraded_banner,
    mark_degraded,
    note_quality_failure,
    write_findings,
)
from .step_models import Finding, PipelineError, read_json_safe, sha256_file


def _now_iso() -> str:
    # Py3.8/3.10 兼容：datetime.timezone.utc
    return datetime.datetime.now(datetime.timezone.utc).isoformat()  # noqa: UP017


def _load_run_or_raise(rd: Path):
    """读 meta.json 建 LiteratureRun；损坏/缺字段归一为 PipelineError。"""
    try:
        return load_run(rd)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise PipelineError("invalid_run", f"meta.json 无效: {exc}") from exc


def _existing_artifacts(rd: Path, rels: Sequence[str]) -> Sequence[str]:
    """过滤出实际存在的 run 相对路径。"""
    return [rel for rel in rels if (rd / rel).is_file()]


def _result(
    stage: str,
    rd: Path,
    rels: Sequence[str],
    *,
    ok: bool,
    errors: Sequence[str] = (),
    warnings: Sequence[str] = (),
    degraded: bool = False,
) -> Dict[str, Any]:
    """统一的阶段摘要形状（R8-14）。"""
    return {
        "stage": stage,
        "ok": ok,
        "artifacts": list(_existing_artifacts(rd, rels)),
        "errors": list(errors),
        "warnings": list(warnings),
        "degraded": degraded,
    }


def _receipt_input_paths(rd: Path, stage: str) -> Sequence[str]:
    """命令阶段 receipt 记录的真实输入集（静态最小集 + 动态输入）。

    失效传播基于 receipt 的输入哈希；命令阶段实际读过的文件不止
    ``PhaseSpec.inputs``：assemble 还读 ``draft_sections/*.md``（分节
    重写后下游必须失效），gates 还读 ``papers.jsonl`` / ``evidence.jsonl``，
    export 还读 ``papers.jsonl``。
    """
    paths = list(find_phase(rd, stage).inputs)
    if stage == "assemble":
        paths += [f"{DRAFT_DIR}/{sid}.md" for sid in outline_sections(rd)]
    elif stage == "gates":
        paths += ["papers.jsonl", "evidence.jsonl"]
    elif stage == "export":
        paths += ["papers.jsonl"]
    return paths


def _write_receipt(rd: Path, stage: str) -> None:
    """命令阶段完成标记：全部输出落盘后记录输入/输出 sha256（R8-16.4）。"""
    phase = find_phase(rd, stage)
    receipt = {
        "stage": stage,
        "recorded_at": _now_iso(),
        "command": True,
        "inputs": [
            {"path": rel, "sha256": sha256_file(rd / rel)}
            for rel in _receipt_input_paths(rd, stage)
        ],
        "outputs": [
            {"path": rel, "sha256": sha256_file(rd / rel)} for rel in phase.outputs
        ],
    }
    write_json(rd / "provenance" / stage / "receipt.json", receipt)


def _assemble(run_dir: Path) -> Dict[str, Any]:
    """按 outline 顺序拼 draft_sections/*.md → draft.md。"""
    rd = Path(run_dir)
    run = _load_run_or_raise(rd)
    try:
        outline_raw = read_json(rd / "outline.json")
    except (ValueError, OSError) as exc:
        # 损坏的 JSON 不得击穿 record/run（R8-4）。
        raise PipelineError("invalid_outline", f"outline.json 损坏: {exc}") from exc
    if not isinstance(outline_raw, dict):
        raise PipelineError("missing_outline", "outline.json 不存在或无效")
    try:
        outline = outline_from_dict(outline_raw)
    except ValueError as exc:
        raise PipelineError("invalid_outline", str(exc)) from exc

    parts = []
    for section in outline.sections:
        section_path = rd / DRAFT_DIR / f"{section.id}.md"
        if not section_path.is_file():
            raise PipelineError(
                "missing_section_draft", f"分节稿缺失: {section.id}",
            )
        try:
            parts.append(section_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise PipelineError(
                "invalid_section_draft", f"分节稿无法读取: {section.id}",
            ) from exc
    full = "\n\n---\n\n".join(parts)
    try:
        save_draft(run, full)
    except ValueError as exc:
        raise PipelineError("empty_draft", str(exc)) from exc

    _write_receipt(rd, "assemble")
    return _result("assemble", rd, find_phase(rd, "assemble").outputs, ok=True)


def _rewrite_verification_degraded(rd: Path, report: GateReport) -> None:
    """把 verification.json 改写为降级版（ok=false + failed_validators + degraded）。"""
    raw = read_json_safe(rd / "provenance" / "degraded.json", default={}) or {}
    if not isinstance(raw, dict):
        raw = {}
    failed = {
        str(item.get("code"))
        for item in (raw.get("findings") or [])
        if isinstance(item, dict) and item.get("code")
    }
    if not report.ok:
        failed.add("gate_checks")
    if not failed:
        # spec 第 3 项要求 failed_validators 非空 —— 兜底至少记门禁自身。
        failed.add("gate_checks")
    payload = report.to_dict()
    payload["ok"] = False
    payload["failed_validators"] = sorted(failed)
    payload["degraded"] = True
    write_json(rd / "verification.json", payload)


def _gates(
    run_dir: Path, lookups: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """跑门禁并产出全部五份 GATE_ARTIFACTS。"""
    rd = Path(run_dir)
    run = _load_run_or_raise(rd)
    try:
        report = run_gates(run)
        # run_gates 只写 verification.json；其余四份按真实配方在此补齐（R8-11）。
        claims = extract_claims(read_draft(run))
        paper_keys = {paper.paper_key for paper in list_papers(run)}
        verified = verify_claims(claims, paper_keys)
        verified = apply_evidence_support(verified, list_evidence(run))
        save_claims(run, verified)
        verify_run_metadata(run, lookups, min_consensus=2)
        build_ledger(run)
        review_run(run)  # 读前四份产物，必须最后跑
        run_integrity_gate(run)  # 只读审计，额外写 integrity_gate.json
    except PipelineError:
        raise  # 领域错误原样透传，不重复包装
    except (ValueError, KeyError, TypeError, OSError) as exc:
        # 损坏的磁盘数据（如非法 UTF-8 的 draft.md）不得以裸异常击穿命令层。
        raise PipelineError(
            "gates_failed", f"门禁执行失败（数据损坏）: {exc}"
        ) from exc

    meta = read_json_safe(rd / "meta.json", default={}) or {}
    if not isinstance(meta, dict):
        meta = {}
    errors = [str(message) for message in report.errors]
    warnings = [str(message) for message in report.warnings]

    if meta.get("status") == "completed_degraded":
        # 降级收尾：预算已尽，不再计数，只改写 verification.json 保住标记（R8-12.3）。
        _rewrite_verification_degraded(rd, report)
        _write_receipt(rd, "gates")
        return _result(
            "gates", rd, GATE_ARTIFACTS,
            ok=False, errors=errors, warnings=warnings, degraded=True,
        )

    if report.ok:
        write_findings(rd, "gates", ())
        _write_receipt(rd, "gates")
        return _result(
            "gates", rd, GATE_ARTIFACTS, ok=True,
            errors=errors, warnings=warnings,
        )

    # 门禁失败 = 质量失败（R8-12）：预算内不写 receipt，next 重发 gates。
    findings = tuple(Finding("gate_checks", message) for message in report.errors)
    write_findings(rd, "gates", findings)
    _used, exhausted = note_quality_failure(rd, "gates")
    if exhausted:
        mark_degraded(rd, "gates", findings)
        _rewrite_verification_degraded(rd, report)
        _write_receipt(rd, "gates")
        return _result(
            "gates", rd, GATE_ARTIFACTS,
            ok=False, errors=errors, warnings=warnings, degraded=True,
        )
    return _result(
        "gates", rd, GATE_ARTIFACTS,
        ok=False, errors=errors, warnings=warnings,
    )


def _export_stage(run_dir: Path) -> Dict[str, Any]:
    """跑 export（允许降级），产出三件套 + 核验报告。"""
    rd = Path(run_dir)
    run = _load_run_or_raise(rd)
    try:
        export_run(run, allow_failed_gates=True)
    except Exception as exc:  # noqa: BLE001 — 统一归一为流水线错误
        raise PipelineError("export_failed", str(exc)) from exc
    # 正常 run 也要产出核验报告（M5 真机验收检查项，R8-16.3）。
    build_verification_report(run)

    meta = read_json_safe(rd / "meta.json", default={}) or {}
    if not isinstance(meta, dict):
        meta = {}
    degraded = meta.get("status") == "completed_degraded"
    if degraded:
        report_path = rd / "export" / "verification_report.md"
        if report_path.is_file():
            try:
                text = report_path.read_text(encoding="utf-8")
            except (ValueError, OSError):
                text = None
            if text is not None and not has_degraded_banner(text):
                atomic_write_text(
                    report_path, degraded_banner_line() + "\n\n" + text,
                )
        refs_path = rd / "export" / "references.json"
        refs = read_json_safe(refs_path, default={}) or {}
        if not isinstance(refs, dict):
            refs = {}
        if refs.get("degraded") is not True:
            refs["degraded"] = True
            write_json(refs_path, refs)

    _write_receipt(rd, "export")
    return _result("export", rd, EXPORT_ARTIFACTS, ok=True, degraded=degraded)


def run_stage(
    run_dir: Path, stage: str, lookups: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """执行确定性阶段（持 run.lock），返回该阶段摘要。"""
    from backend.literature.run_lock import RunLockBusy, acquire_run_lock

    rd = Path(run_dir)
    find_phase(rd, stage)  # 未知名 → PipelineError("unknown_stage")
    try:
        with acquire_run_lock(rd):
            if stage == "assemble":
                return _assemble(rd)
            if stage == "gates":
                return _gates(rd, lookups)
            if stage == "export":
                return _export_stage(rd)
    except RunLockBusy as exc:
        raise PipelineError("run_locked", str(exc)) from exc
    raise PipelineError("not_command_stage", f"{stage} 不是确定性阶段")
