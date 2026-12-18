"""事实侦察清单的结构化解析（2026-11-27）。

lite scout 的产出是 LLM 自由文本（"输出不超过 10 条关键事实，每条一句话并注明
来源"）。本模块把这段文本**保守地**解析成结构化事实清单，供前端「事实侦察」
区块展示与落库。

纪律：宁可不拆，也绝不丢信息或臆造 —— 任何无法确定的形态一律整行保留为一条
事实正文（来源留空），绝不因为"解析不出结构"而丢行。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from backend.orchestration.impact_brief import is_impact_brief_heading

#: 展示条数上限（scout 本身 ≤ 10 条，这里是防御性上限）
SCOUT_FACTS_MAX_ITEMS = 12

#: 单条事实正文的字符上限。取 4000 = 上游 ``SCOUT_FACTS_MAX_CHARS``（lite scout
#: 产出的原始文本在此处之前已整段截断到 4000 字符），因此生产路径**永不触发**
#: —— 单条事实无论多长都会完整保留。常量仅为其它调用方（传入任意 raw）兜底，
#: 保证不会产出无界载荷；触发时补省略号。
SCOUT_FACT_MAX_CHARS = 4000

#: 来源标注的字符上限 —— 超过则视为正文而非来源
SCOUT_SOURCE_MAX_CHARS = 120

#: 正文最小长度 —— 拆出来太短说明拆错了（例如"根据来源：X"里的"根据"）
SCOUT_MIN_BODY_CHARS = 6

#: client_meta JSON 的字节上限（与用户消息展示元数据同口径）
SCOUT_CLIENT_META_MAX_BYTES = 32768

# 行首 bullet 前缀：- * • ‣ ▪ / 1. 1) / ① / (1)
_BULLET_RE = re.compile(
    r"^\s*(?:[-*•‣▪]|\d+[.)]|[①-⑳]|[（(]\d+[)）])\s*"
)

# 行尾来源标注：
#   （来源：X） / (来源: X) / [来源: X] / 结尾的 "来源：X"
_SOURCE_TAIL_RE = re.compile(
    r"(?:[（(]\s*(?:来源|出处|出自)\s*[:：]\s*(?P<paren>[^）)]*)[）)]"
    r"|\[\s*(?:来源|出处|出自)\s*[:：]\s*(?P<bracket>[^\]]*)\]"
    r"|(?:来源|出处|出自)\s*[:：]\s*(?P<plain>[^。；;]{1,120})\s*$)"
)


def _strip_bullet(line: str) -> str:
    """剥掉行首 bullet 前缀（非 bullet 行原样返回）。"""
    stripped = _BULLET_RE.sub("", line, count=1)
    return stripped.strip()


def _split_source(line: str) -> Tuple[str, str]:
    """拆出行尾来源标注；拆不出或拆得可疑时整行保留为正文。

    Returns:
        ``(text, source)`` —— source 为空串表示未识别出来源。
    """
    match = _SOURCE_TAIL_RE.search(line)
    if not match:
        return line, ""

    source = ""
    for key in ("paren", "bracket", "plain"):
        value = match.groupdict().get(key)
        if value:
            source = value.strip()
            break
    if not source or len(source) > SCOUT_SOURCE_MAX_CHARS:
        return line, ""

    before = line[: match.start()].strip().rstrip("：:，,；;、 ")
    after = line[match.end() :].strip().lstrip("：:，,；;、 ")
    # 来源可在行尾（"正文（来源：X）"）也可在行首（"[来源: X] 正文"）；
    # 两侧都取不到像样的正文时说明拆错了 —— 保守地整行保留。
    if len(before) >= SCOUT_MIN_BODY_CHARS:
        body = before
    elif len(after) >= SCOUT_MIN_BODY_CHARS:
        body = after
    else:
        return line, ""
    return body, source


def _parse_all(raw: str) -> List[Dict[str, str]]:
    """解析全部事实行（不做条数上限）。"""
    if not raw:
        return []
    lines = [line.strip() for line in raw.splitlines()]
    lines = [line for line in lines if line]
    # 引导句（"以下是侦察到的事实："）不是事实 —— 仅当其后确有内容时跳过。
    if len(lines) > 1 and lines[0].endswith(("：", ":")):
        lines = lines[1:]

    facts: List[Dict[str, str]] = []
    for line in lines:
        text, source = _split_source(_strip_bullet(line))
        if not text:
            continue
        if len(text) > SCOUT_FACT_MAX_CHARS:
            text = text[:SCOUT_FACT_MAX_CHARS] + "…"
        facts.append({"text": text, "source": source})
    return facts


def parse_scout_facts(raw: str) -> List[Dict[str, str]]:
    """把侦察文本解析成结构化事实清单（最多 ``SCOUT_FACTS_MAX_ITEMS`` 条）。

    P1-4：优先结构化小节解析（``parse_structured_scout``），失败回退 bullet。
    """
    structured = parse_structured_scout(raw)
    if structured is not None:
        return structured["facts"]
    return _parse_all(raw)[:SCOUT_FACTS_MAX_ITEMS]


#: P1-4（2026-12-10）：lite scout 固定输出小节（与 research_router 的
#: SCOUT_STRUCTURED_OUTPUT_TEMPLATE 对齐）。
_STRUCTURED_SECTIONS = ("相关文件", "关键事实", "架构与结构", "建议起点")
#: facts 合并顺序：关键事实优先，便于 planner/前端先看结论。
_FACTS_SECTION_ORDER = ("关键事实", "相关文件", "架构与结构", "建议起点")
_SECTION_HEADER_RE = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<title>[^#\n]{0,40}?)\s*$")

#: 相关文件行：``路径:行号 — 说明``（也容忍无说明 / 冒号分隔）。
_FILE_ITEM_RE = re.compile(
    r"^(?P<path>[^\s—–]+(?::\d+(?:-\d+)?)?)\s*(?:[—–-]\s*(?P<desc>.+))?$"
)


def _split_file_item(text: str) -> Tuple[str, str]:
    """相关文件行 → (描述/正文, 路径来源)。"""
    match = _FILE_ITEM_RE.match(text.strip())
    if not match:
        return text, ""
    path = (match.group("path") or "").strip()
    desc = (match.group("desc") or "").strip()
    if not path:
        return text, ""
    if desc:
        return desc, path
    return text, path


def _normalize_section_title(raw: str) -> str:
    """小节标题规范化：去首尾空白与尾部冒号（``相关文件：`` → ``相关文件``）。"""
    return (raw or "").strip().strip("：:").strip()


#: P2-Y：影响简报小节由 ``impact_brief.parse_impact_brief`` 单独解析 ——
#: 本解析器把它当作独立边界小节跳过（不混入 facts/sections，防重复展示）。
#: 标题判定与 ``impact_brief`` 共用 ``is_impact_brief_heading``（容忍
#: ``影响简报（Impact Brief）`` 等括号变体，两边边界不分叉）。

#: 2026-12-18：负证据小节（UNKNOWN_NOT_CHECKED）—— 单独收集进 ``unchecked``，
#: 不进 ``facts``/``sections``（它不是正向事实，前端单独展示「未检查」子块）。
_UNCHECKED_TITLES = ("未检查", "未检查范围", "未覆盖")


def parse_structured_scout(raw: str) -> Optional[Dict[str, Any]]:
    """解析 lite scout 的结构化小节输出（P1-4）。

    仅**精确四个正向已知小节**（相关文件/关键事实/架构与结构/建议起点，容忍
    尾冒号）会切分小节；``未检查``（别名 未检查范围/未覆盖，负证据）单独收集
    进 ``unchecked``（不出现在 sections/facts）；``影响简报`` 小节（P2-Y）作为
    独立边界跳过（由 ``impact_brief.parse_impact_brief`` 单独解析），其内部更
    深标题一并跳过、同级/更高级的其它未知小节退出跳过后照常保留为内容（绝不
    丢行）；其它 ``#`` 开头的行按普通内容保留。每条 bullet 拆成 ``{text,
    source}``；相关文件行以路径为来源；同名小节合并。小节全空 → 返回 ``None``
    （调用方回退既有 bullet 解析）；但若检测到影响简报或未检查小节则返回空
    结构（避免回退把已识别内容重复混入 facts）。
    """
    if not raw or "#" not in raw:
        return None
    known = set(_STRUCTURED_SECTIONS)
    sections: List[Dict[str, Any]] = []
    unchecked_section: Optional[Dict[str, Any]] = None
    current: Optional[Dict[str, Any]] = None
    skipping = False
    skip_level = 0
    saw_impact_brief = False

    def _ensure(title: str) -> Dict[str, Any]:
        nonlocal current
        for section in sections:
            if section["title"] == title:
                current = section
                return section
        current = {"title": title, "items": []}
        sections.append(current)
        return current

    def _ensure_unchecked() -> Dict[str, Any]:
        nonlocal current, unchecked_section
        if unchecked_section is None:
            unchecked_section = {"title": "未检查", "items": []}
        current = unchecked_section
        return unchecked_section

    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        header = _SECTION_HEADER_RE.match(line)
        if header:
            title = _normalize_section_title(header.group("title") or "")
            level = len(header.group("hashes") or "")
            if title in known:
                skipping = False
                _ensure(title)
                continue
            if is_impact_brief_heading(title):
                skipping = True
                skip_level = level
                saw_impact_brief = True
                current = None
                continue
            if skipping:
                if level > skip_level:
                    # 影响简报内部子标题（含「未检查」等同名子标题）：仍属简报块，跳过。
                    continue
                # 同级/更高级的其它未知小节：退出跳过并按原逻辑保留为内容。
                skipping = False
            if title in _UNCHECKED_TITLES:
                _ensure_unchecked()
                continue
            # 未知 # 行（issue 引用 / 子标题 / 注释）→ 按内容保留，不当小节切开。
        if skipping:
            continue
        if current is None:
            # 小节前内容：按「关键事实」处理（保守保留）。
            _ensure("关键事实")
        if stripped.startswith("#"):
            # 未知标题/子标题行原样进入当前小节（不做 bullet/文件解析）。
            current["items"].append({"text": stripped, "source": ""})
            continue
        text = _strip_bullet(stripped)
        if not text:
            continue
        fact_text, source = _split_source(text)
        if current["title"] == "相关文件" and not source:
            fact_text, source = _split_file_item(fact_text)
        if len(fact_text) > SCOUT_FACT_MAX_CHARS:
            fact_text = fact_text[:SCOUT_FACT_MAX_CHARS] + "…"
        current["items"].append({"text": fact_text, "source": source})

    sections = [section for section in sections if section["items"]]
    unchecked: List[Dict[str, str]] = []
    if unchecked_section is not None:
        seen_unchecked: set = set()
        for item in unchecked_section["items"]:
            key = (item["text"], item["source"])
            if key in seen_unchecked:
                continue
            seen_unchecked.add(key)
            unchecked.append(item)
        unchecked = unchecked[:SCOUT_FACTS_MAX_ITEMS]
    if not sections:
        # 检测到已识别的负向/边界小节（即使无条目，如空的 `## 未检查` 标题）
        # 也返回空结构 —— 避免回退 bullet 解析把标题行泄漏成正向事实。
        if saw_impact_brief or unchecked_section is not None:
            result: Dict[str, Any] = {
                "sections": [],
                "facts": [],
                "truncated": False,
            }
            if unchecked:
                result["unchecked"] = unchecked
            return result
        return None
    # 合并 facts：关键事实 → 相关文件 → 架构与结构 → 建议起点；未知节追加在后。
    ordered: List[Dict[str, Any]] = []
    for title in _FACTS_SECTION_ORDER:
        ordered.extend(s for s in sections if s["title"] == title)
    ordered.extend(s for s in sections if s["title"] not in _FACTS_SECTION_ORDER)
    all_facts: List[Dict[str, str]] = []
    seen: set = set()
    for section in ordered:
        for item in section["items"]:
            key = (item["text"], item["source"])
            if key in seen:
                continue
            seen.add(key)
            all_facts.append(item)
    facts = all_facts[:SCOUT_FACTS_MAX_ITEMS]
    result = {
        "sections": sections,
        "facts": facts,
        "truncated": len(all_facts) > len(facts),
    }
    if unchecked:
        result["unchecked"] = unchecked
    return result


def to_detail(raw: str) -> Dict[str, Any]:
    """生成 plan_progress.detail 载荷（事实清单 + 条数 + 是否截断 + 小节）。

    2026-12-18：结构化输出含「未检查」负证据小节时附 ``unchecked``（单独字段，
    不混入 facts/sections）。
    """
    structured = parse_structured_scout(raw)
    if structured is not None:
        detail: Dict[str, Any] = {
            "facts": structured["facts"],
            "fact_count": len(structured["facts"]),
            "truncated": structured["truncated"],
            "sections": structured["sections"],
        }
        if structured.get("unchecked"):
            detail["unchecked"] = structured["unchecked"]
        return detail
    all_facts = _parse_all(raw)
    facts = all_facts[:SCOUT_FACTS_MAX_ITEMS]
    return {
        "facts": facts,
        "fact_count": len(facts),
        "truncated": len(all_facts) > len(facts),
    }


def build_client_meta_json(detail: Optional[Dict[str, Any]]) -> Optional[str]:
    """把事实清单 detail 序列化成 messages.client_meta 的 JSON 载荷。

    只用于会话气泡回显，不参与 LLM 上下文。序列化失败或超限时返回
    ``None`` —— 只丢展示元数据，不影响消息本身落库。
    """
    if not detail:
        return None
    facts = detail.get("facts")
    has_facts = isinstance(facts, list) and len(facts) > 0
    # P2-Y：仅影响简报 / 种子的 code 侦察 detail 也可落 client_meta。
    # 2026-12-18：仅未检查（负证据）的 detail 同样可落库。
    if (
        not has_facts
        and not detail.get("impact_brief")
        and not detail.get("impact_seed")
        and not detail.get("unchecked")
    ):
        return None
    try:
        payload = json.dumps({"scout_facts": detail}, ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    if len(payload.encode("utf-8")) > SCOUT_CLIENT_META_MAX_BYTES:
        return None
    return payload


__all__ = [
    "SCOUT_CLIENT_META_MAX_BYTES",
    "SCOUT_FACTS_MAX_ITEMS",
    "SCOUT_FACT_MAX_CHARS",
    "SCOUT_SOURCE_MAX_CHARS",
    "build_client_meta_json",
    "parse_scout_facts",
    "parse_structured_scout",
    "to_detail",
]
