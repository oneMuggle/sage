"""选题新颖性核验（Scoop Check）。

对标 ResearchStudio ``scoop_check`` / IdeaSpark ``intent-recognition`` / 双通道
碰撞检索：

1. LLM 把研究问题拆成四轴（problem_framing / core_mechanism / key_insight /
   application_domain）并给出 ``signature_terms``（3–5 条机制特征词）与
   ``alias_terms``（2–4 条其他社区叫法）；LLM 不可用时回退为确定性词项
   （``key_concepts``）。
2. 多源候选检索（可注入 ``search_fn``；默认实现 OpenAlex 检索，fail-soft）。
3. 双通道时间窗：signature 近 10 个月、alias 近 48 个月（无日期候选保留）。
4. 确定性 overlap 打分 0–4（0 丢弃）→ level = 5 − max_overlap（5 = 无重叠 …
   1 = 完全重叠，overall 取最差值）。
5. 输出最接近先验 + 建议分歧轴的一句话 delta。

无 LLM / 无检索 / 无候选 → ``status="unverified"``（显式降级，不阻塞）。
全部确定性部分为纯函数，可进 benchmark。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

#: 新颖性拆解四轴
AXES: Tuple[str, ...] = (
    "problem_framing",
    "core_mechanism",
    "key_insight",
    "application_domain",
)

#: 双通道碰撞检索时间窗（月）
SIGNATURE_WINDOW_MONTHS = 10
ALIAS_WINDOW_MONTHS = 48

#: 报告里保留的最多候选数
MAX_REPORT_CANDIDATES = 10

#: level → 标签（5 无重叠 … 1 完全重叠）
LEVEL_LABELS: Dict[int, str] = {
    5: "no_overlap",
    4: "low_overlap",
    3: "moderate_overlap",
    2: "high_overlap",
    1: "full_overlap",
}

_WS_RE = re.compile(r"\s+")
_FENCE_RE = re.compile(r"^```\s*(?:json)?\s*|\s*```$", re.IGNORECASE)
_HTTP_TIMEOUT_S = 8.0
OPENALEX_API = "https://api.openalex.org/works"


def _normalize(text: str) -> str:
    return _WS_RE.sub(" ", (text or "").strip()).lower()


@dataclass(frozen=True)
class NoveltyQueryTerms:
    """检索词项与四轴拆解。"""

    signature_terms: Tuple[str, ...] = ()
    alias_terms: Tuple[str, ...] = ()
    axes: Tuple[Tuple[str, str], ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "signature_terms": list(self.signature_terms),
            "alias_terms": list(self.alias_terms),
            "axes": dict(self.axes),
        }


@dataclass(frozen=True)
class CollisionCandidate:
    """碰撞候选（潜在的最接近先验）。"""

    title: str
    year: Optional[int] = None
    month: Optional[int] = None
    url: str = ""
    abstract: str = ""
    source: str = ""
    overlap: int = 0
    channel: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "year": self.year,
            "month": self.month,
            "url": self.url,
            "source": self.source,
            "overlap": self.overlap,
            "channel": self.channel,
        }


@dataclass(frozen=True)
class NoveltyReport:
    """新颖性核验报告（``status="checked"`` 或 ``"unverified"``）。"""

    status: str
    level: Optional[int]
    level_label: str
    max_overlap: Optional[int]
    terms: NoveltyQueryTerms
    candidates: Tuple[CollisionCandidate, ...] = ()
    delta: str = ""
    reasons: Tuple[str, ...] = ()
    checked_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()  # noqa: UP017
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "level": self.level,
            "level_label": self.level_label,
            "max_overlap": self.max_overlap,
            "terms": self.terms.to_dict(),
            "candidates": [c.to_dict() for c in self.candidates],
            "delta": self.delta,
            "reasons": list(self.reasons),
            "checked_at": self.checked_at,
        }


def _clean_terms(raw: Any, max_n: int) -> List[str]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):  # noqa: UP038 — py38 兼容
        return []
    out: List[str] = []
    seen: set = set()
    for item in raw:
        text = " ".join(str(item or "").split())
        if len(text) < 2:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= max_n:
            break
    return out


def parse_query_terms(raw: str) -> Optional[NoveltyQueryTerms]:
    """严格 JSON 解析 LLM 的四轴 + 词项输出；无法解析或无有效词项返回 None。"""
    text = _FENCE_RE.sub("", (raw or "").strip())
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    signature = _clean_terms(data.get("signature_terms"), 5)
    alias = _clean_terms(data.get("alias_terms"), 4)
    if not signature and not alias:
        return None
    axes: List[Tuple[str, str]] = []
    raw_axes = data.get("axes")
    if isinstance(raw_axes, dict):
        for axis in AXES:
            value = " ".join(str(raw_axes.get(axis) or "").split())
            if value:
                axes.append((axis, value))
    return NoveltyQueryTerms(
        signature_terms=tuple(signature),
        alias_terms=tuple(alias),
        axes=tuple(axes),
    )


def deterministic_query_terms(
    research_question: str, key_concepts: Sequence[str] = ()
) -> NoveltyQueryTerms:
    """LLM 不可用时的确定性回退：以 key_concepts 为 signature 词项。"""
    signature = _clean_terms(list(key_concepts or ()), 5)
    if not signature and (research_question or "").strip():
        signature = _clean_terms([research_question.strip()[:60]], 1)
    return NoveltyQueryTerms(signature_terms=tuple(signature))


def _terms_for_channel(
    terms: NoveltyQueryTerms, channel: Optional[str]
) -> Tuple[str, ...]:
    """通道词项：该通道为空时回退到全部词项（避免空通道把候选判 0 分丢弃）。"""
    if channel == "signature" and terms.signature_terms:
        return terms.signature_terms
    if channel == "alias" and terms.alias_terms:
        return terms.alias_terms
    return terms.signature_terms + terms.alias_terms


@lru_cache(maxsize=512)
def _term_pattern(term: str) -> re.Pattern:
    """英文词项按字母边界匹配（防 AI 命中 training）；CJK 按子串匹配。"""
    norm = _normalize(term)
    if all(ord(char) < 128 for char in norm):
        body = r"\s+".join(re.escape(part) for part in norm.split(" "))
        return re.compile(r"(?<![A-Za-z])" + body + r"(?![A-Za-z])")
    return re.compile(re.escape(norm))


def score_overlap(
    terms: NoveltyQueryTerms,
    candidate: CollisionCandidate,
    channel: Optional[str] = None,
) -> int:
    """确定性 overlap 打分 0–4：标题精确命中最强（4），否则按命中词项数封顶。"""
    text = _normalize(f"{candidate.title} {candidate.abstract}")
    if not text.strip():
        return 0
    relevant = [t for t in _terms_for_channel(terms, channel) if t.strip()]
    if not relevant:
        return 0
    normalized_title = _normalize(candidate.title)
    for term in relevant:
        norm_term = _normalize(term)
        if len(norm_term) >= 4 and norm_term == normalized_title:
            return 4
    matched = {t for t in relevant if _term_pattern(t).search(text)}
    return min(4, len(matched))


def compute_level(overlaps: Sequence[int]) -> int:
    """overall level：5 − max_overlap（5 = 无重叠 … 1 = 完全重叠）。"""
    if not overlaps:
        return 5
    return max(1, 5 - max(int(value) for value in overlaps))


def level_label(level: Optional[int]) -> str:
    if level is None:
        return "unverified"
    return LEVEL_LABELS.get(level, "unknown")


def _candidate_age_months(
    candidate: CollisionCandidate, now_year: int, now_month: int
) -> Optional[int]:
    """候选距今年龄（月）。缺月份按年末最晚可能（12 月）处理——当前年论文
    不因缺月份被误算成 11 个月而错归旧窗（保守保留在近窗）。"""
    if candidate.year is None:
        return None
    month = (
        candidate.month
        if isinstance(candidate.month, int) and 1 <= candidate.month <= 12
        else 12
    )
    age = (now_year - candidate.year) * 12 + (now_month - month)
    return max(0, age)


def filter_and_score(
    candidates: Sequence[CollisionCandidate],
    terms: NoveltyQueryTerms,
    now: datetime,
    *,
    signature_months: int = SIGNATURE_WINDOW_MONTHS,
    alias_months: int = ALIAS_WINDOW_MONTHS,
) -> List[CollisionCandidate]:
    """双通道时间窗过滤 + overlap 打分 + 标题去重（0 分丢弃）。

    - 近 ``signature_months`` 个月 → signature 通道（用 signature 词项打分）；
    - 近 ``alias_months`` 个月 → alias 通道（用 alias 词项打分）；
    - 无日期候选保留（全词项打分）；早于长窗的丢弃。
    """
    now_year = now.year
    now_month = now.month
    kept: Dict[str, CollisionCandidate] = {}
    for candidate in candidates:
        if not (candidate.title or "").strip():
            continue
        age = _candidate_age_months(candidate, now_year, now_month)
        if age is None:
            channel: Optional[str] = None
            channel_name = "undated"
        elif age <= signature_months:
            channel = "signature"
            channel_name = "signature"
        elif age <= alias_months:
            channel = "alias"
            channel_name = "alias"
        else:
            continue
        overlap = score_overlap(terms, candidate, channel)
        if overlap <= 0:
            continue
        key = _normalize(candidate.title)
        scored = CollisionCandidate(
            title=candidate.title,
            year=candidate.year,
            month=candidate.month,
            url=candidate.url,
            abstract=candidate.abstract,
            source=candidate.source,
            overlap=overlap,
            channel=channel_name,
        )
        existing = kept.get(key)
        if existing is None or scored.overlap > existing.overlap:
            kept[key] = scored
    results = list(kept.values())
    results.sort(key=lambda c: (-c.overlap, -(c.year or 0), c.title.lower()))
    return results


def build_delta(
    terms: NoveltyQueryTerms, findings: Sequence[CollisionCandidate]
) -> str:
    """确定性 delta：最接近先验 + 建议分歧轴（一句话）。"""
    if not findings:
        return "检索范围内未发现明显重叠的先验工作；建议在投稿前再做一次窄窗复查。"
    top = findings[:3]
    priors = "；".join(
        f"《{c.title}》（{c.year if c.year is not None else 'n.d.'}，overlap={c.overlap}/4）"
        for c in top
    )
    axes_hint = "、".join(value for _axis, value in terms.axes if value)
    if not axes_hint:
        axes_hint = "、".join(terms.signature_terms)
    axes_hint = axes_hint[:60]
    return f"最接近先验：{priors}。建议明确与先验在「{axes_hint}」上的分歧与增量。"


def _coerce_candidate(raw: Any) -> Optional[CollisionCandidate]:
    if not isinstance(raw, dict):
        return None
    title = " ".join(str(raw.get("title") or "").split())
    if not title:
        return None
    year_raw = raw.get("year")
    try:
        year = (
            int(year_raw)
            if year_raw is not None and str(year_raw).strip()
            else None
        )
    except (TypeError, ValueError):
        year = None
    month_raw = raw.get("month")
    try:
        month = (
            int(month_raw)
            if month_raw is not None and str(month_raw).strip()
            else None
        )
    except (TypeError, ValueError):
        month = None
    return CollisionCandidate(
        title=title,
        year=year,
        month=month,
        url=str(raw.get("url") or ""),
        abstract=str(raw.get("abstract") or ""),
        source=str(raw.get("source") or ""),
    )


def normalize_candidates(raw: Sequence[Any]) -> List[CollisionCandidate]:
    out: List[CollisionCandidate] = []
    for item in raw or ():
        candidate = (
            item if isinstance(item, CollisionCandidate) else _coerce_candidate(item)
        )
        if candidate is not None:
            out.append(candidate)
    return out


def _http_get_json(url: str, timeout: float = _HTTP_TIMEOUT_S) -> Optional[Any]:
    request = urllib.request.Request(
        url, headers={"User-Agent": "sage-novelty-check/1.0"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 — 检索失败 fail-soft
        return None


def _year_month_from_date(date_text: Any) -> Tuple[Optional[int], Optional[int]]:
    text = str(date_text or "").strip()
    if not text:
        return None, None
    parts = text.split("-")
    year: Optional[int] = None
    month: Optional[int] = None
    if len(parts) >= 1 and parts[0].isdigit():
        year = int(parts[0])
    if len(parts) >= 2 and parts[1].isdigit():
        month = int(parts[1])
    return year, month


def openalex_search(
    terms: NoveltyQueryTerms, *, per_query: int = 10
) -> List[Dict[str, Any]]:
    """默认检索实现：OpenAlex 关键词检索（fail-soft，失败返回空列表）。

    各查询词并发请求（线程池），最坏延迟 ≈ 单请求超时而非 N× 串行。
    """
    queries = list(terms.signature_terms[:3]) + list(terms.alias_terms[:2])
    if not queries:
        return []
    select = "title,publication_year,publication_date,doi"

    def _fetch(query: str) -> Any:
        url = (
            f"{OPENALEX_API}?search={urllib.parse.quote(query)}"
            f"&per-page={per_query}&select={select}"
        )
        return _http_get_json(url)

    with ThreadPoolExecutor(max_workers=min(len(queries), 5)) as pool:
        responses = list(pool.map(_fetch, queries))

    seen: set = set()
    out: List[Dict[str, Any]] = []
    for data in responses:
        if not isinstance(data, dict):
            continue
        for work in data.get("results") or ():
            if not isinstance(work, dict):
                continue
            title = " ".join(str(work.get("title") or "").split())
            if not title:
                continue
            key = _normalize(title)
            if key in seen:
                continue
            seen.add(key)
            year, month = _year_month_from_date(work.get("publication_date"))
            if year is None and work.get("publication_year") is not None:
                try:
                    year = int(work.get("publication_year"))
                except (TypeError, ValueError):
                    year = None
            out.append(
                {
                    "title": title,
                    "year": year,
                    "month": month,
                    "url": str(work.get("doi") or ""),
                    "source": "openalex",
                }
            )
    return out


_TERMS_PROMPT = (
    "你是科研选题新颖性核验助手。请把给定研究问题拆成四个轴，并给出检索词。\n"
    "严格按以下 JSON 输出（不要 markdown 代码块）：\n"
    '{"axes": {"problem_framing": "问题框架", "core_mechanism": "核心机制", '
    '"key_insight": "关键洞察", "application_domain": "应用领域"}, '
    '"signature_terms": ["3-5 个机制/方法特征短语"], '
    '"alias_terms": ["2-4 个其他社区对同一机制/问题的叫法"]}\n'
    "研究问题：{question}\n"
    "关键概念：{concepts}\n"
)


def build_terms_prompt(research_question: str, key_concepts: Sequence[str]) -> str:
    return _TERMS_PROMPT.format(
        question=(research_question or "").strip(),
        concepts="、".join(str(c) for c in key_concepts or () if str(c).strip())
        or "（无）",
    )


def _unverified_report(
    terms: NoveltyQueryTerms, reasons: Sequence[str], now: datetime
) -> NoveltyReport:
    return NoveltyReport(
        status="unverified",
        level=None,
        level_label="unverified",
        max_overlap=None,
        terms=terms,
        reasons=tuple(reasons),
        checked_at=now.isoformat(),
    )


async def run_novelty_check(
    research_question: str,
    key_concepts: Sequence[str] = (),
    *,
    llm_call: Optional[Callable[[str], Awaitable[str]]] = None,
    search_fn: Optional[Callable[[NoveltyQueryTerms], Sequence[Any]]] = None,
    now: Optional[datetime] = None,
) -> NoveltyReport:
    """执行新颖性核验（LLM 可缺省 → 确定性回退；无检索 → 显式 unverified）。"""
    now_dt = now or datetime.now(timezone.utc)  # noqa: UP017
    reasons: List[str] = []

    terms: Optional[NoveltyQueryTerms] = None
    if llm_call is not None:
        try:
            raw = await llm_call(build_terms_prompt(research_question, key_concepts))
            terms = parse_query_terms(raw)
            if terms is None:
                reasons.append("llm_parse_failed: LLM 词项输出无法解析，回退确定性词项")
        except Exception as exc:  # noqa: BLE001 — LLM 失败不阻塞
            reasons.append(f"llm_error: {exc}")
    if terms is None:
        terms = deterministic_query_terms(research_question, key_concepts)
    if not terms.signature_terms and not terms.alias_terms:
        return _unverified_report(
            terms, reasons + ["no_query_terms: 缺少研究问题关键词，无法检索"], now_dt
        )
    if search_fn is None:
        return _unverified_report(terms, reasons + ["no_search: 未接入文献检索"], now_dt)
    try:
        if inspect.iscoroutinefunction(search_fn):
            raw_candidates = await search_fn(terms)
        else:
            loop = asyncio.get_running_loop()
            raw_candidates = await loop.run_in_executor(None, search_fn, terms)
    except Exception as exc:  # noqa: BLE001 — 检索失败不阻塞
        return _unverified_report(
            terms, reasons + [f"search_error: {exc}"], now_dt
        )

    candidates = normalize_candidates(raw_candidates or ())
    if not candidates:
        return _unverified_report(
            terms, reasons + ["no_candidates: 检索未返回候选"], now_dt
        )
    scored = filter_and_score(candidates, terms, now_dt)
    overlaps = [c.overlap for c in scored]
    max_overlap = max(overlaps) if overlaps else 0
    level = compute_level(overlaps)
    return NoveltyReport(
        status="checked",
        level=level,
        level_label=level_label(level),
        max_overlap=max_overlap,
        terms=terms,
        candidates=tuple(scored[:MAX_REPORT_CANDIDATES]),
        delta=build_delta(terms, scored),
        reasons=tuple(reasons),
        checked_at=now_dt.isoformat(),
    )


__all__ = [
    "ALIAS_WINDOW_MONTHS",
    "AXES",
    "LEVEL_LABELS",
    "MAX_REPORT_CANDIDATES",
    "SIGNATURE_WINDOW_MONTHS",
    "CollisionCandidate",
    "NoveltyQueryTerms",
    "NoveltyReport",
    "build_delta",
    "build_terms_prompt",
    "compute_level",
    "deterministic_query_terms",
    "filter_and_score",
    "level_label",
    "normalize_candidates",
    "openalex_search",
    "parse_query_terms",
    "run_novelty_check",
    "score_overlap",
]
