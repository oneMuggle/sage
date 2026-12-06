"""选题种子文献的真实性核验（P2-1）。

选题对话 finalize 产生的 ``seed_literature`` 来自 LLM 想象。本模块把种子条目
对照 workspace 内**已收集的真实文献池**（literature_runs 直产或护照导出）做
确定性标题匹配：命中的种子以真实元数据替换并标注 ``is_verified=True``。

只读不写；任何目录缺失/坏行都容错跳过，不影响 finalize 主流程。
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.literature.run_store import read_jsonl

from .models import SeedLiterature

log = logging.getLogger(__name__)

#: 标题相似度阈值（token 集合 Jaccard 或包含关系）
MATCH_THRESHOLD = 0.6
#: 包含规则要求的最小归一长度（避免短标题误配）；
#: CJK 标题无空格分词，放宽到 4 字。
_CONTAIN_MIN_LEN = 8
_CONTAIN_MIN_LEN_CJK = 4

_PUNCT_RE = re.compile(r"[^\w一-鿿]+", re.UNICODE)


def _has_cjk(text: str) -> bool:
    return any("一" <= ch <= "鿿" for ch in text)


def _normalize_title(title: str) -> str:
    """小写化 + 去标点 + 空白折叠。"""
    cleaned = _PUNCT_RE.sub(" ", (title or "").lower())
    return " ".join(cleaned.split())


def _match_score(left: str, right: str) -> float:
    """归一标题相似度：token Jaccard 或包含关系（长度 ≥ 阈值）。"""
    a = _normalize_title(left)
    b = _normalize_title(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    min_len = _CONTAIN_MIN_LEN_CJK if (_has_cjk(a) or _has_cjk(b)) else _CONTAIN_MIN_LEN
    if len(a) >= min_len and len(b) >= min_len and (a in b or b in a):
        return 1.0
    tokens_a = set(a.split())
    tokens_b = set(b.split())
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return intersection / union if union else 0.0


def _read_rows(path: Path) -> List[Dict[str, Any]]:
    try:
        return read_jsonl(path)
    except (OSError, ValueError) as exc:
        log.warning("读取文献池失败，跳过: %s (%s)", path, exc)
        return []


def collect_workspace_papers(workspace_path: str) -> List[Dict[str, Any]]:
    """收集 workspace 内已收集的真实文献条目（去重）。

    来源：
    - ``.sage/literature_runs/<run_id>/papers.jsonl``（run 直产）
    - ``.sage/**/passport/papers.jsonl``（护照导出）
    """
    root = Path(workspace_path).expanduser() / ".sage"
    if not root.is_dir():
        return []

    rows: List[Dict[str, Any]] = []
    for pattern in ("literature_runs/*/papers.jsonl", "**/passport/papers.jsonl"):
        for path in sorted(root.glob(pattern)):
            rows.extend(_read_rows(path))

    deduped: List[Dict[str, Any]] = []
    seen: set = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        key = str(row.get("paper_key") or "").strip() or _normalize_title(title)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def match_paper(title: str, papers: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """按标题找最相似的真实文献条目（低于阈值返回 None）。"""
    best: Optional[Dict[str, Any]] = None
    best_score = 0.0
    for paper in papers:
        score = _match_score(title, str(paper.get("title") or ""))
        if score > best_score:
            best = paper
            best_score = score
    if best is None or best_score < MATCH_THRESHOLD:
        return None
    return best


def _year_of(raw: Any) -> Optional[int]:
    text = str(raw).strip() if raw is not None else ""
    if text.isdigit():
        try:
            return int(text)
        except ValueError:  # pragma: no cover — isdigit 已保证
            return None
    match = re.search(r"(19|20)\d{2}", text)
    return int(match.group(0)) if match else None


def verify_seeds(
    seeds: Sequence[SeedLiterature],
    papers: Sequence[Dict[str, Any]],
) -> Tuple[SeedLiterature, ...]:
    """把种子文献对照真实文献池核验；命中者以真实元数据替换。"""
    if not papers:
        return tuple(replace(seed, is_verified=False) for seed in seeds)

    verified: List[SeedLiterature] = []
    for seed in seeds:
        paper = match_paper(seed.title, papers)
        if paper is None:
            verified.append(replace(seed, is_verified=False))
            continue
        url = str(paper.get("url") or "").strip() or None
        verified.append(
            replace(
                seed,
                title=str(paper.get("title") or seed.title),
                authors=tuple(str(a) for a in (paper.get("authors") or ())),
                year=_year_of(paper.get("year")),
                url=url or seed.url,
                is_verified=True,
                verified_paper_key=str(paper.get("paper_key") or "").strip() or None,
                verified_url=url,
            )
        )
    return tuple(verified)


__all__ = [
    "MATCH_THRESHOLD",
    "collect_workspace_papers",
    "match_paper",
    "verify_seeds",
]
