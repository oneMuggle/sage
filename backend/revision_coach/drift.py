"""修订防漂移：断言强度梯子 + 数字/引用 token 守恒 + 处置账本（确定性，无 LLM）。

对标 ARS 的 claim-strength ladder / revision token conservation / drift
disposition（v3.8）。修订不该**静默**改变断言强度、数字或引用——削弱与增强
都算漂移；发现漂移后需逐条处置（restore / authorize_with_reason / pause）。

- :func:`detect_claim_strength_drift`：句对齐（difflib）比较断言强度梯级 /
  模糊限制（hedge）/ caveat；
- :func:`check_token_conservation`：数值 token 与 ``[cite:key]`` 的多重集增删；
- :func:`assess_revision_drift`：汇总 findings + token 守恒 + 处置状态
  （``clean`` / ``pending`` / ``disposed``）。

全部纯函数，不修改入参；typing 保持 Py3.8 原生形态。
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: 断言强度梯级：0 最弱 → 5 最强（命中多处取最高级）。
#: 对标 ARS ladder：is consistent with / may suggest < is associated with /
#: relates to < predicts < contributes to < affects / influences / leads to
#: < causes / determines / demonstrates / proves。
STRENGTH_LADDER: Tuple[Tuple[int, Tuple[str, ...]], ...] = (
    (
        0,
        (
            "may suggest",
            "might suggest",
            "could suggest",
            "is consistent with",
            "are consistent with",
            "可能表明",
            "可能说明",
            "可能提示",
            "与…一致",
            "与...一致",
        ),
    ),
    (
        1,
        (
            "is associated with",
            "are associated with",
            "relates to",
            "related to",
            "correlates with",
            "correlated with",
            "is linked to",
            "相关",
            "关联",
        ),
    ),
    (2, ("predicts", "predict", "is predictive of", "预测")),
    (3, ("contributes to", "contribute to", "贡献于", "促进")),
    (
        4,
        (
            "affects",
            "affect",
            "influences",
            "influence",
            "leads to",
            "lead to",
            "causes",
            "cause",
            "影响",
            "导致",
            "引起",
        ),
    ),
    (
        5,
        (
            "determines",
            "determine",
            "demonstrates",
            "demonstrate",
            "proves",
            "prove",
            "证明",
            "决定",
        ),
    ),
)

#: 模糊限制词（hedge）：出现→语气偏弱。
HEDGES: Tuple[str, ...] = (
    "may",
    "might",
    "could",
    "possibly",
    "potentially",
    "likely",
    "appears to",
    "seems to",
    "可能",
    "或许",
    "也许",
    "似乎",
)

#: caveat 标记（词表参考；实际匹配用下方正则，防「不过滤/不但」等误报）。
CAVEATS: Tuple[str, ...] = (
    "however",
    "although",
    "limitation",
    "caveat",
    "not necessarily",
    "但",
    "然而",
    "不过",
    "局限",
    "并非",
    "尚未",
    "需要注意",
)

#: caveat 匹配正则：英文按字母边界；中文「但/不过」加负向断言防误报。
CAVEAT_REGEXES: Tuple[str, ...] = (
    r"\bhowever\b",
    r"\balthough\b",
    r"\blimitation\b",
    r"\bcaveat\b",
    r"\bnot necessarily\b",
    r"(?<![不非])但",
    r"然而",
    r"不过(?=[，,；;。.!?\s]|$)",
    r"局限",
    r"并非",
    r"尚未",
    r"需要注意",
)

#: 漂移类型。
DRIFT_KINDS: Tuple[str, ...] = (
    "strengthened",
    "weakened",
    "hedge_lost",
    "hedge_added",
    "caveat_removed",
)

#: token 变化确认用的处置 kind（数字/引用变化不是 finding，靠该 kind 的处置记录确认）。
TOKEN_CHANGE_KIND = "token_change"

#: 处置动作。
DRIFT_ACTIONS: Tuple[str, ...] = ("restore", "authorize_with_reason", "pause")

#: 句对齐最低相似度（低于则视为整段重写，不比较）。
PAIR_SIMILARITY_THRESHOLD = 0.35

#: 无显式强度短语（-1）时的中性比较基线（介于 may-suggest(0) 与 associated-with(1) 之间）。
_NEUTRAL_TIER = 1

#: 英文缩写（切句豁免，与 fact_check._split_sentences 同口径）。
_ABBREVIATIONS = (
    "e.g.",
    "i.e.",
    "et al.",
    "vs.",
    "fig.",
    "figs.",
    "no.",
    "nos.",
    "dr.",
    "prof.",
    "eq.",
    "ref.",
    "refs.",
    "approx.",
    "u.s.",
    "u.k.",
)

#: 月份名（「May」与 hedge "may" 冲突）——检测 hedge/caveat 前先剥离。
#: 大小写敏感：只剥离首字母大写的月份（"In May 2024"），不误删小写情态词 "may"。
_MONTH_RE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\b"
)

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")
_CITE_RE = re.compile(r"\[cite:([A-Za-z0-9_-]+)\]")
_WS_RE = re.compile(r"\s+")


def _compile_phrase(phrase: str) -> re.Pattern:
    """英文短语按字母边界匹配（避免 improved 命中 prove，且 CJK 邻接也能命中）；
    CJK 短语按子串匹配。"""
    if all(ord(char) < 128 for char in phrase):
        body = r"\s+".join(re.escape(part) for part in phrase.split(" "))
        return re.compile(r"(?<![A-Za-z])" + body + r"(?![A-Za-z])", re.IGNORECASE)
    return re.compile(re.escape(phrase), re.IGNORECASE)


_TIER_PATTERNS: Tuple[Tuple[int, Tuple[Tuple[str, re.Pattern], ...]], ...] = tuple(
    (tier, tuple((phrase, _compile_phrase(phrase)) for phrase in phrases))
    for tier, phrases in STRENGTH_LADDER
)
_HEDGE_PATTERNS = tuple(_compile_phrase(word) for word in HEDGES)
_CAVEAT_PATTERNS = tuple(
    re.compile(regex, re.IGNORECASE) for regex in CAVEAT_REGEXES
)


@dataclass(frozen=True)
class DriftFinding:
    """单条漂移发现。``old_strength``/``new_strength`` 为梯级（-1 = 无梯级短语）。"""

    kind: str
    old_text: str
    new_text: str
    old_strength: int = -1
    new_strength: int = -1
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "old_text": self.old_text,
            "new_text": self.new_text,
            "old_strength": self.old_strength,
            "new_strength": self.new_strength,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class DriftDisposition:
    """漂移处置记录（按 ``kind`` + 归一 ``old_text`` 匹配 finding）。"""

    kind: str
    old_text: str
    action: str
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "old_text": self.old_text,
            "action": self.action,
            "reason": self.reason,
        }


def _normalize(text: str) -> str:
    return _WS_RE.sub(" ", (text or "").strip())


def _split_line(line: str) -> List[str]:
    """单行切句：CJK 句末标点直接切；ASCII 句末标点后须空白且不在缩写内。"""
    parts: List[str] = []
    buffer: List[str] = []
    for index, char in enumerate(line):
        buffer.append(char)
        if char in "。！？；":
            parts.append("".join(buffer))
            buffer = []
            continue
        if char not in ".!?":
            continue
        next_char = line[index + 1] if index + 1 < len(line) else ""
        if next_char and not next_char.isspace():
            continue
        so_far = "".join(buffer)
        lowered = so_far.rstrip().lower()
        if any(lowered.endswith(abbreviation) for abbreviation in _ABBREVIATIONS):
            continue
        parts.append(so_far)
        buffer = []
    tail = "".join(buffer)
    if tail.strip():
        parts.append(tail)
    return parts


def split_sentences(text: str) -> List[str]:
    """按行 + 句末标点切句（缩写豁免；ASCII 句点后须有空白，避免切小数/URL）。"""
    sentences: List[str] = []
    for raw_line in (text or "").splitlines():
        line = _normalize(raw_line)
        if not line:
            continue
        for part in _split_line(line):
            sentence = _normalize(part)
            if sentence:
                sentences.append(sentence)
    return sentences


def sentence_strength(sentence: str) -> Tuple[int, Tuple[str, ...]]:
    """句子命中的最高强度梯级与短语（无命中返回 -1）。"""
    text = sentence or ""
    best = -1
    matched: List[str] = []
    for tier, phrase_patterns in _TIER_PATTERNS:
        hits = [phrase for phrase, pattern in phrase_patterns if pattern.search(text)]
        if not hits:
            continue
        if tier > best:
            best = tier
            matched = list(hits)
        elif tier == best:
            matched.extend(hits)
    return best, tuple(matched)


def _has_any(sentence: str, patterns: Sequence[re.Pattern]) -> bool:
    text = sentence or ""
    return any(pattern.search(text) for pattern in patterns)


def _strip_months(sentence: str) -> str:
    """剥离月份名（「May」等与 hedge 冲突），仅用于 hedge/caveat 检测前预处理。"""
    return _MONTH_RE.sub(" ", sentence or "")


def _effective_tier(strength: int) -> int:
    """无显式强度短语（-1）按中性基线参与比较（plain → proves 可判 strengthened）。"""
    return _NEUTRAL_TIER if strength < 0 else strength


def _strength_label(strength: int) -> str:
    return "无" if strength < 0 else str(strength)


def _pair_sentences(
    old_sentences: Sequence[str], new_sentences: Sequence[str]
) -> List[Tuple[int, int]]:
    """difflib 句对齐：replace 块内按相似度贪心配对（1:1 直接用）。"""
    matcher = difflib.SequenceMatcher(None, old_sentences, new_sentences)
    pairs: List[Tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "replace":
            continue
        old_block = list(range(i1, i2))
        new_block = list(range(j1, j2))
        if len(old_block) == 1 and len(new_block) == 1:
            pairs.append((old_block[0], new_block[0]))
            continue
        used: set = set()
        for j in new_block:
            best_i = -1
            best_ratio = PAIR_SIMILARITY_THRESHOLD
            for i in old_block:
                if i in used:
                    continue
                ratio = difflib.SequenceMatcher(
                    None, old_sentences[i], new_sentences[j]
                ).ratio()
                if ratio >= best_ratio:
                    best_ratio = ratio
                    best_i = i
            if best_i >= 0:
                used.add(best_i)
                pairs.append((best_i, j))
    return pairs


def _classify_pair(old_sentence: str, new_sentence: str) -> Optional[DriftFinding]:
    """比较一对对齐句，按优先级产至多一条漂移发现。

    强度比较把「无显式强度短语（-1）」按中性基线 1 处理：plain → proves 判
    strengthened，proves → plain 判 weakened；-1 与关联类（1）互转不算漂移。
    """
    old_strength, old_hits = sentence_strength(old_sentence)
    new_strength, new_hits = sentence_strength(new_sentence)
    old_tier = _effective_tier(old_strength)
    new_tier = _effective_tier(new_strength)

    if new_tier > old_tier:
        return DriftFinding(
            kind="strengthened",
            old_text=old_sentence,
            new_text=new_sentence,
            old_strength=old_strength,
            new_strength=new_strength,
            detail="断言强度上调: {} → {}（{} ⇒ {}）".format(
                _strength_label(old_strength),
                _strength_label(new_strength),
                "/".join(old_hits) or "无",
                "/".join(new_hits) or "无",
            ),
        )
    if new_tier < old_tier:
        return DriftFinding(
            kind="weakened",
            old_text=old_sentence,
            new_text=new_sentence,
            old_strength=old_strength,
            new_strength=new_strength,
            detail="断言强度下调: {} → {}（{} ⇒ {}）".format(
                _strength_label(old_strength),
                _strength_label(new_strength),
                "/".join(old_hits) or "无",
                "/".join(new_hits) or "无",
            ),
        )

    old_hedge_text = _strip_months(old_sentence)
    new_hedge_text = _strip_months(new_sentence)
    old_hedge = _has_any(old_hedge_text, _HEDGE_PATTERNS)
    new_hedge = _has_any(new_hedge_text, _HEDGE_PATTERNS)
    if old_hedge and not new_hedge:
        return DriftFinding(
            kind="hedge_lost",
            old_text=old_sentence,
            new_text=new_sentence,
            old_strength=old_strength,
            new_strength=new_strength,
            detail="模糊限制（hedge）丢失",
        )
    if not old_hedge and new_hedge:
        return DriftFinding(
            kind="hedge_added",
            old_text=old_sentence,
            new_text=new_sentence,
            old_strength=old_strength,
            new_strength=new_strength,
            detail="新增模糊限制（hedge）",
        )

    old_caveat = _has_any(old_hedge_text, _CAVEAT_PATTERNS)
    new_caveat = _has_any(new_hedge_text, _CAVEAT_PATTERNS)
    if old_caveat and not new_caveat:
        return DriftFinding(
            kind="caveat_removed",
            old_text=old_sentence,
            new_text=new_sentence,
            old_strength=old_strength,
            new_strength=new_strength,
            detail="限定语（caveat）被删除",
        )
    return None


def detect_claim_strength_drift(old_draft: str, new_draft: str) -> List[DriftFinding]:
    """比较两版稿件的断言强度漂移（纯函数，双向：增强与削弱都算漂移）。"""
    old_sentences = split_sentences(old_draft)
    new_sentences = split_sentences(new_draft)
    if not old_sentences or not new_sentences:
        return []
    findings: List[DriftFinding] = []
    for old_index, new_index in _pair_sentences(old_sentences, new_sentences):
        finding = _classify_pair(old_sentences[old_index], new_sentences[new_index])
        if finding is not None:
            findings.append(finding)
    return findings


def _multiset_diff(
    old_items: Sequence[str], new_items: Sequence[str]
) -> Dict[str, List[str]]:
    old_counter = Counter(old_items)
    new_counter = Counter(new_items)
    added = sorted((new_counter - old_counter).elements())
    removed = sorted((old_counter - new_counter).elements())
    return {"added": added, "removed": removed}


def check_token_conservation(old_draft: str, new_draft: str) -> Dict[str, Any]:
    """数值 token 与 ``[cite:key]`` 的多重集守恒检查（修订不该静默改数字/删引用）。"""
    # 先剥离 [cite:...] 标记，避免引用 key 里的数字（如 p2）混入数值 token
    old_plain = _CITE_RE.sub(" ", old_draft or "")
    new_plain = _CITE_RE.sub(" ", new_draft or "")
    old_numbers = _NUMBER_RE.findall(old_plain)
    new_numbers = _NUMBER_RE.findall(new_plain)
    old_cites = _CITE_RE.findall(old_draft or "")
    new_cites = _CITE_RE.findall(new_draft or "")
    numbers = _multiset_diff(old_numbers, new_numbers)
    citations = _multiset_diff(old_cites, new_cites)
    ok = not any(numbers[key] or citations[key] for key in ("added", "removed"))
    return {"ok": ok, "numbers": numbers, "citations": citations}


def _disposition_for(
    finding: DriftFinding, dispositions: Sequence[DriftDisposition]
) -> Optional[DriftDisposition]:
    for disposition in dispositions:
        if disposition.kind == finding.kind and _normalize(
            disposition.old_text
        ) == _normalize(finding.old_text):
            return disposition
    return None


def assess_revision_drift(
    old_draft: str,
    new_draft: str,
    dispositions: Sequence[DriftDisposition] = (),
) -> Dict[str, Any]:
    """汇总漂移发现 + token 守恒 + 处置状态。

    - ``restore`` / 带非空理由的 ``authorize_with_reason`` → 已处置；
    - ``pause`` 或缺理由 → 留在待处置；
    - 数字/引用 token 发生变化也算漂移：需 ``kind="token_change"`` 的处置确认
      （restore / 带理由 authorize_with_reason）才清除 ``token_pending``；
    - ``status``：无漂移 ``clean`` / 有未处置 ``pending`` / 全部已处置 ``disposed``。
    """
    findings = detect_claim_strength_drift(old_draft, new_draft)
    tokens = check_token_conservation(old_draft, new_draft)
    pending: List[DriftFinding] = []
    resolved_rows: List[Dict[str, Any]] = []
    for finding in findings:
        disposition = _disposition_for(finding, dispositions)
        resolved = disposition is not None and (
            disposition.action == "restore"
            or (
                disposition.action == "authorize_with_reason"
                and bool(disposition.reason.strip())
            )
        )
        if resolved and disposition is not None:
            resolved_rows.append(
                {"finding": finding.to_dict(), "disposition": disposition.to_dict()}
            )
        else:
            # 无处置 / pause / 缺理由的 authorize / 未知动作 → 未处置（不静默放行）
            pending.append(finding)

    token_changed = not tokens["ok"]
    token_acknowledged = any(
        disposition.kind == TOKEN_CHANGE_KIND
        and (
            disposition.action == "restore"
            or (
                disposition.action == "authorize_with_reason"
                and bool(disposition.reason.strip())
            )
        )
        for disposition in dispositions
    )
    token_pending = token_changed and not token_acknowledged

    if not findings and not token_changed:
        status = "clean"
    elif pending or token_pending:
        status = "pending"
    else:
        status = "disposed"
    return {
        "status": status,
        "findings": [finding.to_dict() for finding in findings],
        "pending": [finding.to_dict() for finding in pending],
        "pending_count": len(pending),
        "resolved": resolved_rows,
        "token_conservation": tokens,
        "token_pending": token_pending,
    }


__all__ = [
    "CAVEATS",
    "CAVEAT_REGEXES",
    "DRIFT_ACTIONS",
    "DRIFT_KINDS",
    "HEDGES",
    "PAIR_SIMILARITY_THRESHOLD",
    "STRENGTH_LADDER",
    "TOKEN_CHANGE_KIND",
    "DriftDisposition",
    "DriftFinding",
    "assess_revision_drift",
    "check_token_conservation",
    "detect_claim_strength_drift",
    "sentence_strength",
    "split_sentences",
]
