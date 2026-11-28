# ruff: noqa: UP006, UP007, UP035, UP045
"""校验器注册表 — 发布后质量评判。

8 个校验器：5 fail + 3 warn。

异常语义（Task 5 修复轮 1）：

- 每个 checker 的**整个函数体**都包在 try 里；读取/解析失败落成一条「无法判定」
  finding，**不静默通过**。
- finding 的 ``code`` 必须**等于校验器自身名字**（不能带后缀）——下游 Task 8 用
  ``provenance/degraded.json`` 里 findings 的 code 反推 ``failed_validators``。
- run 目录没有 ``meta.json`` = 尚未初始化 → 无可校验对象，pass。
- ``meta.json`` 存在但内容损坏 → 走「无法判定」异常分支 → 产出 finding。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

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

# 「无法判定」的异常集合：读取/解析失败一律落 finding，不静默通过。
# json.JSONDecodeError 是 ValueError 子类，写上是为了表达意图，两者都保留。
_UNREADABLE = (ValueError, KeyError, TypeError, OSError, json.JSONDecodeError)

# 引用文献中带证据的最低比例（低于则 warn）。
MIN_EVIDENCE_COVERAGE = 0.5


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


def _read_meta(run_dir: Path) -> Optional[Dict[str, Any]]:
    """读取 meta.json，区分「尚未初始化」与「读取失败」。

    - 文件不存在 → 返回 None（run 尚未初始化，无可校验对象 → pass）
    - 内容损坏 → 抛 ValueError / json.JSONDecodeError（由调用方转 finding）
    """
    meta_path = Path(run_dir) / "meta.json"
    if not meta_path.is_file():
        return None
    raw = read_json(meta_path)
    if not isinstance(raw, dict):
        raise ValueError(f"meta.json 格式错误: {meta_path}")
    return raw


def _unreadable(
    name: str, exc: Exception, path: str
) -> Tuple[bool, Tuple[Finding, ...]]:
    """「无法判定」的统一表示。

    ``code`` 必须等于校验器自身名字（下游按 code 反推 failed_validators）。
    返回 ok=False → fail 级落 failed、warn 级落 warned，与该校验器 severity 一致。
    """
    return (
        False,
        (Finding(
            code=name,
            message=f"{name} 无法判定: {exc}",
            paths=(path,),
        ),),
    )


def _check_citation_keys_resolve(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """草稿中每个 [cite:KEY] 都在 papers.jsonl。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
        run = load_run(run_dir)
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
    except _UNREADABLE as exc:
        return _unreadable("citation_keys_resolve", exc, "draft.md")


def _check_claims_verdicts_clean(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """claims.jsonl 无 unsupported / unresolved。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
        claims = read_jsonl(run_dir / "claims.jsonl")
        for row in claims:
            if not isinstance(row, dict):
                raise ValueError("claims.jsonl 含非对象行")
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
    except _UNREADABLE as exc:
        return _unreadable("claims_verdicts_clean", exc, "claims.jsonl")


def _check_evidence_keys_resolve(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """evidence.jsonl 的 paper_key 都在文献池。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
        run = load_run(run_dir)
        paper_keys = {p.paper_key for p in list_papers(run)}
        evidence = list_evidence(run)
        missing = {e.paper_key for e in evidence} - paper_keys
        if not missing:
            return (True, ())
        return (
            False,
            (Finding(
                code="evidence_keys_resolve",
                message=f"证据关联到不存在的文献: {sorted(missing)}",
                paths=("evidence.jsonl",),
            ),),
        )
    except _UNREADABLE as exc:
        return _unreadable("evidence_keys_resolve", exc, "evidence.jsonl")


def _latest_papers_receipt(run_dir: Path) -> Optional[Dict[str, Any]]:
    """找最近一次发布 papers.jsonl 的 receipt；找不到返回 None。

    「最近」的口径：优先取 receipt 里 ``recorded_at`` 字符串最大者（ISO-8601，
    字符串比较等价于时间比较）；若候选都没有 ``recorded_at``，退回按阶段目录名
    字典序最大。
    """
    prov_dir = run_dir / "provenance"
    if not prov_dir.is_dir():
        return None
    candidates: List[Tuple[str, Dict[str, Any]]] = []
    for stage_dir in sorted(prov_dir.iterdir()):
        if not stage_dir.is_dir() or stage_dir.name.startswith("_"):
            continue
        receipt = read_json(stage_dir / "receipt.json")
        if not isinstance(receipt, dict):
            continue
        for pub in receipt.get("published") or []:
            if isinstance(pub, dict) and pub.get("path") == "papers.jsonl":
                candidates.append((stage_dir.name, receipt))
                break
    if not candidates:
        return None
    stamped = [c for c in candidates if c[1].get("recorded_at")]
    if stamped:
        return max(stamped, key=lambda item: str(item[1]["recorded_at"]))[1]
    return max(candidates, key=lambda item: item[0])[1]


def _metadata_integrity_finding(run_dir: Path) -> Optional[Finding]:
    """比对 papers.jsonl 与最近发布记录的 sha256；无法验证时给 finding。

    判定顺序：
    1. papers.jsonl 不存在 → None（尚未发布过，无可比对基准）
    2. 找不到发布记录 → finding（失败闭合）
    3. sha256 一致 → None；不一致 → finding

    ⚠️ 第 2 条依赖 Task 7 的 **receipt-先写顺序**（见 task-7-brief R7-3：
    先写 receipt 的 published[] → 再跑校验器 → 再补写含 validators 的完整 receipt）。
    按该顺序，校验器执行时 receipt 已经存在、且 published[] 里已有
    ``path == "papers.jsonl"`` 的条目，正常流水线路径命中的是第 3 条（比对 sha256），
    不会误触第 2 条。第 2 条是**故意的失败闭合**：papers.jsonl 存在却找不到任何
    发布记录 = 无法证明它没被篡改 → 必须判 fail。
    不要为了「让流水线不炸」放松这一条，也不要随意调换 Task 7 的发布/写 receipt 顺序。
    """
    papers_path = run_dir / "papers.jsonl"
    current_sha = sha256_file(papers_path)
    if current_sha is None:
        return None
    receipt = _latest_papers_receipt(run_dir)
    if receipt is None:
        return Finding(
            code="metadata_not_tampered",
            message="papers.jsonl 已存在但找不到发布记录，无法验证完整性",
            paths=("papers.jsonl",),
        )
    expected_sha = None
    for pub in receipt.get("published") or []:
        if isinstance(pub, dict) and pub.get("path") == "papers.jsonl":
            expected_sha = pub.get("sha256")
            break
    if expected_sha is None:
        return Finding(
            code="metadata_not_tampered",
            message="papers.jsonl 发布记录缺少 sha256，无法验证完整性",
            paths=("papers.jsonl",),
        )
    if expected_sha == current_sha:
        return None
    return Finding(
        code="metadata_not_tampered",
        message="papers.jsonl 被修改过（sha256 不匹配）",
        paths=("papers.jsonl",),
    )


def _check_metadata_not_tampered(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """papers.jsonl sha256 等于最近 receipt 记录的 sha256。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
        finding = _metadata_integrity_finding(run_dir)
        if finding is None:
            return (True, ())
        return (False, (finding,))
    except _UNREADABLE as exc:
        return _unreadable("metadata_not_tampered", exc, "papers.jsonl")


def _check_outline_covers_draft(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """outline 每节都有分节稿，且分节稿都有对应节。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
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
    except _UNREADABLE as exc:
        return _unreadable("outline_covers_draft", exc, "outline.json")


def _check_evidence_coverage(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """引用文献中带证据的比例低于阈值 → warn。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
        run = load_run(run_dir)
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
        if ratio >= MIN_EVIDENCE_COVERAGE:
            return (True, ())
        return (
            False,
            (Finding(
                code="evidence_coverage",
                message=(
                    f"仅 {ratio:.0%} 引用文献带证据"
                    f"（阈值 {MIN_EVIDENCE_COVERAGE:.0%}）"
                ),
                paths=tuple(sorted(uncovered)),
            ),),
        )
    except _UNREADABLE as exc:
        return _unreadable("evidence_coverage", exc, "evidence.jsonl")


def _check_reference_style(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """草稿里的每个引用都能解析为参考文献条目。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
        run = load_run(run_dir)
        draft = read_draft(run)
        if not draft.strip():
            return (True, ())
        papers = list_papers(run)
        citations = extract_citations(draft)
        _md, entries = build_references(draft, papers)
        resolved = {e["key"] for e in entries}
        missing = [k for k in citations if k not in resolved]
        if not missing:
            return (True, ())
        return (
            False,
            (Finding(
                code="reference_style",
                message=f"引用无法解析为参考文献: {', '.join(missing)}",
                paths=tuple(missing),
            ),),
        )
    except _UNREADABLE as exc:
        return _unreadable("reference_style", exc, "export/references.json")


def _check_claim_flagged(
    run_dir: Path,
) -> Tuple[bool, Tuple[Finding, ...]]:
    """存在 flagged 结论的 claim → warn 列出 id。"""
    try:
        if _read_meta(run_dir) is None:
            return (True, ())
        claims = read_jsonl(run_dir / "claims.jsonl")
        for row in claims:
            if not isinstance(row, dict):
                raise ValueError("claims.jsonl 含非对象行")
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
    except _UNREADABLE as exc:
        return _unreadable("claim_flagged", exc, "claims.jsonl")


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
    """跑 stage 对应的校验器集合；永远返回 ValidationReport。"""
    phase = find_phase(run_dir, stage)
    passed: List[str] = []
    warned: List[str] = []
    failed: List[str] = []
    findings: List[Finding] = []
    for name in phase.validators:
        spec = VALIDATORS.get(name)
        if spec is None:
            raise ValueError(f"未知校验器: {name}")
        try:
            ok, fs = spec.check(Path(run_dir))
        except Exception as exc:
            # 有意宽捕获：单个校验器崩溃不得中止整轮校验（契约兜底）。
            # 本仓库 ruff 选集未启用 BLE001，故不加 noqa 以免触发 RUF100。
            ok = False
            fs = (Finding(code=name, message=f"校验器执行异常: {exc}", paths=()),)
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
