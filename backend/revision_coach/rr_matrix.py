"""R&R 追溯矩阵：审稿改进项（路线图）→ 修订补丁 → 复验状态（确定性，无 LLM）。

行 = 修订会话的 ``roadmap``（来自审稿报告的改进路线图，按优先级排列）；
列 = 关联补丁数（已应用/总数）、涉及轮次、状态与复验结论。

状态判定（确定性）：
- ``applied``：该路线图项关联补丁中存在已应用补丁；``verified`` 为全部已应用
  补丁的 ``new_text``（空白归一后）是否仍存在于当前稿件（无 draft 时 None）；
- ``patch_pending``：有关联补丁但均未应用；
- ``addressed``：无补丁，但该项出现在某个轮次的 ``addressed_titles`` 中；
- ``open``：其余（未处理）。

``findings_check``（可选）：对审稿意见（findings）的逐字证据做原文复验——
证据片段（空白归一后）仍在当前稿件 → ``still_present``；已不在 → ``resolved``；
空证据或 ``evidence_ok=False`` → ``unverifiable``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .drift import DriftDisposition, assess_revision_drift
from .models import RevisionSession

#: 行状态（应用 / 待应用补丁 / 已对话回应 / 未处理）。
RR_STATUSES: Tuple[str, ...] = ("applied", "patch_pending", "addressed", "open")


def _normalize(text: str) -> str:
    return " ".join((text or "").split())


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass(frozen=True)
class RrMatrixItem:
    """矩阵单行：一个审稿改进路线图项的处理与复验状态。"""

    item: str
    priority: int
    patches_total: int
    patches_applied: int
    rounds: Tuple[int, ...]
    status: str
    verified: Optional[bool]
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "item": self.item,
            "priority": self.priority,
            "patches_total": self.patches_total,
            "patches_applied": self.patches_applied,
            "rounds": list(self.rounds),
            "status": self.status,
            "verified": self.verified,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class RrMatrix:
    items: Tuple[RrMatrixItem, ...]
    summary: Dict[str, int]
    findings_check: Optional[Dict[str, int]] = None
    #: 修订防漂移评估（提供 previous_draft 时才有）：见 drift.assess_revision_drift。
    drift: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "summary": dict(self.summary),
            "findings_check": (
                dict(self.findings_check) if self.findings_check else None
            ),
            "drift": self.drift,
        }


def _patch_verified(patch: Any, normalized_draft: str) -> bool:
    """单个已应用补丁的复验：新文仍在稿件；删除型补丁（new_text 为空）
    改为验证 old_text 已不在稿件中（否则空串子串恒真）。"""
    new_text = _normalize(patch.new_text)
    if new_text:
        return new_text in normalized_draft
    old_text = _normalize(patch.old_text)
    return bool(old_text) and old_text not in normalized_draft


def _check_findings(findings: Sequence[Any], draft: str) -> Dict[str, int]:
    normalized_draft = _normalize(draft)
    checked = resolved = still_present = unverifiable = 0
    for finding in findings or ():
        evidence = str(_field(finding, "evidence") or "")
        evidence_ok = _field(finding, "evidence_ok", True)
        if not evidence.strip() or evidence_ok is False or not normalized_draft:
            unverifiable += 1
            continue
        checked += 1
        if _normalize(evidence) in normalized_draft:
            still_present += 1
        else:
            resolved += 1
    return {
        "checked": checked,
        "resolved": resolved,
        "still_present": still_present,
        "unverifiable": unverifiable,
    }


def build_rr_matrix(
    session: RevisionSession,
    draft: str = "",
    findings: Sequence[Any] = (),
    previous_draft: str = "",
    drift_dispositions: Sequence[DriftDisposition] = (),
) -> RrMatrix:
    """构建 R&R 追溯矩阵（纯函数，不调 LLM，不修改会话）。

    提供 ``previous_draft`` 与 ``draft`` 时附带修订防漂移评估（断言强度 /
    数字 / 引用 token 的静默变化 + 处置状态）。
    """
    normalized_draft = _normalize(draft)
    items: List[RrMatrixItem] = []
    for index, roadmap_item in enumerate(session.roadmap, start=1):
        linked = [p for p in session.patches if p.roadmap_item == roadmap_item]
        applied = [p for p in linked if p.is_applied]
        rounds = sorted(
            {p.round_number for p in linked}
            | {
                r.round_number
                for r in session.rounds
                if roadmap_item in r.addressed_titles
            }
        )
        if applied:
            status = "applied"
            if normalized_draft:
                verified = all(
                    _patch_verified(p, normalized_draft) for p in applied
                )
                detail = (
                    "已修订并复验通过：补丁新文仍在当前稿件中"
                    if verified
                    else "已修订但复验未过：部分补丁新文已不在当前稿件中"
                )
            else:
                verified = None
                detail = "已修订；未提供当前稿件，无法复验"
        elif linked:
            status = "patch_pending"
            verified = None
            detail = "补丁待应用"
        elif any(roadmap_item in r.addressed_titles for r in session.rounds):
            status = "addressed"
            verified = None
            detail = "已在修订轮次中回应（无补丁）"
        else:
            status = "open"
            verified = None
            detail = "未处理"
        items.append(
            RrMatrixItem(
                item=roadmap_item,
                priority=index,
                patches_total=len(linked),
                patches_applied=len(applied),
                rounds=tuple(rounds),
                status=status,
                verified=verified,
                detail=detail,
            )
        )

    summary: Dict[str, int] = {"total": len(items)}
    for status in RR_STATUSES:
        summary[status] = sum(1 for item in items if item.status == status)
    summary["verified"] = sum(1 for item in items if item.verified is True)
    summary["verification_failed"] = sum(
        1 for item in items if item.verified is False
    )

    findings_check = _check_findings(findings, draft) if findings else None
    drift = (
        assess_revision_drift(previous_draft, draft, drift_dispositions)
        if previous_draft.strip() and draft.strip()
        else None
    )
    return RrMatrix(
        items=tuple(items),
        summary=summary,
        findings_check=findings_check,
        drift=drift,
    )


__all__ = ["RR_STATUSES", "RrMatrix", "RrMatrixItem", "build_rr_matrix"]
