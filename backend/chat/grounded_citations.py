"""答案级引用接地校验（P2-4，2026-12-12）。

对标 hermes-agent ``grounded-citations``：确定性核对最终答案里的 URL
引用是否来自**本轮实际检索来源**（``sources_used`` 同源的
``r81_turn_sources``），并统计引用覆盖率（含 ``[unverified]`` 声明）。
零 LLM、零 IO、fail-safe —— 校验是增强信息，绝不阻塞对话主流程
（与 ``sources_extractor`` 同款降级铁律）。

报告条目形状（前端 ``CitationReportChip`` / ``client_meta.citation_report``）::

    {
      "coverage": 0.62,          # 含已登记 URL 或 [unverified] 的实质句占比
      "sentences": 13, "covered": 8,
      "registered_count": 5,     # 本轮检索来源（web）数
      "cited_count": 3,          # 答案里引用的已登记来源数（去重）
      "unknown_citations": ["https://…"],  # 未在本轮来源中（≤10）
      "unverified_count": 2,     # 标了 [unverified] 的句子数
      "over_cited": 0,           # 单句引用 >3 个 URL 的句子数
      "warnings": ["…"],
      "at": 1700000000000,       # Unix 毫秒
    }
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

#: 答案内 URL 引用去重后的上限。
MAX_CITED_URLS = 20
#: 未登记 URL 报出条数上限（防长答案刷屏）。
MAX_UNKNOWN_URLS = 10
#: 参与比对的来源条数上限（与 sources_extractor.SOURCES_CAP 对齐）。
MAX_REPORT_SOURCES = 50
#: 单句超过该引用数为「过度引用」告警。
OVER_CITED_THRESHOLD = 3

# 裸 http(s) URL（排除中英文常见句子标点与括号，避免把句读吞进 URL）。
_CITE_URL_RE = re.compile(
    r"https?://[^\s\"'<>()\[\]{}（）【】。，；！？、]+",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_UNVERIFIED_RE = re.compile(r"\[unverified\]", re.IGNORECASE)
# 中文句读/分号/换行必切；ASCII 句号仅在后面是空白或行尾时切（保护
# URL/版本号里的点）。
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])|\n|(?<=[.!?])(?=\s|$)")
_CJK_RE = re.compile(r"[一-鿿]")
# Markdown 链接：label + URL（URL 支持一层嵌套括号，如 A_(b)）。
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\(((?:[^()\s]|\([^()]*\))*)\)")
_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?，。；：！？]+$")
# URL 掩码哨兵：切句前把 URL 换成无句读占位，切完还原（避免把
# "https://a.example" 在 "a." 处切断）。
_SENTINEL_OPEN = ""
_SENTINEL_CLOSE = ""
_SENTINEL_RE = re.compile(_SENTINEL_OPEN + r"(\d+)" + _SENTINEL_CLOSE)

#: 追加到聊天 system prompt 的引用接地规则（配合 DONE 时的确定性校验）。
CITATION_GROUNDING_PROMPT = (
    "\n\n引用接地规则：\n"
    "- 当你的回答依赖 web_search / web_fetch / 浏览器等检索到的网页内容时，"
    "在相关句子末尾附来源链接（Markdown: [标题](URL)，URL 必须来自本轮工具结果）；\n"
    "- 仅来自你自身知识、推断或无来源支撑的陈述，在句末标注 [unverified]；\n"
    "- 不要编造 URL 或引用本轮未检索到的页面。"
)


def normalize_citation_url(url: Any) -> Optional[str]:
    """引用 URL 归一化：去 fragment / 尾斜杠（query 保留）；仅接受 http(s)。

    与 hermes ``normalize_url`` 同语义：``/page``、``/page/``、
    ``/page#sec`` 是同一来源；query string 通常选择不同内容，保留。
    """
    if not isinstance(url, str):
        return None
    candidate = url.strip()
    if "#" in candidate:
        candidate = candidate.split("#", 1)[0]
    if not candidate.lower().startswith(("http://", "https://")):
        return None
    stripped = candidate.rstrip("/")
    return stripped or candidate


def _strip_fenced(answer: str) -> str:
    """去掉围栏代码行（代码里的 URL 不算引用）。"""
    lines: List[str] = []
    in_fence = False
    for line in (answer or "").splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return "\n".join(lines)


def extract_citations(prose: str) -> List[str]:
    """抽取正文里的 URL 引用（保序去重，≤MAX_CITED_URLS）。

    Markdown 链接先抽（URL 允许一层嵌套括号），再扫裸 URL；逗号相连的
    多个 URL 按逗号拆开逐个归一。
    """
    text = prose or ""
    seen: Set[str] = set()
    out: List[str] = []

    def push(candidate: str) -> bool:
        url = normalize_citation_url(_TRAILING_PUNCT_RE.sub("", candidate.strip()))
        if url is None or url in seen:
            return len(out) >= MAX_CITED_URLS
        seen.add(url)
        out.append(url)
        return len(out) >= MAX_CITED_URLS

    link_spans: List[Tuple[int, int]] = []
    for link in _MD_LINK_RE.finditer(text):
        link_spans.append((link.start(), link.end()))
        if push(link.group(2)):
            return out
    for match in _CITE_URL_RE.finditer(text):
        # 链接内的裸 URL 已按完整形式抽取（含嵌套括号），跳过截断重复。
        if any(start <= match.start() < end for start, end in link_spans):
            continue
        raw = _TRAILING_PUNCT_RE.sub("", match.group(0))
        for piece in raw.split(","):
            if push(piece):
                return out
    return out


<<<<<<< HEAD
def _mask_urls(text: str) -> Tuple[str, List[str]]:  # noqa: UP006 - Py3.8 LTS
=======
def _mask_urls(text: str) -> tuple[str, List[str]]:
>>>>>>> origin/main
    """用哨兵替换 URL（供切句），返回 (masked, urls)。"""
    urls: List[str] = []

    def repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        # 尾随 ASCII 标点留在哨兵之后 —— 句号/逗号仍可切句，避免把两句
        # 并成一句导致 coverage 虚高。
        trimmed = _TRAILING_PUNCT_RE.sub("", raw)
        trailing = raw[len(trimmed):]
        index = len(urls)
        urls.append(trimmed)
        return f"{_SENTINEL_OPEN}{index}{_SENTINEL_CLOSE}{trailing}"

    return _CITE_URL_RE.sub(repl, text or ""), urls


def _unmask_urls(text: str, urls: List[str]) -> str:
    def repl(match: re.Match[str]) -> str:
        try:
            return urls[int(match.group(1))]
        except (ValueError, IndexError):
            return match.group(0)

    return _SENTINEL_RE.sub(repl, text)


def _split_sentences(prose: str) -> List[str]:
    """实质句切分：跳过标题/表格/空行；中文 ≥8 字或英文 ≥4 词才算一句。

    切分前先掩码 URL，避免 URL 内的 ``.`` 被当成句号把一句切碎。
    """
    masked, urls = _mask_urls(prose)
    out: List[str] = []
    for raw_line in masked.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("|"):
            continue
        if stripped.startswith(">"):
            stripped = stripped.lstrip("> ").strip()
        for part in _SENTENCE_SPLIT_RE.split(stripped):
            masked_sentence = part.strip()
            if not masked_sentence:
                continue
            sentence = _unmask_urls(masked_sentence, urls)
            # 带 URL 或显式 [unverified] 的句子一律算实质句（哪怕很短）。
            if _UNVERIFIED_RE.search(sentence) or _SENTINEL_RE.search(masked_sentence):
                out.append(sentence)
                continue
            if _CJK_RE.search(sentence):
                # 长度按掩码态计（哨兵占 1 字），避免长 URL 把短句抬过门槛。
                if len(_SENTINEL_RE.sub("x", masked_sentence)) >= 8:
                    out.append(sentence)
            elif len(sentence.split()) >= 4:
                out.append(sentence)
    return out


def verify_answer_citations(
    answer: Any,
    sources: Optional[Iterable[Any]],
    *,
    min_coverage: Optional[float] = None,
    now_ms: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """对最终答案做确定性引用接地校验；无 web 来源/空答案/异常 → None。

    Args:
        answer: 终稿正文（Markdown）。
        sources: 本轮检索来源（``r81_turn_sources`` 形状，只有 kind=web
            的条目参与 URL 比对）。
        min_coverage: 给定且覆盖率低于该值 → 追加 warning（不判错）。
        now_ms: 测试注入的报告时间戳（Unix 毫秒）。

    Returns:
        报告 dict（形状见模块 docstring）；fail-open 返回 None。
    """
    try:
        text = str(answer or "")
        if not text.strip():
            return None
        registered: List[str] = []
        seen_registered: Set[str] = set()
        for source in sources or ():
            if not isinstance(source, dict):
                continue
            if str(source.get("kind") or "") != "web":
                continue
            url = normalize_citation_url(source.get("url"))
            if url is None or url in seen_registered:
                continue
            seen_registered.add(url)
            registered.append(url)
            if len(registered) >= MAX_REPORT_SOURCES:
                break
        if not registered:
            return None

        prose = _strip_fenced(text)
        cited = extract_citations(prose)
        registered_set = set(registered)
        cited_registered = [url for url in cited if url in registered_set]
        unknown = [url for url in cited if url not in registered_set][:MAX_UNKNOWN_URLS]

        sentences = _split_sentences(prose)
        covered = 0
        unverified_count = 0
        over_cited = 0
        for sentence in sentences:
            sentence_urls = extract_citations(sentence)
            if _UNVERIFIED_RE.search(sentence):
                unverified_count += 1
            if _UNVERIFIED_RE.search(sentence) or any(
                url in registered_set for url in sentence_urls
            ):
                covered += 1
            if len(sentence_urls) > OVER_CITED_THRESHOLD:
                over_cited += 1

        total = len(sentences)
        coverage = (covered / total) if total else 0.0
        warnings: List[str] = []
        if unknown:
            warnings.append(
                f"答案引用了 {len(unknown)} 个本轮未检索的 URL"
                "（可能虚构，或来自用户输入/上下文）"
            )
        if min_coverage is not None and total and coverage < min_coverage:
            warnings.append(
                f"引用覆盖率 {coverage:.0%} 低于预期 {min_coverage:.0%}"
                f"（{covered}/{total} 句标注了来源或 [unverified]）"
            )
        if over_cited:
            warnings.append(f"{over_cited} 个句子引用了超过 {OVER_CITED_THRESHOLD} 个来源")

        return {
            "coverage": round(coverage, 3),
            "sentences": total,
            "covered": covered,
            "registered_count": len(registered),
            "cited_count": len(cited_registered),
            "unknown_citations": unknown,
            "unverified_count": unverified_count,
            "over_cited": over_cited,
            "warnings": warnings,
            "at": int(now_ms if now_ms is not None else time.time() * 1000),
        }
    except Exception:  # noqa: BLE001 — 校验增强绝不阻塞主流程
        return None


def build_citation_client_meta(
    answer: Any,
    sources: Optional[Iterable[Any]],
    scout_meta_json: Optional[str] = None,
<<<<<<< HEAD
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:  # noqa: UP006 - Py3.8 LTS
=======
) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
>>>>>>> origin/main
    """计算引用接地报告并合并 scout_facts client_meta（终稿行落库载荷）。

    Returns:
        ``(report, client_meta_json)``：无报告时 report=None、json 原样
        返回 ``scout_meta_json``（可能为 None）。fail-open：任何异常返回
        ``(None, scout_meta_json)``。
    """
    try:
        report = verify_answer_citations(answer, sources)
        if report is None:
            return None, scout_meta_json
        merged: Dict[str, Any] = {}
        if scout_meta_json:
            try:
                loaded = json.loads(scout_meta_json)
                if isinstance(loaded, dict):
                    merged.update(loaded)
            except (TypeError, ValueError):
                pass
        merged["citation_report"] = report
        return report, json.dumps(merged, ensure_ascii=False)
    except Exception:  # noqa: BLE001 — fail-open：原载荷透传
        return None, scout_meta_json
