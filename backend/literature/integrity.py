"""M3 完整性门禁：跨产物一致性审计（只读，不重跑流水线）。

``run_gates``（``gates.py``）在草稿阶段判定能否导出；本模块在门禁之后
把已经落盘的五份 GATE_ARTIFACTS 汇成一份结构化审计报告：

- 门禁报告 ``verification.json`` 是否通过
- 每条 claim 的核验结论（unresolved / unsupported / flagged）
- 每篇文献的元数据核验结论（unverified / partial / skipped）
- 账本 ``ledger.json`` 是否与 claims 同步（陈旧账本）
- evidence / metadata / ledger 是否引用了文献池之外的 key

输出 ``integrity_gate.json``，``ok`` 仅取决于是否存在 error 级问题。

与 ``research_pipeline/integrity_modes.py`` 的关系：
- **本模块**：做**跨产物一致性审计**（引用键解析、claim 核验、元数据一致性）
- **``integrity_modes.py``**：做**内容质量检查**（基于 Lu et al. 2026 的 7 模式
  AI 失败清单，由 LLM 判定 PASS/FAIL/SUSPECTED）

两者互补，共同构成完整的完整性门禁。``integrity_modes`` 在 PRE_INTEGRITY
（Stage 2.5）与 POST_INTEGRITY（Stage 4.5）被调用；本模块在文献导出阶段
被调用。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .pipeline_models import ClaimVerdict
from .run_store import LiteratureRun, list_claims, list_evidence, list_papers, write_json

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

INTEGRITY_REPORT_FILE = "integrity_gate.json"


@dataclass(frozen=True)
class IntegrityIssue:
    """一条审计发现。``code`` 稳定可机读，``message`` 给人看。"""

    code: str
    severity: str
    message: str
    paper_key: Optional[str] = None
    claim_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }
        if self.paper_key:
            payload["paper_key"] = self.paper_key
        if self.claim_id:
            payload["claim_id"] = self.claim_id
        return payload


@dataclass
class IntegrityReport:
    ok: bool
    issues: List[IntegrityIssue] = field(default_factory=list)
    checked_artifacts: List[str] = field(default_factory=list)

    @property
    def errors(self) -> List[str]:
        return [i.message for i in self.issues if i.severity == SEVERITY_ERROR]

    @property
    def warnings(self) -> List[str]:
        return [i.message for i in self.issues if i.severity == SEVERITY_WARNING]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "checked_artifacts": list(self.checked_artifacts),
            "issues": [issue.to_dict() for issue in self.issues],
        }


def _read_json_artifact(path: Any, collector: List[IntegrityIssue], name: str) -> Any:
    """读 JSON；缺失返回 None，损坏记 error（不抛异常击穿审计）。"""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        collector.append(
            IntegrityIssue(
                code="artifact_corrupted",
                severity=SEVERITY_ERROR,
                message=f"{name} 无法解析: {exc}",
            )
        )
        return None


def _audit_gate(gate: Any, checked: List[str], issues: List[IntegrityIssue]) -> None:
    if gate is None:
        issues.append(
            IntegrityIssue(
                code="gate_report_missing",
                severity=SEVERITY_WARNING,
                message="缺少 verification.json：门禁阶段尚未运行",
            )
        )
        return
    checked.append("verification.json")
    if not isinstance(gate, dict):
        issues.append(
            IntegrityIssue(
                code="gate_report_invalid",
                severity=SEVERITY_ERROR,
                message="verification.json 结构异常（不是对象）",
            )
        )
        return
    if gate.get("ok"):
        return
    for message in gate.get("errors") or ["门禁未通过（未记录具体错误）"]:
        issues.append(
            IntegrityIssue(
                code="gate_not_passed",
                severity=SEVERITY_ERROR,
                message=f"门禁未通过: {message}",
            )
        )


def _audit_claims(
    claims: List[Any],
    paper_keys: set,
    claims_file_exists: bool,
    checked: List[str],
    issues: List[IntegrityIssue],
) -> None:
    if not claims_file_exists:
        issues.append(
            IntegrityIssue(
                code="claims_missing",
                severity=SEVERITY_WARNING,
                message="缺少 claims.jsonl：claim 核验阶段尚未运行",
            )
        )
        return
    checked.append("claims.jsonl")
    error_verdicts = {
        ClaimVerdict.UNRESOLVED: "claim_unresolved",
        ClaimVerdict.UNSUPPORTED: "claim_unsupported",
    }
    warning_verdicts = {
        ClaimVerdict.FLAGGED: "claim_flagged",
        ClaimVerdict.UNVERIFIED: "claim_unverified",
        ClaimVerdict.UNCLEAR: "claim_unclear",
    }
    for claim in claims:
        if claim.verdict in error_verdicts:
            issues.append(
                IntegrityIssue(
                    code=error_verdicts[claim.verdict],
                    severity=SEVERITY_ERROR,
                    message=f"claim {claim.claim_id} 核验结论为 {claim.verdict}: {claim.notes}",
                    claim_id=claim.claim_id,
                )
            )
        elif claim.verdict in warning_verdicts:
            issues.append(
                IntegrityIssue(
                    code=warning_verdicts[claim.verdict],
                    severity=SEVERITY_WARNING,
                    message=f"claim {claim.claim_id} 结论为 {claim.verdict}",
                    claim_id=claim.claim_id,
                )
            )
        for key in claim.citation_keys:
            if key not in paper_keys:
                issues.append(
                    IntegrityIssue(
                        code="claim_unknown_paper",
                        severity=SEVERITY_ERROR,
                        message=f"claim {claim.claim_id} 引用文献池之外的 key: {key}",
                        claim_id=claim.claim_id,
                        paper_key=key,
                    )
                )


def _audit_metadata(
    metadata: Any,
    papers: List[Any],
    checked: List[str],
    issues: List[IntegrityIssue],
) -> None:
    if metadata is None:
        if papers:
            issues.append(
                IntegrityIssue(
                    code="metadata_report_missing",
                    severity=SEVERITY_WARNING,
                    message="缺少 metadata_verification.json：元数据核验尚未运行",
                )
            )
        return
    checked.append("metadata_verification.json")
    if not isinstance(metadata, dict):
        issues.append(
            IntegrityIssue(
                code="metadata_report_invalid",
                severity=SEVERITY_ERROR,
                message="metadata_verification.json 结构异常（不是对象）",
            )
        )
        return
    verdict_codes = {
        "unverified": (SEVERITY_ERROR, "metadata_unverified"),
        "partial": (SEVERITY_WARNING, "metadata_partial"),
        "skipped": (SEVERITY_WARNING, "metadata_skipped"),
    }
    seen_keys = set()
    paper_keys = {paper.paper_key for paper in papers}
    for item in metadata.get("items") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("paper_key") or "")
        status = str(item.get("status") or "")
        seen_keys.add(key)
        if key not in paper_keys:
            issues.append(
                IntegrityIssue(
                    code="metadata_unknown_paper",
                    severity=SEVERITY_ERROR,
                    message=f"元数据核验条目指向文献池之外的 key: {key}",
                    paper_key=key,
                )
            )
            continue
        if status in verdict_codes:
            severity, code = verdict_codes[status]
            issues.append(
                IntegrityIssue(
                    code=code,
                    severity=severity,
                    message=f"文献 {key} 元数据核验结论为 {status}",
                    paper_key=key,
                )
            )
    for key in sorted(paper_keys - seen_keys):
        issues.append(
            IntegrityIssue(
                code="metadata_verdict_missing",
                severity=SEVERITY_WARNING,
                message=f"文献 {key} 缺少元数据核验条目",
                paper_key=key,
            )
        )


def _audit_evidence(
    evidence: List[Any],
    paper_keys: set,
    checked: List[str],
    issues: List[IntegrityIssue],
) -> None:
    checked.append("evidence.jsonl")
    for record in evidence:
        if record.paper_key not in paper_keys:
            issues.append(
                IntegrityIssue(
                    code="evidence_unknown_paper",
                    severity=SEVERITY_ERROR,
                    message=f"证据 {record.evidence_id} 指向未知文献 {record.paper_key}",
                    paper_key=record.paper_key,
                )
            )


def _audit_ledger(
    ledger: Any,
    claims: List[Any],
    paper_keys: set,
    checked: List[str],
    issues: List[IntegrityIssue],
) -> None:
    if ledger is None:
        issues.append(
            IntegrityIssue(
                code="ledger_missing",
                severity=SEVERITY_WARNING,
                message="缺少 ledger.json：证据账本尚未构建",
            )
        )
        return
    checked.append("ledger.json")
    if not isinstance(ledger, dict):
        issues.append(
            IntegrityIssue(
                code="ledger_invalid",
                severity=SEVERITY_ERROR,
                message="ledger.json 结构异常（不是对象）",
            )
        )
        return
    linked_claim_ids = set()
    for entry in ledger.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("paper_key") or "")
        if key not in paper_keys:
            issues.append(
                IntegrityIssue(
                    code="ledger_unknown_paper",
                    severity=SEVERITY_ERROR,
                    message=f"账本条目 {entry.get('entry_id')} 指向未知文献 {key}",
                    paper_key=key,
                )
            )
        if entry.get("source_type") == "claim" and entry.get("claim_id"):
            linked_claim_ids.add(str(entry.get("claim_id")))
    supported = [c for c in claims if c.verdict == ClaimVerdict.SUPPORTED]
    stale = [c.claim_id for c in supported if c.claim_id not in linked_claim_ids]
    if stale:
        issues.append(
            IntegrityIssue(
                code="ledger_stale",
                severity=SEVERITY_WARNING,
                message=(
                    f"{len(stale)} 条已核验 claim 未进入账本（账本可能早于 claims 更新）: "
                    + ", ".join(stale[:5])
                    + (" ..." if len(stale) > 5 else "")
                ),
            )
        )


def audit_run(run: LiteratureRun) -> IntegrityReport:
    """对运行目录做跨产物一致性审计（不写盘）。"""
    issues: List[IntegrityIssue] = []
    checked: List[str] = []

    papers = list_papers(run)
    paper_keys = {paper.paper_key for paper in papers}
    if not papers:
        issues.append(
            IntegrityIssue(
                code="papers_empty",
                severity=SEVERITY_ERROR,
                message="文献池为空：审计缺少对象",
            )
        )

    run_dir = run.run_dir
    gate = _read_json_artifact(run_dir / "verification.json", issues, "verification.json")
    metadata = _read_json_artifact(
        run_dir / "metadata_verification.json", issues, "metadata_verification.json"
    )
    ledger = _read_json_artifact(run_dir / "ledger.json", issues, "ledger.json")

    _audit_gate(gate, checked, issues)

    claims_file = run_dir / "claims.jsonl"
    claims = list_claims(run)
    _audit_claims(claims, paper_keys, claims_file.is_file(), checked, issues)
    _audit_metadata(metadata, papers, checked, issues)
    _audit_evidence(list_evidence(run), paper_keys, checked, issues)
    _audit_ledger(ledger, claims, paper_keys, checked, issues)

    return IntegrityReport(
        ok=not any(issue.severity == SEVERITY_ERROR for issue in issues),
        issues=issues,
        checked_artifacts=checked,
    )


def run_integrity_gate(run: LiteratureRun) -> IntegrityReport:
    """审计并写入 ``integrity_gate.json``。"""
    report = audit_run(run)
    payload = report.to_dict()
    payload["generated_at"] = datetime.now(timezone.utc).isoformat()  # noqa: UP017 — py38 兼容
    write_json(run.run_dir / INTEGRITY_REPORT_FILE, payload)
    return report


__all__ = [
    "INTEGRITY_REPORT_FILE",
    "IntegrityIssue",
    "IntegrityReport",
    "audit_run",
    "run_integrity_gate",
]
