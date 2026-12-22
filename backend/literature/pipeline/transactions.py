# ruff: noqa: UP006, UP007, UP035, UP045
"""事务三元组：prepare / record / receipt。

prepare 为阶段写 request；record 把 result 发布为产物、跑校验器、写 receipt，
并在质量校验失败预算耗尽时标记降级。
"""
from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.literature.pipeline_models import outline_from_dict
from backend.literature.run_lock import RunLockBusy, acquire_run_lock
from backend.literature.run_store import atomic_write_text, read_json, write_json

from .phases import find_phase, validate_section_id
from .prompts import PROMPTS
from .recovery import (
    clear_findings,
    mark_degraded,
    note_quality_failure,
    write_findings,
)
from .step_models import (
    Finding,
    PipelineError,
    ProvenanceRequest,
    RecordCode,
    RecordOutcome,
    StepKind,
    canonical_json,
    read_json_safe,
    sha256_file,
    sha256_text,
)
from .validators import run_validators


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017 — py38 兼容


def _make_request_id() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")  # noqa: UP017 — py38 兼容
    suffix = secrets.token_hex(3)
    return f"lit-{ts}-{suffix}"


def _snapshot_inputs(run_dir: Path, paths) -> tuple:
    """为每个输入路径算 sha256；缺失即抛错。"""
    result = []
    for rel in paths:
        full = Path(run_dir) / rel
        h = sha256_file(full)
        if h is None:
            raise PipelineError("missing_input", f"输入文件缺失: {rel}")
        result.append({"path": rel, "sha256": h})
    return tuple(result)


def _render_prompt(phase, run_dir: Path) -> Optional[str]:
    """根据 phase.prompt_file 渲染提示词模板。"""
    if not phase.prompt_file:
        return None
    template = PROMPTS.get(phase.prompt_file)
    if template is None:
        return None
    meta = read_json(Path(run_dir) / "meta.json", default={}) or {}
    topic = str(meta.get("topic", ""))
    scope_data = read_json(Path(run_dir) / "scope.json", default={}) or {}
    scope = str(scope_data.get("answer", ""))
    return template.format(
        topic=topic, scope=scope, stage=phase.stage,
        section_id=(
            phase.stage.replace("draft_section_", "") if phase.is_dynamic else ""
        ),
        section_title=(
            phase.title.replace("撰写分节草稿：", "")
            if phase.is_dynamic else ""
        ),
    )


def read_request(run_dir: Path, stage: str) -> Optional[ProvenanceRequest]:
    """读 provenance/<stage>/request.json；不存在返回 None。"""
    raw = read_json(Path(run_dir) / "provenance" / stage / "request.json")
    if not isinstance(raw, dict):
        return None
    try:
        return ProvenanceRequest.from_dict(raw)
    except (KeyError, TypeError, ValueError):
        return None


def _require_llm_stage(rd: Path, stage: str):
    """prepare/record 只驱动 LLM 阶段；确定性阶段走 run，scope 由用户答复直接落盘。"""
    if stage.startswith("draft_section_"):
        sid = stage[len("draft_section_"):]
        if not validate_section_id(sid):
            raise PipelineError("invalid_section_id", f"section.id 非法: {sid!r}")
    phase = find_phase(rd, stage)
    if phase.kind != StepKind.LLM_STEP:
        raise PipelineError(
            "not_llm_stage",
            f"阶段 {stage!r} 不是 LLM 阶段（kind={phase.kind}）；"
            "确定性阶段请用 run，scope_confirm 由用户答复直接写 scope.json",
        )
    return phase


@contextmanager
def _run_lock(rd: Path):
    """事务级 run 咨询锁：忙 → PipelineError("run_locked")。"""
    try:
        with acquire_run_lock(rd):
            yield
    except RunLockBusy as exc:
        raise PipelineError("run_locked", str(exc)) from exc


def prepare(run_dir: Path, stage: str) -> ProvenanceRequest:
    """为阶段 prepare 请求（持 run.lock）；幂等语义见 _prepare_unlocked。"""
    rd = Path(run_dir)
    with _run_lock(rd):
        return _prepare_unlocked(rd, stage)


def _prepare_unlocked(rd: Path, stage: str) -> ProvenanceRequest:
    """为阶段 prepare 请求：写 prompt.md + request.json。

    幂等：若已存在 request 且输入 sha256 全匹配，直接返回旧 request。
    输入变更 → 新 request_id。
    """
    phase = _require_llm_stage(rd, stage)

    inputs = _snapshot_inputs(rd, phase.inputs)

    existing = read_request(rd, stage)
    if existing is not None:
        existing_inputs = {i["path"]: i["sha256"] for i in existing.inputs}
        current_inputs = {i["path"]: i["sha256"] for i in inputs}
        if (existing_inputs == current_inputs
                and set(existing.expected_outputs) == set(phase.outputs)):
            return existing

    prov_dir = rd / "provenance" / stage
    prov_dir.mkdir(parents=True, exist_ok=True)
    prompt_text = _render_prompt(phase, rd)
    prompt_path = None
    prompt_sha = None
    if prompt_text is not None:
        prompt_path = f"provenance/{stage}/prompt.md"
        (prov_dir / "prompt.md").write_text(prompt_text, encoding="utf-8")
        prompt_sha = sha256_text(prompt_text)

    request = ProvenanceRequest(
        request_id=_make_request_id(),
        stage=stage,
        prepared_at=_now_iso(),
        inputs=inputs,
        expected_outputs=phase.outputs,
        prompt_path=prompt_path,
        prompt_sha256=prompt_sha,
    )
    write_json(prov_dir / "request.json", request.to_dict())
    return request


# ── record：把 result 发布为产物 ─────────────────────────────

_PARTS_MERGE_LIMIT = 64


def _normalize_run_relative(path: str, run_dir: Path) -> Path:
    """把相对路径归一化到 run_dir 内，拒绝绝对路径与越界。"""
    raw = str(path).replace("\\", "/")
    # 绝对路径（POSIX "/x" 或 Windows 驱动器 "C:/x"）一律视为越界。
    if raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise PipelineError("path_escape", f"路径越界: {path}")
    rel = raw.lstrip("/")
    if not rel or ".." in rel.split("/"):
        raise PipelineError("path_escape", f"路径越界: {path}")
    resolved = (Path(run_dir) / rel).resolve()
    run_root = Path(run_dir).resolve()
    try:
        resolved.relative_to(run_root)
    except ValueError:
        raise PipelineError("path_escape", f"路径越界: {path}")
    return resolved


def _serialize_artifact(key: str, content: Any) -> str:
    """把 result.artifacts 的值序列化成确定性落盘文本。

    str 原样；.jsonl + list → 每行一条 canonical JSON；
    其余一律 canonical JSON。哈希与落盘都基于同一份文本。
    """
    if isinstance(content, str):
        return content
    if key.endswith(".jsonl") and isinstance(content, list):
        return "".join(canonical_json(row) + "\n" for row in content)
    return canonical_json(content) + "\n"


def _contract_rejected(
    run_dir: Path, stage: str, findings: List[Finding],
) -> RecordOutcome:
    """契约拒绝：findings 写回步骤（供 next 回填），不消耗质量预算。"""
    tuple_findings = tuple(findings)
    write_findings(run_dir, stage, tuple_findings)
    return RecordOutcome(
        ok=False,
        code=RecordCode.CONTRACT_REJECTED,
        findings=tuple_findings,
    )


def _load_result_parts(
    run_dir: Path, stage: str,
) -> Tuple[List[Tuple[str, dict]], List[Finding]]:
    """读 provenance/<stage>/result.parts/*.json（按文件名序，最多 64 片）。

    返回 ``(文件名, payload)`` 列表，调用方据此在 finding 中标注真实分片名
    （而非跳过损坏片后重排的下标）。单片损坏（非法 JSON / 读不出 / 编码错误）
    → 跳过该片并记一条 ``part_unreadable`` finding，绝不让异常击穿 record。
    """
    parts_dir = Path(run_dir) / "provenance" / stage / "result.parts"
    if not parts_dir.is_dir():
        return [], []
    parts: List[Tuple[str, dict]] = []
    findings: List[Finding] = []
    for part_path in sorted(parts_dir.glob("*.json"))[:_PARTS_MERGE_LIMIT]:
        try:
            raw = read_json(part_path)
        except (ValueError, OSError) as exc:
            findings.append(Finding(
                "part_unreadable",
                f"result.parts 分片 {part_path.name} 损坏: {exc}",
                (f"provenance/{stage}/result.parts/{part_path.name}",),
            ))
            continue
        if isinstance(raw, dict):
            parts.append((part_path.name, raw))
    return parts, findings


def _existing_receipt(run_dir: Path, stage: str) -> Optional[dict]:
    """读 provenance/<stage>/receipt.json；缺失或损坏均视为没有 receipt。"""
    path = Path(run_dir) / "provenance" / stage / "receipt.json"
    try:
        raw = read_json(path)
    except (ValueError, OSError):
        return None
    return raw if isinstance(raw, dict) else None


def _write_receipt(
    receipt_path: Path,
    request_id: str,
    recorded_at: str,
    published: List[dict],
    validators: Optional[dict] = None,
) -> None:
    """写 receipt。分两段写：先 published[]，跑完校验器再补 validators。"""
    write_json(receipt_path, {
        "request_id": request_id,
        "recorded_at": recorded_at,
        "published": published,
        "validators": validators,
    })


def record(
    run_dir: Path, stage: str, result_payload: dict,
) -> RecordOutcome:
    """把 result.json 内容发布为产物（持 run.lock）；契约见 _record_unlocked。"""
    rd = Path(run_dir)
    with _run_lock(rd):
        return _record_unlocked(rd, stage, result_payload)


def _record_unlocked(  # noqa: PLR0911 — 每条契约拒绝 + 各发布结论各自早退，语义互斥
    rd: Path, stage: str, result_payload: dict,
) -> RecordOutcome:
    """把 result.json 内容发布为产物，跑校验器，写 receipt。

    五条契约（含 4b：产物非空 / 大纲结构合法）任一失败 → 拒绝、不落盘、不消耗重试预算。
    """
    _require_llm_stage(rd, stage)  # 未知/非 LLM stage → PipelineError

    # ── 契约 1: request 存在且 request_id 一致 ────────────────
    request = read_request(rd, stage)
    if request is None:
        return _contract_rejected(rd, stage, [
            Finding("missing_request", "没有可发布的 request，请先 prepare"),
        ])
    payload_rid = str(result_payload.get("request_id", ""))
    if payload_rid != request.request_id:
        return _contract_rejected(rd, stage, [
            Finding(
                "request_id_mismatch",
                f"result.request_id={payload_rid!r} != request={request.request_id!r}",
            ),
        ])

    # ── 契约 2: stage 与 next 当前一致 ───────────────────────
    if request.stage != stage:
        return _contract_rejected(rd, stage, [
            Finding(
                "stage_mismatch",
                f"request.stage={request.stage!r} != record.stage={stage!r}",
            ),
        ])

    # ── 契约 1b: result.parts 分片 request_id 一致，按文件名序合并
    named_parts, part_findings = _load_result_parts(rd, stage)
    part_artifacts: Dict[str, Any] = {}
    for name, part in named_parts:
        rel_path = f"provenance/{stage}/result.parts/{name}"
        if str(part.get("request_id", "")) != request.request_id:
            part_findings.append(Finding(
                "part_request_id_mismatch",
                f"result.parts 分片 {name} request_id 不一致",
                (rel_path,),
            ))
            continue
        part_arts = part.get("artifacts")
        if not isinstance(part_arts, dict):
            part_findings.append(Finding(
                "part_artifacts_not_dict",
                f"result.parts 分片 {name} artifacts 必须是 dict",
                (rel_path,),
            ))
            continue
        part_artifacts.update(part_arts)
    if part_findings:
        return _contract_rejected(rd, stage, part_findings)

    # ── 契约 3: inputs sha256 未变 ───────────────────────────
    input_findings: List[Finding] = []
    for entry in request.inputs:
        rel = entry["path"]
        expected = entry["sha256"]
        current = sha256_file(rd / rel)
        if current is None:
            input_findings.append(Finding(
                "missing_input", f"输入文件缺失: {rel}", (rel,),
            ))
        elif current != expected:
            input_findings.append(Finding(
                "stale_inputs",
                f"输入已变更: {rel} (期望 {expected[:12]}… 实际 {current[:12]}…)",
                (rel,),
            ))
    if input_findings:
        return _contract_rejected(rd, stage, input_findings)

    # ── 契约 4: artifacts 键 ⊆ expected_outputs，路径合法 ───
    artifacts = result_payload.get("artifacts", {})
    if not isinstance(artifacts, dict):
        return _contract_rejected(rd, stage, [
            Finding("artifacts_not_dict", "result.artifacts 必须是 dict"),
        ])
    merged: Dict[str, Any] = {}
    merged.update(artifacts)
    merged.update(part_artifacts)

    expected_set = set(request.expected_outputs)
    key_findings: List[Finding] = []
    for key in merged:
        if key not in expected_set:
            key_findings.append(Finding(
                "unexpected_artifact",
                f"不在 expected_outputs 中: {key}",
                (key,),
            ))
            continue
        try:
            _normalize_run_relative(key, rd)
        except PipelineError as e:
            key_findings.append(Finding("path_escape", e.message, (key,)))
    if key_findings:
        return _contract_rejected(rd, stage, key_findings)

    # ── 契约 4b: 产物不得为空；outline.json 必须结构合法 ─────
    if not merged:
        return _contract_rejected(rd, stage, [
            Finding(
                "empty_artifacts",
                "result 未提供任何产物（artifacts 与 result.parts 合并后为空）",
            ),
        ])

    if "outline.json" in merged:
        outline_content = merged["outline.json"]
        raw_outline: Any = outline_content
        if isinstance(outline_content, str):
            try:
                raw_outline = json.loads(outline_content)
            except ValueError:
                raw_outline = None
        try:
            if not isinstance(raw_outline, dict):
                raise ValueError("outline 必须是对象")
            outline_from_dict(raw_outline)
        except ValueError as exc:
            return _contract_rejected(rd, stage, [
                Finding("invalid_outline", str(exc), ("outline.json",)),
            ])

    # ── 契约 5: 幂等重放 / 并发覆盖 ─────────────────────────
    prov_dir = rd / "provenance" / stage
    receipt_path = prov_dir / "receipt.json"
    receipt = _existing_receipt(rd, stage)
    pending: List[tuple] = []  # (key, target, text, new_sha)
    for key, content in merged.items():
        target = _normalize_run_relative(key, rd)
        text = _serialize_artifact(key, content)
        pending.append((key, target, text, sha256_text(text)))

    # 5a. 全量幂等重放：receipt 已在、request_id 一致、目标文件全部与本次内容一致，
    #     且上次 receipt 带完整 validators（dict）→ 不重写文件、不重记 receipt，
    #     直接按上次结论返回。validators 为 null 等非 dict，说明这是「写了一半」
    #     的 receipt（例如写完 published[] 后、补 validators 前崩溃），不可信，
    #     落到 5b 重跑校验器、补写完整 receipt（R7-3 两段写）。
    if (pending and receipt is not None
            and isinstance(receipt.get("validators"), dict)
            and str(receipt.get("request_id", "")) == request.request_id
            and all(
                target.is_file() and sha256_file(target) == new_sha
                for _, target, _, new_sha in pending
            )):
        prior_validators = receipt.get("validators")
        prior_findings = tuple(
            Finding.from_dict(f)
            for f in (prior_validators.get("findings") or [])
            if isinstance(f, dict)
        )
        prior_published = tuple(
            str(p.get("path", ""))
            for p in (receipt.get("published") or [])
            if isinstance(p, dict)
        )
        if prior_validators.get("failed"):
            meta = read_json_safe(rd / "meta.json", default={}) or {}
            if not isinstance(meta, dict):
                meta = {}
            code = (
                RecordCode.DEGRADED
                if meta.get("status") == "completed_degraded"
                else RecordCode.PUBLISHED_FAILED
            )
            return RecordOutcome(
                ok=False, code=code, findings=prior_findings,
                published=prior_published, receipt_path=str(receipt_path),
            )
        return RecordOutcome(
            ok=True, code=RecordCode.IDEMPOTENT,
            published=prior_published, receipt_path=str(receipt_path),
        )

    # 5b. 两段式发布：先全量冲突检查（纯读，不落盘），全部通过后才真正写。
    #     目标已存在且内容不同时，仅当上次 receipt 的 published[] 记录了该
    #     路径的现有哈希（同阶段自我修订）才放行；否则整批拒绝，保证「拒绝、
    #     不落盘」——绝不能先写了部分文件再在中途发现冲突。
    prior_sha_by_path = set()
    if receipt is not None:
        for pub in receipt.get("published") or []:
            if isinstance(pub, dict):
                prior_sha_by_path.add((pub.get("path"), pub.get("sha256")))

    # 5b-1. 冲突检查：任一目标被外部修改 → 整体拒绝，不写任何文件。
    conflicts: List[Finding] = []
    for key, target, _text, new_sha in pending:
        if target.is_file():
            existing_sha = sha256_file(target)
            if (existing_sha != new_sha
                    and (key, existing_sha) not in prior_sha_by_path):
                conflicts.append(Finding(
                    "concurrent_overwrite",
                    f"目标文件被外部修改: {key}",
                    (key,),
                ))
    if conflicts:
        return _contract_rejected(rd, stage, conflicts)

    # 5b-2. 全部无冲突后才落盘。
    prov_dir.mkdir(parents=True, exist_ok=True)
    published: List[dict] = []
    for key, target, text, new_sha in pending:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, text)
        published.append({"path": key, "sha256": new_sha})

    # ── 发布后质量校验（先写 receipt 的 published[]，再跑校验器，
    #    最后补写含 validators 的完整 receipt —— 见 R7-3：校验器
    #    依赖 receipt 里已记录的 sha 判定 papers.jsonl 是否被篡改）──
    recorded_at = _now_iso()
    _write_receipt(receipt_path, request.request_id, recorded_at, published)
    validation = run_validators(rd, stage)
    _write_receipt(
        receipt_path, request.request_id, recorded_at, published,
        validation.to_dict(),
    )

    published_paths = tuple(p["path"] for p in published)
    if validation.failed:
        _, exhausted = note_quality_failure(rd, stage)
        # findings.json 写全量（给人看，含 warn 级）。
        write_findings(rd, stage, validation.findings)
        if exhausted:
            # 只把 fail 级 findings 写进 degraded.json —— 下游 Task 8 按
            # findings.code 反推 failed_validators，不得混入 warn 级（R7-8）。
            failed_names = set(validation.failed)
            degraded_findings = tuple(
                f for f in validation.findings if f.code in failed_names
            )
            try:
                mark_degraded(rd, stage, degraded_findings)
            except PipelineError as exc:
                # meta.json 缺失/损坏 → 降级标注写不进去。归入契约拒绝分支：
                # 保留全量发现再追加标记失败，绝不让异常逃出 record()（R7-9）。
                reject_findings = tuple(validation.findings) + (
                    Finding("degrade_marking_failed", exc.message, ("meta.json",)),
                )
                write_findings(rd, stage, reject_findings)
                return RecordOutcome(
                    ok=False,
                    code=RecordCode.CONTRACT_REJECTED,
                    findings=reject_findings,
                    published=published_paths,
                    receipt_path=str(receipt_path),
                )
            return RecordOutcome(
                ok=False,
                code=RecordCode.DEGRADED,
                findings=validation.findings,
                published=published_paths,
                receipt_path=str(receipt_path),
            )
        return RecordOutcome(
            ok=False,
            code=RecordCode.PUBLISHED_FAILED,
            findings=validation.findings,
            published=published_paths,
            receipt_path=str(receipt_path),
        )

    clear_findings(rd, stage)
    return RecordOutcome(
        ok=True,
        code=RecordCode.OK,
        published=published_paths,
        receipt_path=str(receipt_path),
    )
