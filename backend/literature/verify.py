"""引用核验 M2b：外部元数据 2-of-3 共识 + 证据级 claim 支持。

- ``MetadataLookup``：Crossref / OpenAlex / Semantic Scholar 的窄接口。
- ``verify_paper_metadata``：至少两家命中标题/年份/作者才算 ``verified``。
- ``verify_run_metadata``：对运行目录全部文献跑核验，写
  ``metadata_verification.json``。
- ``apply_evidence_support``：确定性 Layer 3a——claim 引用的论文若没有
  任何 evidence 记录，标记 ``flagged``（语义支持留 LLM 核验）。
"""

from __future__ import annotations

import difflib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from .models import PaperRecord, SiteProfile
from .pipeline_models import Claim, ClaimVerdict
from .run_store import LiteratureRun, list_papers, write_json
from .verifiers.adapter import AdapterCitationVerifier, enrich_verdicts_with_adapter_urls

_USER_AGENT = "SageLiterature/1.0 (local research assistant)"
_TIMEOUT_S = 8.0
_UNPAYWALL_MIN_INTERVAL_S = 1.0
#: DOI 指向的候选与稿件标题相似度低于该阈值 → doi_mismatch（对标 ARS ≥0.70）。
DOI_TITLE_SIMILARITY_THRESHOLD = 0.70
#: 元数据查询缓存：90 天 TTL / 30 天后 stale 提示（对标 ARS SQLite 缓存口径）。
CACHE_TTL_DAYS = 90
CACHE_STALE_DAYS = 30

ACCESS_STATUSES: Tuple[str, ...] = ("subscription", "oa", "closed", "unknown")
_ACCESS_PRIORITY = {"subscription": 3, "oa": 2, "closed": 1, "unknown": 0}


class MetadataLookup(Protocol):
    name: str

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]: ...


def _get_json(url: str) -> Optional[Dict[str, Any]]:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _get_text(url: str, accept: str = "application/atom+xml") -> Optional[str]:
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": accept}
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
            return response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _doi_of(paper: PaperRecord) -> Optional[str]:
    doi = (paper.doi or "").strip()
    if not doi and paper.paper_key.lower().startswith("doi:"):
        doi = paper.paper_key[4:].strip()
    if not doi:
        return None
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if doi.startswith(prefix):
            doi = doi[len(prefix):]
    return doi.strip() or None


def _arxiv_of(paper: PaperRecord) -> Optional[str]:
    key = paper.paper_key.strip()
    if key.lower().startswith("arxiv:"):
        return key[6:].strip() or None
    match = re.search(r"arxiv\.org/(?:abs|pdf)/([^?#]+)", paper.url or "")
    if not match:
        return None
    # 兼容 /pdf/2401.00001v2.pdf 与旧式 cs/0601001
    ident = re.sub(r"\.pdf$", "", match.group(1).strip()).strip("/")
    return ident or None


class CrossrefLookup:
    name = "crossref"

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]:
        doi = _doi_of(paper)
        if not doi:
            return None
        data = _get_json("https://api.crossref.org/works/" + urllib.parse.quote(doi, safe=""))
        if not data:
            return None
        message = data.get("message") or {}
        authors = [
            f"{a.get('given', '')} {a.get('family', '')}".strip()
            for a in message.get("author") or []
        ]
        year = None
        parts = (message.get("issued") or {}).get("date-parts") or []
        if parts and parts[0]:
            year = str(parts[0][0])
        return {
            "source": self.name,
            "title": ((message.get("title") or [""])[0] or "").strip(),
            "year": year,
            "authors": authors,
            "doi": message.get("DOI"),
        }


class OpenAlexLookup:
    name = "openalex"

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]:
        doi = _doi_of(paper)
        arxiv = _arxiv_of(paper)
        if doi:
            ident = "doi:" + urllib.parse.quote(doi, safe="")
        elif arxiv:
            ident = "arxiv:" + urllib.parse.quote(arxiv, safe="")
        else:
            return None
        data = _get_json("https://api.openalex.org/works/" + ident)
        if not data:
            return None
        authors = [
            (a.get("author") or {}).get("display_name", "")
            for a in data.get("authorships") or []
        ]
        return {
            "source": self.name,
            "title": (data.get("title") or "").strip(),
            "year": str(data["publication_year"]) if data.get("publication_year") else None,
            "authors": [a for a in authors if a],
            "doi": data.get("doi"),
        }


class SemanticScholarLookup:
    name = "semantic_scholar"

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]:
        doi = _doi_of(paper)
        arxiv = _arxiv_of(paper)
        if doi:
            ident = "DOI:" + doi
        elif arxiv:
            ident = "arXiv:" + arxiv
        else:
            return None
        data = _get_json(
            "https://api.semanticscholar.org/graph/v1/paper/"
            + urllib.parse.quote(ident, safe=":")
            + "?fields=title,year,authors,externalIds"
        )
        if not data:
            return None
        return {
            "source": self.name,
            "title": (data.get("title") or "").strip(),
            "year": str(data["year"]) if data.get("year") else None,
            "authors": [a.get("name", "") for a in data.get("authors") or []],
            "doi": (data.get("externalIds") or {}).get("DOI"),
        }


def _parse_arxiv_feed(text: str) -> Optional[Dict[str, Any]]:
    """解析 arXiv Atom feed 的第一个 entry（正则无 XML 依赖；解析失败返回 None）。"""
    entry_match = re.search(r"<entry>(.*?)</entry>", text or "", re.DOTALL)
    if not entry_match:
        return None
    entry = entry_match.group(1)
    title_match = re.search(r"<title>(.*?)</title>", entry, re.DOTALL)
    title = " ".join(title_match.group(1).split()) if title_match else ""
    if not title:
        return None
    authors = [
        " ".join(name.split())
        for name in re.findall(
            r"<author>\s*<name>(.*?)</name>", entry, re.DOTALL
        )
    ]
    published = re.search(r"<published>(\d{4})", entry)
    doi_match = re.search(r"<arxiv:doi[^>]*>(.*?)</arxiv:doi>", entry, re.DOTALL)
    return {
        "source": "arxiv",
        "title": title,
        "year": published.group(1) if published else None,
        "authors": [a for a in authors if a],
        "doi": doi_match.group(1).strip() if doi_match else None,
    }


class ArxivLookup:
    """arXiv 元数据查询（export.arxiv.org Atom API；fail-soft）。"""

    name = "arxiv"

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]:
        arxiv = _arxiv_of(paper)
        if not arxiv:
            return None
        bare = re.sub(r"v\d+$", "", arxiv)
        url = "https://export.arxiv.org/api/query?id_list=" + urllib.parse.quote(
            bare, safe="/"
        )
        text = _get_text(url)
        if not text:
            return None
        return _parse_arxiv_feed(text)


def default_lookups() -> List[MetadataLookup]:
    return [
        CrossrefLookup(),
        OpenAlexLookup(),
        SemanticScholarLookup(),
        ArxivLookup(),
    ]


def merge_access_status(*statuses: str) -> str:
    """按优先级合并可得性：subscription > oa > closed > unknown。"""
    if not statuses:
        return "unknown"
    return max(statuses, key=lambda status: _ACCESS_PRIORITY.get(status, 0))


class UnpaywallLookup:
    """Unpaywall OA 可得性查询（spec §7.3）；无 email 时不可用。

    与元数据轴分开装配——混入 ``default_lookups()`` 会污染核验报告。
    """

    name = "unpaywall"

    def __init__(
        self,
        contact_email: str,
        min_interval_s: float = _UNPAYWALL_MIN_INTERVAL_S,
    ) -> None:
        self.contact_email = (contact_email or "").strip()
        self.min_interval_s = min_interval_s
        self._last_call_at = 0.0

    @property
    def available(self) -> bool:
        return bool(self.contact_email)

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]:
        if not self.available:
            return None
        doi = _doi_of(paper)
        if not doi:
            return None
        now = time.monotonic()
        if now - self._last_call_at < self.min_interval_s:
            return None
        self._last_call_at = now
        url = (
            "https://api.unpaywall.org/v2/"
            + urllib.parse.quote(doi, safe="")
            + "?email="
            + urllib.parse.quote(self.contact_email, safe="")
        )
        data = _get_json(url)
        if not data:
            return None
        is_oa = bool(data.get("is_oa"))
        best = data.get("best_oa_location") or {}
        return {
            "source": self.name,
            "is_oa": is_oa,
            "oa_status": (data.get("oa_status") or "").strip() or None,
            "best_oa_url": best.get("url_for_pdf") or best.get("url"),
            "access_status": "oa" if is_oa else "closed",
        }


def build_oa_lookups(profile: Optional[SiteProfile]) -> List[UnpaywallLookup]:
    """按站点合规配置装配 OA 轴；缺 email 时返回空列表（不阻断主链路）。"""
    if profile is None:
        return []
    email = (profile.compliance.contact_email or "").strip()
    if not email:
        return []
    return [UnpaywallLookup(contact_email=email)]


def verify_run_access(
    run: LiteratureRun,
    lookups: Optional[Sequence[UnpaywallLookup]] = None,
    profile: Optional[SiteProfile] = None,
) -> Dict[str, Any]:
    """对运行目录全部文献跑 OA 可得性判定，写 ``access_verification.json``。"""
    if lookups is None:
        lookups = build_oa_lookups(profile)
    items: List[Dict[str, Any]] = []
    for paper in list_papers(run):
        status = "unknown"
        best_oa_url = None
        source = None
        for lookup in lookups:
            candidate = lookup.lookup(paper)
            if candidate is None:
                continue
            status = merge_access_status(status, candidate.get("access_status") or "unknown")
            best_oa_url = candidate.get("best_oa_url") or best_oa_url
            source = candidate.get("source")
        items.append(
            {
                "paper_key": paper.paper_key,
                "access_status": status,
                "best_oa_url": best_oa_url,
                "source": source,
            }
        )
    report = {
        "items": items,
        "oa": sum(1 for item in items if item["access_status"] == "oa"),
        "subscription": sum(1 for item in items if item["access_status"] == "subscription"),
        "closed": sum(1 for item in items if item["access_status"] == "closed"),
        "unknown": sum(1 for item in items if item["access_status"] == "unknown"),
    }
    write_json(run.run_dir / "access_verification.json", report)
    return report


def _normalize(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", (text or "").lower())


def _surname(author: str) -> str:
    """作者姓启发式：``Surname, Given`` 取逗号前；否则取最后一个空白词。"""
    text = (author or "").strip()
    if not text:
        return ""
    if "," in text:
        head = text.split(",", 1)[0].strip()
        if head:
            return _normalize(head)
    parts = text.split()
    return _normalize(parts[-1]) if parts else ""


@dataclass
class FieldMatch:
    """Tier-0 字段级比对结果（ARS：规范化标题完全相等 + 第一作者姓）。"""

    title_exact: bool
    first_author_match: bool
    year_match: Optional[bool]
    matched: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title_exact": self.title_exact,
            "first_author_match": self.first_author_match,
            "year_match": self.year_match,
            "matched": self.matched,
        }


def compare_metadata(paper: PaperRecord, candidate: Dict[str, Any]) -> FieldMatch:
    """字段级比对：规范化标题全等 + 第一作者姓一致 + 年份不冲突。

    - 任一侧无作者信息时无法判定第一作者，按不阻断处理（True）；
    - 年份任一侧缺失时 ``year_match`` 为 None（不阻断），两侧都有且不同则 False。
    """
    expected = _normalize(paper.title)
    actual = _normalize(str(candidate.get("title") or ""))
    title_exact = bool(expected) and expected == actual
    paper_authors = [author for author in (paper.authors or ()) if author]
    cand_authors = [str(author) for author in (candidate.get("authors") or []) if author]
    if paper_authors and cand_authors:
        first_author_match = _surname(paper_authors[0]) == _surname(cand_authors[0])
    else:
        first_author_match = True
    if paper.year and candidate.get("year"):
        year_match: Optional[bool] = str(paper.year) == str(candidate["year"])
    else:
        year_match = None
    matched = title_exact and first_author_match and (year_match is not False)
    return FieldMatch(
        title_exact=title_exact,
        first_author_match=first_author_match,
        year_match=year_match,
        matched=matched,
    )


def metadata_matches(paper: PaperRecord, candidate: Dict[str, Any]) -> bool:
    return compare_metadata(paper, candidate).matched


def title_similarity(left: str, right: str) -> float:
    """归一标题相似度（difflib ratio 0..1；任一侧为空返回 0.0，全等返回 1.0）。"""
    a = _normalize(left or "")
    b = _normalize(right or "")
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return round(difflib.SequenceMatcher(None, a, b).ratio(), 4)


class TTLMetadataCache:
    """外部元数据查询的本地 TTL 缓存（JSON 文件，fail-soft）。

    - 默认 90 天 TTL（过期条目视为未命中）；30 天后查询结果标记 stale 提示；
    - 文件损坏/不可写时视为无缓存，不阻断核验。
    """

    def __init__(
        self,
        path: Optional[Path] = None,
        ttl_days: int = CACHE_TTL_DAYS,
        stale_days: int = CACHE_STALE_DAYS,
        now: Optional[Callable[[], float]] = None,
    ) -> None:
        self.path = Path(path) if path is not None else Path.home() / ".sage" / "metadata-cache.json"
        self.ttl_s = float(ttl_days) * 86400.0
        self.stale_s = float(stale_days) * 86400.0
        self._now = now or time.time

    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        entries = data.get("entries") if isinstance(data, dict) else None
        return entries if isinstance(entries, dict) else {}

    def _write(self, entries: Dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_name(self.path.name + ".tmp")
            tmp_path.write_text(
                json.dumps({"entries": entries}, ensure_ascii=False), encoding="utf-8"
            )
            tmp_path.replace(self.path)
        except OSError:
            pass

    def get(self, key: str) -> Tuple[bool, Optional[Dict[str, Any]], Optional[int]]:
        """返回 (命中, 值, 缓存年龄天数)；过期/缺失视为未命中。"""
        entries = self._load()
        record = entries.get(key)
        if not isinstance(record, dict):
            return False, None, None
        fetched_at = record.get("fetched_at")
        value = record.get("value")
        if not isinstance(fetched_at, (int, float)) or not isinstance(value, dict):  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
            return False, None, None
        age_s = self._now() - float(fetched_at)
        if age_s > self.ttl_s:
            return False, None, None
        age_days = int(age_s // 86400)
        return True, value, age_days

    def set(self, key: str, value: Dict[str, Any]) -> None:
        entries = self._load()
        entries[key] = {"fetched_at": self._now(), "value": value}
        self._write(entries)

    def is_stale(self, age_days: Optional[int]) -> bool:
        return age_days is not None and age_days * 86400 >= self.stale_s


def _cache_key(lookup_name: str, paper: PaperRecord) -> str:
    ident = _doi_of(paper) or _arxiv_of(paper) or paper.paper_key
    return f"{lookup_name}:{ident}"


def lookup_with_cache(
    lookup: MetadataLookup,
    paper: PaperRecord,
    cache: Optional[TTLMetadataCache],
) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    """走缓存的 lookup：返回 (候选, 缓存年龄天数；未命中/直查为 None)。

    只缓存非空候选（负面结果不缓存，避免网络抖动被永久化）。
    """
    if cache is None:
        return lookup.lookup(paper), None
    key = _cache_key(lookup.name, paper)
    hit, value, age_days = cache.get(key)
    if hit:
        return value, age_days
    candidate = lookup.lookup(paper)
    if candidate is not None:
        cache.set(key, candidate)
    return candidate, None


class CachedLookup:
    """带 TTL 缓存的 MetadataLookup 包装器（组合式，不改动原 lookup）。"""

    def __init__(self, inner: MetadataLookup, cache: TTLMetadataCache) -> None:
        self.inner = inner
        self.name = inner.name
        self.cache = cache

    def lookup_with_age(
        self, paper: PaperRecord
    ) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
        """返回 (候选, 缓存年龄天数)；调用方据此标注 stale。"""
        return lookup_with_cache(self.inner, paper, self.cache)

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]:
        candidate, _age = self.lookup_with_age(paper)
        return candidate


def default_lookups_cached(
    cache_path: Optional[Path] = None,
) -> List[MetadataLookup]:
    """默认四索引 lookup 的带缓存版本（共享同一 TTLMetadataCache）。"""
    cache = TTLMetadataCache(cache_path)
    return [CachedLookup(lookup, cache) for lookup in default_lookups()]


@dataclass
class PaperMetadataVerdict:
    paper_key: str
    status: str  # verified | partial | unverified | skipped
    matched: int = 0
    checks: List[Dict[str, Any]] = field(default_factory=list)
    #: 三值存在性（对标 ARS lookup_verified）：
    #: "true"=共识可信；"false"=仅限 ID 索引命中但标题严重不符（doi_mismatch）；
    #: "unresolvable"=无数据/部分命中/混合；"skipped"=无 DOI/arXiv 未查询。
    lookup_verified: str = "unresolvable"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "paper_key": self.paper_key,
            "status": self.status,
            "lookup_verified": self.lookup_verified,
            "matched": self.matched,
            "checks": list(self.checks),
        }


def verify_paper_metadata(
    paper: PaperRecord,
    lookups: Sequence[MetadataLookup],
    min_consensus: int = 2,
) -> PaperMetadataVerdict:
    if not (_doi_of(paper) or _arxiv_of(paper)):
        return PaperMetadataVerdict(
            paper.paper_key, "skipped", lookup_verified="skipped"
        )
    checks: List[Dict[str, Any]] = []
    matched = 0
    for lookup in lookups:
        candidate = lookup.lookup(paper)
        if candidate is None:
            checks.append({"lookup": lookup.name, "ok": False, "reason": "no_data"})
            continue
        field_match = compare_metadata(paper, candidate)
        ok = field_match.matched
        matched += 1 if ok else 0
        entry: Dict[str, Any] = {
            "lookup": lookup.name,
            "ok": ok,
            "title": candidate.get("title"),
            "year": candidate.get("year"),
            "fields": field_match.to_dict(),
        }
        if not ok:
            similarity = title_similarity(
                paper.title, str(candidate.get("title") or "")
            )
            entry["title_similarity"] = similarity
            entry["reason"] = (
                "doi_mismatch"
                if similarity < DOI_TITLE_SIMILARITY_THRESHOLD
                else "field_mismatch"
            )
        checks.append(entry)
    if matched >= min_consensus:
        status = "verified"
    elif matched >= 1:
        status = "partial"
    else:
        status = "unverified"
    data_checks = [c for c in checks if c.get("reason") != "no_data"]
    if status == "verified":
        lookup_verified = "true"
    elif data_checks and all(
        c.get("reason") == "doi_mismatch" for c in data_checks
    ):
        lookup_verified = "false"
    else:
        lookup_verified = "unresolvable"
    return PaperMetadataVerdict(
        paper.paper_key,
        status,
        matched,
        checks,
        lookup_verified=lookup_verified,
    )


def verify_run_metadata(
    run: LiteratureRun,
    lookups: Optional[Sequence[MetadataLookup]] = None,
    min_consensus: int = 2,
    adapter_verifiers: Optional[Sequence[AdapterCitationVerifier]] = None,
) -> Dict[str, Any]:
    lookups = list(lookups) if lookups is not None else default_lookups_cached()
    papers = list_papers(run)
    verdicts = [
        verify_paper_metadata(paper, lookups, min_consensus)
        for paper in papers
    ]
    if adapter_verifiers:
        enrich_verdicts_with_adapter_urls(papers, verdicts, adapter_verifiers)
    lookup_verified_counts: Dict[str, int] = {}
    for verdict in verdicts:
        lookup_verified_counts[verdict.lookup_verified] = (
            lookup_verified_counts.get(verdict.lookup_verified, 0) + 1
        )
    report = {
        "min_consensus": min_consensus,
        "items": [verdict.to_dict() for verdict in verdicts],
        "verified": sum(1 for v in verdicts if v.status == "verified"),
        "partial": sum(1 for v in verdicts if v.status == "partial"),
        "unverified": sum(1 for v in verdicts if v.status == "unverified"),
        "skipped": sum(1 for v in verdicts if v.status == "skipped"),
        "lookup_verified": dict(sorted(lookup_verified_counts.items())),
    }
    write_json(run.run_dir / "metadata_verification.json", report)
    return report


def apply_evidence_support(
    claims: Sequence[Claim],
    evidence: Sequence[Any],
) -> List[Claim]:
    """Layer 3a：claim 的引用论文若没有任何 evidence，标记 flagged。"""
    evidence_keys = {record.paper_key for record in evidence}
    result: List[Claim] = []
    for claim in claims:
        if claim.verdict in (ClaimVerdict.UNRESOLVED, ClaimVerdict.UNSUPPORTED):
            result.append(claim)
            continue
        missing = [key for key in claim.citation_keys if key not in evidence_keys]
        if missing:
            result.append(
                Claim(
                    claim_id=claim.claim_id,
                    section=claim.section,
                    text=claim.text,
                    citation_keys=claim.citation_keys,
                    verdict=ClaimVerdict.FLAGGED,
                    notes=(
                        f"引用文献未抽取证据: {', '.join(missing)}；"
                        "语义支持待人工/LLM 核验"
                    ),
                    metadata_schema_ok=claim.metadata_schema_ok,
                )
            )
        else:
            result.append(claim)
    return result
