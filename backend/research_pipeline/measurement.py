# ruff: noqa: UP006, UP007, UP035, UP045
"""held-out 测量契约（P2-2 ①，对标 ARS held-out 测量契约 1.1）。

确定性 benchmark（``benchmark.py`` 18 类）只回答「门禁逻辑对不对」；真实
质量必须走 live-LLM 测量，并带**测量信封**声明这次测量有多可信：

- rubric 预注册：``rubric_sha256``（64 位 hex，来自 rubric 原文）；
- ≥2 个 judge 家族（不同 ``judge_family`` 去重后计数）；
- ≥2 replicate（每个 judge 至少复跑 2 次，压噪声）；
- raw 与裁定并列（``raw`` 全量保留、``adjudicated`` 单独字段，允许 null）；
- agreement 从 ``raw`` 重算（不信任调用方声明的值；不一致 → 校验失败）；
- NOT_RUN 一等公民：没配置 LLM / 没跑 → ``not_run_envelope``（带 reason，
  绝不用静默默认值顶替测量结果）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional``）。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Sequence

SCHEMA_VERSION = 1
MIN_JUDGE_FAMILIES = 2
MIN_REPLICATES = 2
STATUS_MEASURED = "measured"
STATUS_NOT_RUN = "not_run"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def rubric_sha256(rubric_text: Any) -> str:
    """rubric 原文的 sha256 hex（预注册指纹）。"""
    return hashlib.sha256(str(rubric_text or "").encode("utf-8")).hexdigest()


def not_run_envelope(
    experiment_id: str,
    reason: str,
    *,
    rubric_text: str = "",
) -> Dict[str, Any]:
    """NOT_RUN 信封：显式声明未测量（一等公民，不是失败后的兜底）。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": experiment_id,
        "status": STATUS_NOT_RUN,
        "reason": str(reason or "not_run"),
        "rubric_sha256": rubric_sha256(rubric_text) if rubric_text else "",
        "judge_families": [],
        "replicates": 0,
        "raw": [],
        "adjudicated": None,
        "agreement": None,
    }


def _normalize_raw(judge_results: Sequence[Any]) -> List[Dict[str, Any]]:
    raw: List[Dict[str, Any]] = []
    for item in judge_results or ():
        if not isinstance(item, dict):
            continue
        case_id = str(item.get("case_id") or "").strip()
        family = str(item.get("judge_family") or "").strip()
        verdict = str(item.get("verdict") or "").strip().lower()
        replicate = item.get("replicate")
        if not case_id or not family or not verdict:
            continue
        if isinstance(replicate, bool) or not isinstance(replicate, int):
            continue
        raw.append(
            {
                "case_id": case_id,
                "judge_family": family,
                "replicate": replicate,
                "verdict": verdict,
            }
        )
    return raw


def recompute_agreement(raw: Sequence[Dict[str, Any]]) -> Optional[float]:
    """按 (case_id, judge_family) 分组重算完全一致率（0..1，4 位小数）。

    一组内所有 replicate 的 verdict 完全相同才算该组一致；无任何组 → None。
    """
    groups: Dict[tuple, List[str]] = {}
    for row in raw or ():
        if not isinstance(row, dict):
            continue
        key = (str(row.get("case_id") or ""), str(row.get("judge_family") or ""))
        verdict = str(row.get("verdict") or "").strip().lower()
        if not key[0] or not key[1] or not verdict:
            continue
        groups.setdefault(key, []).append(verdict)
    if not groups:
        return None
    exact = sum(1 for verdicts in groups.values() if len(set(verdicts)) == 1)
    return round(exact / len(groups), 4)


def build_envelope(
    experiment_id: str,
    rubric_text: str,
    judge_results: Sequence[Any],
    *,
    adjudicated: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """从原始 judge 结果构建测量信封；无有效结果 → NOT_RUN 信封。"""
    raw = _normalize_raw(judge_results)
    if not raw:
        return not_run_envelope(
            experiment_id, "no_judge_results", rubric_text=rubric_text
        )
    families = sorted({row["judge_family"] for row in raw})
    replicates_by_family: Dict[str, set] = {}
    for row in raw:
        replicates_by_family.setdefault(row["judge_family"], set()).add(
            row["replicate"]
        )
    replicates = max(len(ids) for ids in replicates_by_family.values())
    return {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": experiment_id,
        "status": STATUS_MEASURED,
        "reason": "",
        "rubric_sha256": rubric_sha256(rubric_text),
        "judge_families": families,
        "replicates": replicates,
        "raw": raw,
        "adjudicated": adjudicated,
        "agreement": recompute_agreement(raw),
    }


def validate_envelope(envelope: Any) -> Dict[str, Any]:
    """校验测量信封；返回 ``{"valid": bool, "errors": [...]}``。"""
    errors: List[str] = []
    if not isinstance(envelope, dict):
        return {"valid": False, "errors": ["envelope_not_dict"]}
    status = envelope.get("status")
    if status == STATUS_NOT_RUN:
        if not str(envelope.get("reason") or "").strip():
            errors.append("not_run_missing_reason")
        return {"valid": not errors, "errors": errors}
    if status != STATUS_MEASURED:
        return {"valid": False, "errors": ["unknown_status"]}

    digest = str(envelope.get("rubric_sha256") or "")
    if not _SHA256_RE.match(digest):
        errors.append("bad_rubric_sha256")

    raw = envelope.get("raw")
    if not isinstance(raw, list) or not raw:
        errors.append("missing_raw")
        raw = []
    malformed = [
        row
        for row in raw
        if not isinstance(row, dict)
        or not row.get("case_id")
        or not row.get("judge_family")
        or not row.get("verdict")
        or isinstance(row.get("replicate"), bool)
        or not isinstance(row.get("replicate"), int)
    ]
    if malformed:
        errors.append("malformed_raw")

    families = envelope.get("judge_families")
    if not isinstance(families, list) or len(set(families)) < MIN_JUDGE_FAMILIES:
        errors.append("too_few_judge_families")
    else:
        raw_families = {
            str(row.get("judge_family"))
            for row in raw
            if isinstance(row, dict) and row.get("judge_family")
        }
        if set(families) != raw_families:
            errors.append("family_mismatch")

    replicates = envelope.get("replicates")
    if (
        isinstance(replicates, bool)
        or not isinstance(replicates, int)
        or replicates < MIN_REPLICATES
    ):
        errors.append("too_few_replicates")

    if not raw or malformed:
        pass
    else:
        recomputed = recompute_agreement(raw)
        declared = envelope.get("agreement")
        if not isinstance(declared, (int, float)) or isinstance(declared, bool):  # noqa: UP038
            errors.append("missing_agreement")
        elif round(float(declared), 4) != recomputed:
            errors.append("agreement_mismatch")

    if "adjudicated" not in envelope:
        errors.append("missing_adjudicated_key")
    elif envelope.get("adjudicated") is not None and not isinstance(
        envelope.get("adjudicated"), dict
    ):
        errors.append("malformed_adjudicated")

    return {"valid": not errors, "errors": errors}


__all__ = [
    "MIN_JUDGE_FAMILIES",
    "MIN_REPLICATES",
    "SCHEMA_VERSION",
    "STATUS_MEASURED",
    "STATUS_NOT_RUN",
    "build_envelope",
    "not_run_envelope",
    "recompute_agreement",
    "rubric_sha256",
    "validate_envelope",
]
