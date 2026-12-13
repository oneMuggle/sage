"""passport v2 的证据累积区构建。

把 passport 从"文件哈希清单"升级为"跨阶段证据载体"：
- ``literature_corpus``：纳入判据 + 检索式溯源
- ``experiment_provenance``：实验配置快照 + 产物哈希
- ``claim_audit_results``：判定 + 定位符 + 语义问题分类

本模块只消费既有产物（papers / query_log / claims / evidence / scope /
provenance），不产生新的运行目录字段；缺文件时返回空列表，保证流水线
在早期阶段即可生成护照。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from .semantics import level_for_verdict

_SEMANTIC_RE = re.compile(r"\[semantic:([a-z_]+)\]")
_LEVEL_RE = re.compile(r"\[level:([a-z_]+)\]")


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):  # noqa: SIM108 — 双分支可读性优于三元
        value = obj.get(key, default)
    else:
        value = getattr(obj, key, default)
    return value if value is not None else default


def _as_tuple(value: Any) -> Tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):  # noqa: UP038 — py38 兼容
        return tuple(value)
    return (value,)


def build_corpus_entries(
    papers: Sequence[Any],
    queries: Sequence[Any],
    inclusion_criterion: str = "",
) -> List[Dict[str, Any]]:
    """构建语料条目，按 paper_key 排序以保证护照稳定。

    匹配规则：paper.source_query 与 query.text 文本一致，且若双方都有
    site_id 则必须相同（任一方缺失视为未冲突）。
    """
    query_index: List[Tuple[str, str, str]] = []
    for index, query_row in enumerate(queries, start=1):
        query_text = str(_get(query_row, "query") or "").strip()
        if not query_text:
            continue
        site_id = str(_get(query_row, "site_id") or "").strip()
        query_index.append((f"q{index}", query_text, site_id))

    indexed: List[Tuple[str, Any]] = []
    for paper in papers:
        key = str(_get(paper, "paper_key") or "").strip()
        if not key:
            continue
        indexed.append((key, paper))
    indexed.sort(key=lambda pair: pair[0])

    entries: List[Dict[str, Any]] = []
    for offset, (key, paper) in enumerate(indexed, start=1):
        source_query_raw = _get(paper, "source_query")
        source_query = str(source_query_raw or "").strip()
        source_site = str(_get(paper, "source_site") or "").strip()

        discovered: List[str] = []
        if source_query:
            for query_id, query_text, query_site in query_index:
                if query_text != source_query:
                    continue
                if source_site and query_site and source_site != query_site:
                    continue
                discovered.append(query_id)

        entries.append(
            {
                "corpus_entry_id": f"c{offset}",
                "paper_key": key,
                "title": str(_get(paper, "title") or "").strip(),
                "year": _get(paper, "year"),
                "source_site": source_site or None,
                "source_query": None if source_query_raw is None else source_query,
                "inclusion_criterion": str(inclusion_criterion or "").strip(),
                "discovered_by": discovered,
            }
        )
    return entries


def build_claim_audit(
    claims: Sequence[Any], evidence: Sequence[Any]
) -> List[Dict[str, Any]]:
    """构建 claim 审计条目，含语义分类、支撑级别与证据定位符。"""
    by_paper: Dict[str, List[Dict[str, Any]]] = {}
    for record in evidence:
        key = str(_get(record, "paper_key") or "").strip()
        if not key:
            continue
        by_paper.setdefault(key, []).append(
            {
                "evidence_id": str(_get(record, "evidence_id") or ""),
                "locator": _get(record, "locator"),
                "quote": _get(record, "quote"),
            }
        )

    audit: List[Dict[str, Any]] = []
    for claim in claims:
        notes = str(_get(claim, "notes", "") or "")
        semantic_match = _SEMANTIC_RE.search(notes)
        level_match = _LEVEL_RE.search(notes)
        semantic_class = semantic_match.group(1) if semantic_match else "none"
        semantic_graded = semantic_match is not None
        support_level = (
            level_match.group(1)
            if level_match
            else level_for_verdict(_get(claim, "verdict", ""))
        )

        locators: List[Dict[str, Any]] = []
        for citation_key in _as_tuple(_get(claim, "citation_keys")):
            key_text = str(citation_key).strip()
            if not key_text:
                continue
            for record in by_paper.get(key_text, []):
                locators.append(
                    {
                        "evidence_id": record["evidence_id"],
                        "paper_key": key_text,
                        "locator": record["locator"],
                        "quote": record["quote"],
                    }
                )

        audit.append(
            {
                "claim_id": str(_get(claim, "claim_id") or ""),
                "verdict": str(_get(claim, "verdict") or ""),
                "semantic_class": semantic_class,
                "semantic_graded": semantic_graded,
                "support_level": support_level,
                "citation_keys": list(_as_tuple(_get(claim, "citation_keys"))),
                "locators": locators,
            }
        )
    return audit


def build_experiment_provenance(run_dir: Path) -> List[Dict[str, Any]]:
    """采集 ``provenance/<stage>`` 下各阶段 JSON 产物的哈希。"""
    provenance_dir = Path(run_dir) / "provenance"
    if not provenance_dir.is_dir():
        return []
    entries: List[Dict[str, Any]] = []
    for stage_dir in sorted(
        item for item in provenance_dir.iterdir() if item.is_dir()
    ):
        for artifact in sorted(path for path in stage_dir.glob("*.json") if path.is_file()):
            entries.append(
                {
                    "stage": stage_dir.name,
                    "artifact": str(artifact.relative_to(stage_dir)),
                    "sha256": _sha256_file(artifact),
                    "bytes": artifact.stat().st_size,
                }
            )
        result_parts = stage_dir / "result.parts"
        if result_parts.is_dir():
            for part in sorted(result_parts.glob("*.json")):
                entries.append(
                    {
                        "stage": stage_dir.name,
                        "artifact": f"result.parts/{part.name}",
                        "sha256": _sha256_file(part),
                        "bytes": part.stat().st_size,
                    }
                )
    return entries


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_scope_answer(run_dir: Path) -> str:
    """读 ``scope.json`` 的 ``answer`` 字段；缺失或损坏返回空串。"""
    from .run_store import read_json

    raw = read_json(Path(run_dir) / "scope.json", default=None)
    if not isinstance(raw, dict):
        return ""
    answer = raw.get("answer")
    return str(answer or "").strip()


__all__ = [
    "build_claim_audit",
    "build_corpus_entries",
    "build_experiment_provenance",
    "read_scope_answer",
]
