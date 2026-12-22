# ruff: noqa: UP006, UP007, UP035, UP045
"""图表登记账本（figure_table_trace）+ 确定性正反核对（P2-4 ①）。

对标 ARS Figure/Table Fidelity Gate（简化版）：每张图 / 表一行 trace 条目，
六个必填 key：

    artifact_id, source_data, transformation, caption_claim,
    supported_manuscript_claims, limitations

- ``transformation``：``{"script": "...", "hash": "..."}`` 或精确手工推导指针
  （字符串）；含糊值（"手工计算"/"computed manually"/"肉眼" 等）判不可追溯；
- ``validate_trace_entries``：缺 key 即 block（short-circuit）；limitations 必须
  是列表（即便为空，空表出 advisory 而非静默通过）；
- ``cross_check_manuscript``：双向核对——
  (a) 每条 listed claim 必须在稿件中出现（block 缺失）；
  (b) 稿件里出现了 artifact_id 但没有任何 listed claim 落稿 → 使用未登记（block）；
  (c) 每条 non-empty limitation 必须可见（出现在稿件/限制段）否则 block。

纯函数，不读写文件。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Sequence, Tuple

REQUIRED_KEYS: Tuple[str, ...] = (
    "artifact_id",
    "source_data",
    "transformation",
    "caption_claim",
    "supported_manuscript_claims",
    "limitations",
)

#: 含糊 transformation 措辞（出现即判不可追溯）
VAGUE_TRANSFORMATION_MARKERS: Tuple[str, ...] = (
    "computed manually",
    "manually computed",
    "by eye",
    "eyeball",
    "手工计算",
    "手工生成",
    "手工绘制",
    "肉眼",
    "目测",
    "大概",
)

SEVERITY_BLOCK = "block"
SEVERITY_ADVISORY = "advisory"

_FENCE_PREFIX_RE = re.compile(r"^```\s*(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```\s*$")
_SPACE_RE = re.compile(r"\s+")


def _strip_json_fence(text: str) -> str:
    stripped = (text or "").strip()
    stripped = _FENCE_PREFIX_RE.sub("", stripped)
    stripped = _FENCE_SUFFIX_RE.sub("", stripped)
    return stripped.strip()


def _normalize(text: Any) -> str:
    return _SPACE_RE.sub(" ", str(text or "").strip().lower())


def parse_figure_table_trace(raw: Any) -> List[Dict[str, Any]]:
    """解析 trace 条目：接受 JSON 字符串（列表 / ``{"figure_table_trace": [...]}``）
    或已是列表的输入；解析失败/形状不符 → 空列表。"""
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if not isinstance(raw, str):
        return []
    text = _strip_json_fence(raw)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(data, dict):
        data = data.get("figure_table_trace") or data.get("entries") or []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _finding(
    code: str, severity: str, artifact_id: str, detail: str
) -> Dict[str, str]:
    return {
        "code": code,
        "severity": severity,
        "artifact_id": artifact_id,
        "detail": detail,
    }


def _transformation_findings(  # noqa: PLR0911 — 各非法形态各自早退，语义互斥
    artifact_id: str, transformation: Any
) -> List[Dict[str, str]]:
    """transformation 校验：{script, hash} 或精确指针；含糊 → untraceable。"""
    if isinstance(transformation, dict):
        script = str(transformation.get("script") or "").strip()
        digest = str(transformation.get("hash") or "").strip()
        if not script or not digest:
            return [
                _finding(
                    "transformation_incomplete",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "transformation 需同时提供 script 与 hash",
                )
            ]
        return []
    if isinstance(transformation, str):
        text = _normalize(transformation)
        if not text:
            return [
                _finding(
                    "untraceable_transformation",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "transformation 为空",
                )
            ]
        for marker in VAGUE_TRANSFORMATION_MARKERS:
            if marker in text:
                return [
                    _finding(
                        "untraceable_transformation",
                        SEVERITY_BLOCK,
                        artifact_id,
                        f"含糊 transformation 措辞: {marker}",
                    )
                ]
        if len(text) < 8:
            return [
                _finding(
                    "untraceable_transformation",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "transformation 指针过短，不可追溯",
                )
            ]
        return []
    return [
        _finding(
            "transformation_incomplete",
            SEVERITY_BLOCK,
            artifact_id,
            "transformation 必须是 {script, hash} 对象或指针字符串",
        )
    ]


def validate_trace_entries(entries: Sequence[Any]) -> List[Dict[str, str]]:
    """逐条校验 trace 条目；返回 findings（block 与 advisory 混合）。"""
    findings: List[Dict[str, str]] = []
    for index, entry in enumerate(entries or ()):
        if not isinstance(entry, dict):
            findings.append(
                _finding(
                    "malformed_entry",
                    SEVERITY_BLOCK,
                    f"#{index}",
                    "条目必须是对象",
                )
            )
            continue
        artifact_id = str(entry.get("artifact_id") or "").strip() or f"#{index}"
        missing = [key for key in REQUIRED_KEYS if key not in entry]
        if missing:
            findings.append(
                _finding(
                    "missing_key",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "缺少必填 key: " + ", ".join(missing),
                )
            )
            continue  # short-circuit：缺 key 不再继续该条
        if not str(entry.get("artifact_id") or "").strip():
            findings.append(
                _finding(
                    "empty_artifact_id",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "artifact_id 为空",
                )
            )
        if not str(entry.get("source_data") or "").strip():
            findings.append(
                _finding(
                    "missing_source_data",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "source_data 为空",
                )
            )
        if not str(entry.get("caption_claim") or "").strip():
            findings.append(
                _finding(
                    "missing_caption_claim",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "caption_claim 为空",
                )
            )
        findings.extend(
            _transformation_findings(artifact_id, entry.get("transformation"))
        )
        claims = entry.get("supported_manuscript_claims")
        if not isinstance(claims, list):
            findings.append(
                _finding(
                    "malformed_claims",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "supported_manuscript_claims 必须是列表",
                )
            )
        elif not claims:
            findings.append(
                _finding(
                    "claims_empty",
                    SEVERITY_ADVISORY,
                    artifact_id,
                    "supported_manuscript_claims 为空（图未被任何稿件 claim 引用）",
                )
            )
        limitations = entry.get("limitations")
        if not isinstance(limitations, list):
            findings.append(
                _finding(
                    "malformed_limitations",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "limitations 必须是列表（无限制写 []）",
                )
            )
        elif not limitations:
            findings.append(
                _finding(
                    "limitations_empty",
                    SEVERITY_ADVISORY,
                    artifact_id,
                    "limitations 为空表（确认确实无已知限制）",
                )
            )
    return findings


def _claim_text(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("claim") or item.get("text") or "").strip()
    return str(item or "").strip()


def cross_check_manuscript(
    entries: Sequence[Any], draft: str
) -> Dict[str, Any]:
    """双向核对 trace 与稿件：listed claim 落稿 / 未登记使用 / limitation 可见。"""
    findings: List[Dict[str, str]] = []
    normalized_draft = _normalize(draft)
    for index, entry in enumerate(entries or ()):
        if not isinstance(entry, dict):
            continue
        artifact_id = str(entry.get("artifact_id") or "").strip() or f"#{index}"
        claims = [
            _claim_text(item)
            for item in (entry.get("supported_manuscript_claims") or ())
            if _claim_text(item)
        ]
        landed = [claim for claim in claims if _normalize(claim) in normalized_draft]
        # (a) listed claim 必须落稿
        for claim in claims:
            if _normalize(claim) not in normalized_draft:
                findings.append(
                    _finding(
                        "claim_not_in_manuscript",
                        SEVERITY_BLOCK,
                        artifact_id,
                        f"登记的 claim 未在稿件中出现: {claim[:60]}",
                    )
                )
        # (b) 稿件用了 artifact_id 但无任何 listed claim 落稿 → 使用未登记
        if _normalize(artifact_id) in normalized_draft and not landed:
            findings.append(
                _finding(
                    "artifact_used_not_listed",
                    SEVERITY_BLOCK,
                    artifact_id,
                    "稿件提及该 artifact 但没有任何登记的 claim 落稿",
                )
            )
        # (c) limitation 必须可见
        for limitation in entry.get("limitations") or ():
            text = str(limitation or "").strip()
            if not text:
                continue
            if _normalize(text) not in normalized_draft:
                findings.append(
                    _finding(
                        "limitation_not_visible",
                        SEVERITY_BLOCK,
                        artifact_id,
                        f"已知 limitation 未在稿件/限制段出现: {text[:60]}",
                    )
                )
    blocking = sum(1 for f in findings if f["severity"] == SEVERITY_BLOCK)
    advisory = sum(1 for f in findings if f["severity"] == SEVERITY_ADVISORY)
    return {
        "findings": findings,
        "blocking": blocking,
        "advisory": advisory,
        "ok": blocking == 0,
    }


__all__ = [
    "REQUIRED_KEYS",
    "SEVERITY_ADVISORY",
    "SEVERITY_BLOCK",
    "VAGUE_TRANSFORMATION_MARKERS",
    "cross_check_manuscript",
    "parse_figure_table_trace",
    "validate_trace_entries",
]
