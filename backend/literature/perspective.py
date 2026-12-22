# ruff: noqa: UP006, UP007, UP035, UP045
"""STORM 视角引导提问（P2-3，对标 ``knowledge_storm`` 的 persona_generator /
knowledge_curation 压缩对话 / 未用证据出题）。

三个确定性积木（不另起系统，只作 deep_research 检索规划的可选增强）：

- ``parse_personas`` / ``build_persona_prompt``：从主题生成多视角 persona
  （LLM 宽容解析：JSON 数组 / ``{"personas": [...]}`` / 行列表）；
- ``compress_dialogue_history``：STORM 式历史压缩——**近 recent 轮保留全文**
  （去 ``[n]`` 引用），**更早轮只留问题**，总词数上限 ``max_words``（默认
  2500，CJK 逐字 + 非 CJK 按空白分词，保留换行）；
- ``unused_evidence_questions``：从检索结果中挑**未被已写正文引用**的条目，
  按与 focus 的词重叠打分，产出待答疑问题；
- ``build_persona_queries``：为每个 persona 生成视角化检索查询（LLM 宽容
  解析；失败回落 ``"<persona>: <topic>"``）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Sequence, Tuple

MAX_PERSONAS = 3
MAX_PERSONA_CHARS = 120
DEFAULT_RECENT_TURNS = 4
DEFAULT_MAX_WORDS = 2500
MAX_PERSONA_QUERIES = 8

_FENCE_PREFIX_RE = re.compile(r"^```\s*(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```\s*$")
_CITE_RE = re.compile(r"\[\d+(?:[,\s–-]+\d+)*\]")
_CJK_RE = re.compile(r"[一-鿿]")
_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s*")
_TOKEN_RE = re.compile(r"[0-9a-zA-Z一-鿿]+")


def _strip_json_fence(text: str) -> str:
    stripped = (text or "").strip()
    stripped = _FENCE_PREFIX_RE.sub("", stripped)
    stripped = _FENCE_SUFFIX_RE.sub("", stripped)
    return stripped.strip()


def count_words(text: str) -> int:
    """CJK 逐字 + 非 CJK 按空白分词。"""
    content = text or ""
    cjk = len(_CJK_RE.findall(content))
    rest = _CJK_RE.sub(" ", content)
    return cjk + len([token for token in rest.split() if token])


def _limit_words_preserve_newline(text: str, max_words: int) -> str:
    """按词数截断并保留换行（STORM limit_word_count_preserve_newline 式）。"""
    if max_words <= 0 or count_words(text) <= max_words:
        return text
    out: List[str] = []
    budget = max_words
    for line in text.splitlines():
        words = count_words(line)
        if words <= budget:
            out.append(line)
            budget -= words
            continue
        # 该行超预算：按字符二分找最大前缀（保留行内词边界）。
        lo, hi = 0, len(line)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if count_words(line[:mid]) <= budget:
                lo = mid
            else:
                hi = mid - 1
        cut = line[:lo].strip()
        if cut:
            out.append(cut)
        break
    return "\n".join(out).strip() or "N/A"


def build_persona_prompt(topic: str) -> List[Dict[str, str]]:
    """生成多视角 persona 的 messages（写作者自问「谁会读/评这个主题」）。"""
    system = (
        "你是资深研究编辑。为给定研究主题识别 3 个不同的专家/利益相关者视角，"
        "用于引导文献检索。只输出 JSON 数组（每个元素是一句 persona 描述，"
        "≤40 字，如：「关注可复现性的实证方法学者」）。"
    )
    user = f"研究主题：{topic}\n\n输出 JSON 数组："
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def parse_personas(raw: str, max_personas: int = MAX_PERSONAS) -> Tuple[str, ...]:
    """宽容解析 persona 输出：JSON 数组 / ``{"personas": [...]}`` / 行列表。"""
    text = _strip_json_fence(raw)
    items: List[Any] = []
    parsed_ok = False
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        data = None
    if isinstance(data, list):
        items = data
        parsed_ok = True
    elif isinstance(data, dict) and isinstance(data.get("personas"), list):
        items = data["personas"]
        parsed_ok = True
    if not parsed_ok:
        items = [
            _BULLET_RE.sub("", line)
            for line in text.splitlines()
            if line.strip()
        ]
    out: List[str] = []
    seen = set()
    for item in items:
        persona = str(item or "").strip()
        if not persona:
            continue
        persona = persona[:MAX_PERSONA_CHARS]
        if persona in seen:
            continue
        seen.add(persona)
        out.append(persona)
        if len(out) >= max_personas:
            break
    return tuple(out)


def _turn_parts(turn: Any) -> Tuple[str, str]:
    """turn 支持 dict（user/question + agent/answer）或二元 tuple/list。"""
    if isinstance(turn, dict):
        question = str(
            turn.get("user") or turn.get("question") or ""
        ).strip()
        answer = str(turn.get("agent") or turn.get("answer") or "").strip()
        return question, answer
    if isinstance(turn, (tuple, list)) and len(turn) >= 2:  # noqa: UP038
        return str(turn[0] or "").strip(), str(turn[1] or "").strip()
    return str(turn or "").strip(), ""


def compress_dialogue_history(
    turns: Sequence[Any],
    *,
    recent: int = DEFAULT_RECENT_TURNS,
    max_words: int = DEFAULT_MAX_WORDS,
) -> str:
    """STORM 式对话历史压缩：近 recent 轮全文，更早轮只留问题。

    近期回答先剥 ``[n]`` 引用标记；总词数上限 max_words（保换行截断）。
    """
    items = list(turns or ())
    if not items:
        return "N/A"
    recent = max(int(recent), 0)
    lines: List[str] = []
    if recent > 0:
        older = items[:-recent]
        recent_items = items[-recent:]
    else:
        older = items
        recent_items = []
    for turn in older:
        question, _answer = _turn_parts(turn)
        lines.append(
            f"You: {question}\nExpert: Omit the answer here due to space limit."
        )
    for turn in recent_items:
        question, answer = _turn_parts(turn)
        answer = _CITE_RE.sub("", answer)
        lines.append(f"You: {question}\nExpert: {answer}")
    text = "\n".join(lines).strip() or "N/A"
    return _limit_words_preserve_newline(text, max_words)


def _tokens(text: str) -> set:
    return {tok.lower() for tok in _TOKEN_RE.findall(text or "")}


def _result_fields(result: Any) -> Tuple[str, str, str]:
    if isinstance(result, dict):
        url = str(result.get("url") or "").strip()
        title = str(result.get("title") or "").strip()
        snippet = str(result.get("snippet") or "").strip()
        return url, title, snippet
    url = str(getattr(result, "url", "") or "").strip()
    title = str(getattr(result, "title", "") or "").strip()
    snippet = str(getattr(result, "snippet", "") or "").strip()
    return url, title, snippet


def unused_evidence_questions(
    used_urls: Sequence[str],
    results: Sequence[Any],
    *,
    focus: str = "",
    limit: int = 3,
) -> List[Dict[str, str]]:
    """从检索结果中挑未被引用的条目，按与 focus 的词重叠打分出题。"""
    used = {str(url or "").strip() for url in (used_urls or ())}
    focus_tokens = _tokens(focus)
    scored: List[Tuple[int, int, str, str, str]] = []
    for index, result in enumerate(results or ()):
        url, title, snippet = _result_fields(result)
        if not url or url in used:
            continue
        body = f"{title} {snippet}"
        score = len(_tokens(body) & focus_tokens) if focus_tokens else 0
        scored.append((score, -index, url, title, snippet))
    scored.sort(reverse=True)
    out: List[Dict[str, str]] = []
    for score, _neg_index, url, title, snippet in scored[: max(int(limit), 0)]:
        subject = title or url
        if focus.strip():
            question = f"「{subject}」中有哪些与「{focus.strip()}」直接相关的证据？"
        else:
            question = f"「{subject}」提供了哪些可引用的要点？"
        out.append(
            {
                "url": url,
                "title": title,
                "snippet": snippet[:200],
                "question": question,
                "score": str(score),
            }
        )
    return out


_PERSONA_QUERY_SYSTEM = (
    "你是研究助手。为每个 persona 生成 1–2 条针对性文献/网页检索查询，"
    "总数不超过 8 条。只输出 JSON 数组（字符串元素）。"
)


def parse_query_list(raw: str, fallback: Sequence[str] = ()) -> Tuple[str, ...]:
    """解析查询列表（宽容：JSON 数组 / 行列表）；全失败 → fallback。"""
    text = _strip_json_fence(raw)
    items: List[Any] = []
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        data = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("queries"), list):
        items = data["queries"]
    else:
        lines = [
            _BULLET_RE.sub("", line)
            for line in text.splitlines()
            if line.strip()
        ]
        # 行列表宽容仅当看起来像列表（≥2 行）；单行散文判为解析失败。
        items = lines if len(lines) >= 2 else []
    out: List[str] = []
    seen = set()
    for item in items:
        query = str(item or "").strip()
        if not query or query in seen:
            continue
        seen.add(query)
        out.append(query)
        if len(out) >= MAX_PERSONA_QUERIES:
            break
    if not out:
        out = [str(q) for q in fallback if str(q).strip()]
    return tuple(out)


async def build_persona_queries(
    topic: str,
    personas: Sequence[str],
    llm_call: Callable[..., Any],
) -> Tuple[str, ...]:
    """为每个 persona 生成视角化查询；LLM 失败回落 ``"<persona> <topic>"``。"""
    personas = [str(p).strip() for p in (personas or ()) if str(p).strip()]
    if not personas:
        return ()
    fallback = [f"{persona} {topic}" for persona in personas]
    user = (
        f"研究主题：{topic}\n\n"
        "视角（personas）：\n"
        + "\n".join(f"- {persona}" for persona in personas)
        + "\n\n输出 JSON 数组："
    )
    messages = [
        {"role": "system", "content": _PERSONA_QUERY_SYSTEM},
        {"role": "user", "content": user},
    ]
    try:
        raw = await llm_call(messages, temperature=0.7)
    except Exception:  # noqa: BLE001 — 视角增强失败不得阻塞检索
        return tuple(fallback)
    return parse_query_list(str(raw or ""), fallback=fallback)


__all__ = [
    "DEFAULT_MAX_WORDS",
    "DEFAULT_RECENT_TURNS",
    "MAX_PERSONAS",
    "MAX_PERSONA_QUERIES",
    "build_persona_prompt",
    "build_persona_queries",
    "compress_dialogue_history",
    "count_words",
    "parse_personas",
    "parse_query_list",
    "unused_evidence_questions",
]
