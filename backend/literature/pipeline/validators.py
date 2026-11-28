# ruff: noqa: UP006, UP007, UP035, UP045
"""校验器注册表 — 发布后质量评判。

8 个校验器：5 fail + 3 warn。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from backend.literature.gates import build_references, extract_citations
from backend.literature.run_store import (
    list_evidence,
    list_papers,
    load_run,
    read_draft,
    read_json,
    read_jsonl,
)

from .phases import find_phase, outline_sections
from .step_models import Finding, sha256_file


@dataclass(frozen=True)
class ValidationReport:
    passed: Tuple[str, ...]
    warned: Tuple[str, ...]
    failed: Tuple[str, ...]
    findings: Tuple[Finding, ...]

    def to_dict(self) -> Dict[str, object]:
        return {
            "passed": list(self.passed),
            "warned": list(self.warned),
            "failed": list(self.failed),
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True)
class ValidatorSpec:
    name: str
    severity: str  # "fail" | "warn"
    check: Callable[[Path], Tuple[bool, Tuple[Finding, ...]]]


def _check_citation_keys_resolve(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """草稿中每个 [cite:KEY] 都在 papers.jsonl。"""
    try:
        run = load_run(run_dir)
    except Exception:
        return (True, ())
    draft = read_draft(run)
    if not draft.strip():
        return (True, ())
    paper_keys = {p.paper_key for p in list_papers(run)}
    citations = extract_citations(draft)
    missing = [k for k in citations if k not in paper_keys]
    if not missing:
        return (True, ())
    return (
        False,
        (Finding(
            code="citation_keys_resolve",
            message=f"未解析引用: {', '.join(missing)}",
            paths=tuple(missing),
        ),),
    )


def _check_claims_verdicts_clean(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """claims.jsonl 无 unsupported / unresolved。"""
    claims = read_jsonl(run_dir / "claims.jsonl")
    if not claims:
        return (True, ())
    bad = [c for c in claims if c.get("verdict") in ("unsupported", "unresolved")]
    if not bad:
        return (True, ())
    ids = [str(c.get("claim_id", "?")) for c in bad[:5]]
    return (
        False,
        (Finding(
            code="claims_verdicts_clean",
            message=f"存在 unsupported/unresolved claim: {ids}",
            paths=("claims.jsonl",),
        ),),
    )


def _check_evidence_keys_resolve(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """evidence.jsonl 的 paper_key 都在文献池。"""
    try:
        run = load_run(run_dir)
    except Exception:
        return (True, ())
    paper_keys = {p.paper_key for p in list_papers(run)}
    evidence = list_evidence(run)
    missing = {e.paper_key for e in evidence} - paper_keys
    if not missing:
        return (True, ())
    return (
        False,
        (Finding(
            code="evidence_keys_resolve",
            message=f"证据关联到不存在的文献: {missing}",
            paths=("evidence.jsonl",),
        ),),
    )


def _check_metadata_not_tampered(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """papers.jsonl sha256 等于最近 receipt 记录的 sha256。"""
    papers_path = run_dir / "papers.jsonl"
    current_sha = sha256_file(papers_path)
    if current_sha is None:
        return (True, ())
    prov_dir = run_dir / "provenance"
    if not prov_dir.is_dir():
        return (True, ())
    latest_sha = None
    for stage_dir in sorted(prov_dir.iterdir()):
        if not stage_dir.is_dir() or stage_dir.name.startswith("_"):
            continue
        receipt = read_json(stage_dir / "receipt.json")
        if not isinstance(receipt, dict):
            continue
        for pub in receipt.get("published", []):
            if isinstance(pub, dict) and pub.get("path") == "papers.jsonl":
                latest_sha = pub.get("sha256")
    if latest_sha is None:
        return (True, ())
    if latest_sha == current_sha:
        return (True, ())
    return (
        False,
        (Finding(
            code="metadata_not_tampered",
            message="papers.jsonl 被修改过（sha256 不匹配）",
            paths=("papers.jsonl",),
        ),),
    )


def _check_outline_covers_draft(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """outline 每节都有分节稿，且分节稿都有对应节。"""
    sections = outline_sections(run_dir)
    if not sections:
        return (True, ())
    draft_dir = run_dir / "draft_sections"
    missing = []
    for sid in sections:
        if not (draft_dir / f"{sid}.md").is_file():
            missing.append(f"draft_sections/{sid}.md")
    extra = []
    if draft_dir.is_dir():
        for f in draft_dir.iterdir():
            if f.is_file() and f.suffix == ".md" and f.stem not in sections:
                extra.append(str(f.relative_to(run_dir)))
    findings = []
    if missing:
        findings.append(Finding(
            code="outline_covers_draft",
            message=f"大纲节缺失分节稿: {missing}",
            paths=tuple(missing),
        ))
    if extra:
        findings.append(Finding(
            code="outline_covers_draft",
            message=f"存在未声明的分节稿: {extra}",
            paths=tuple(extra),
        ))
    return (not findings, tuple(findings))


def _check_evidence_coverage(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """引用文献中带证据的比例低于阈值 → warn。"""
    try:
        run = load_run(run_dir)
    except Exception:
        return (True, ())
    draft = read_draft(run)
    if not draft.strip():
        return (True, ())
    citations = extract_citations(draft)
    if not citations:
        return (True, ())
    cited_keys = set(citations)
    evidence = list_evidence(run)
    evidence_keys = {e.paper_key for e in evidence}
    covered = cited_keys & evidence_keys
    uncovered = cited_keys - evidence_keys
    ratio = len(covered) / len(cited_keys) if cited_keys else 1.0
    if ratio >= 0.5:
        return (True, ())
    return (
        False,
        (Finding(
            code="evidence_coverage",
            message=f"仅 {ratio:.0%} 引用文献带证据（阈值 50%）",
            paths=tuple(sorted(uncovered)),
        ),),
    )


def _check_reference_style(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """build_references 能成功生成引用列表。"""
    try:
        run = load_run(run_dir)
    except Exception:
        return (True, ())
    draft = read_draft(run)
    if not draft.strip():
        return (True, ())
    papers = list_papers(run)
    try:
        md, entries = build_references(draft, papers)
        if not md.strip() and extract_citations(draft):
            return (
                False,
                (Finding(
                    code="reference_style",
                    message="草稿有引用但参考文献为空",
                    paths=("export/references.json",),
                ),),
            )
        return (True, ())
    except (ValueError, KeyError):
        return (
            False,
            (Finding(
                code="reference_style",
                message="引用样式生成失败",
                paths=("export/references.json",),
            ),),
        )


def _check_claim_flagged(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """存在 flagged 结论的 claim → warn 列出 id。"""
    claims = read_jsonl(run_dir / "claims.jsonl")
    if not claims:
        return (True, ())
    flagged = [
        str(c.get("claim_id", "?"))
        for c in claims if c.get("verdict") == "flagged"
    ]
    if not flagged:
        return (True, ())
    return (
        False,
        (Finding(
            code="claim_flagged",
            message=f"存在 flagged claim: {flagged[:5]}",
            paths=("claims.jsonl",),
        ),),
    )


VALIDATORS: Dict[str, ValidatorSpec] = {
    "citation_keys_resolve": ValidatorSpec(
        "citation_keys_resolve", "fail", _check_citation_keys_resolve,
    ),
    "claims_verdicts_clean": ValidatorSpec(
        "claims_verdicts_clean", "fail", _check_claims_verdicts_clean,
    ),
    "evidence_keys_resolve": ValidatorSpec(
        "evidence_keys_resolve", "fail", _check_evidence_keys_resolve,
    ),
    "metadata_not_tampered": ValidatorSpec(
        "metadata_not_tampered", "fail", _check_metadata_not_tampered,
    ),
    "outline_covers_draft": ValidatorSpec(
        "outline_covers_draft", "fail", _check_outline_covers_draft,
    ),
    "evidence_coverage": ValidatorSpec(
        "evidence_coverage", "warn", _check_evidence_coverage,
    ),
    "reference_style": ValidatorSpec(
        "reference_style", "warn", _check_reference_style,
    ),
    "claim_flagged": ValidatorSpec(
        "claim_flagged", "warn", _check_claim_flagged,
    ),
}


def run_validators(run_dir: Path, stage: str) -> ValidationReport:
    """跑 stage 对应的校验器集合。"""
    phase = find_phase(run_dir, stage)
    passed: List[str] = []
    warned: List[str] = []
    failed: List[str] = []
    findings: List[Finding] = []
    for name in phase.validators:
        spec = VALIDATORS.get(name)
        if spec is None:
            raise ValueError(f"未知校验器: {name}")
        ok, fs = spec.check(Path(run_dir))
        if ok:
            passed.append(name)
        elif spec.severity == "fail":
            failed.append(name)
            findings.extend(fs)
        else:
            warned.append(name)
            findings.extend(fs)
    return ValidationReport(
        passed=tuple(passed),
        warned=tuple(warned),
        failed=tuple(failed),
        findings=tuple(findings),
    )
