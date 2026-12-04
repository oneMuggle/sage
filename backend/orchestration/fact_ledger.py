"""事实账本领域模型（2026-12-03，智能体能力优化 M2）。

对齐 Hermes FactLedger 语义：事实以 ``(scope, subject, predicate)`` 为唯一键，
带 ``valid_from`` / ``valid_to`` 时序。同键出现不同取值时旧事实置
``superseded`` 并由新事实取代；来源冲突且置信度相近时双方标 ``contested``
（不自动取代，避免错误事实覆盖正确事实）。

本模块**纯逻辑**：无 IO、无数据库依赖。判定结果由调用方
（``backend.data.fact_ledger_repository.FactLedgerRepository.record``）落库。

时间统一为 Unix **毫秒** INTEGER（与 ``orch_lanes.created_at`` 同口径）。

写入语义（``decide``）：

1. 同键无 active 事实 → ``CREATE``
2. 同键存在 active 事实且取值相同 → ``IDEMPOTENT``（复用既有 fact_id）
3. 同键存在唯一 active 取值、与候选不同、来源无冲突 → ``SUPERSEDE``
4. 同键已存在多个互斥 active 取值，或来源冲突且置信度相近 → ``CONTEST``
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

#: 事实状态（与 ``orch_facts.status`` 的 CHECK 约束逐字一致）
STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"
STATUS_CONTESTED = "contested"
STATUS_RETRACTED = "retracted"

FACT_STATUSES = (
    STATUS_ACTIVE,
    STATUS_SUPERSEDED,
    STATUS_CONTESTED,
    STATUS_RETRACTED,
)

#: 写入判定结果
DECISION_CREATE = "create"
DECISION_IDEMPOTENT = "idempotent"
DECISION_SUPERSEDE = "supersede"
DECISION_CONTEST = "contest"

#: 置信度差 ≤ 该值视为「相近」—— 相近置信度的冲突事实标 contested 而非取代
CONFLICT_CONFIDENCE_EPS = 0.2

#: subject / value / source 的字符边界（防御性上限，避免无界载荷入账）
MAX_SUBJECT_CHARS = 200
MAX_VALUE_CHARS = 500
MAX_SOURCE_CHARS = 200


@dataclass(frozen=True)
class NormalizedFact:
    """归一化后的三元组 —— 可安全入账的结构化事实。"""

    subject: str
    predicate: str
    value: str
    source: Optional[str] = None


@dataclass(frozen=True)
class Fact:
    """事实账本条目（与 ``orch_facts`` 表逐字段对应）。"""

    fact_id: str
    scope: str
    subject: str
    predicate: str
    value: str
    source: Optional[str] = None
    confidence: float = 1.0
    status: str = STATUS_ACTIVE
    valid_from: int = 0
    valid_to: Optional[int] = None
    superseded_by: Optional[str] = None
    created_at: int = 0


@dataclass(frozen=True)
class FactDecision:
    """写入判定结果。"""

    kind: str
    fact_id: str
    existing_id: Optional[str] = None
    conflict_ids: Tuple[str, ...] = ()
    reason: str = ""


# 行首 bullet 前缀（与 ``scout_facts`` 同口径）
_BULLET_RE = re.compile(r"^\s*(?:[-*•‣▪]|\d+[.)]|[①-⑳]|[（(]\d+[)）])\s*")

#: 「key: value」/「key=value」分隔符
_KEY_VALUE_SEP_RE = re.compile(r"[:：=＝]")

#: 中文谓语动词 → 归一 predicate（按出现位置从左到右匹配）
_CN_VERBS: Tuple[Tuple[str, str], ...] = (
    ("使用", "uses"),
    ("采用", "uses"),
    ("基于", "based_on"),
    ("依赖", "depends_on"),
    ("属于", "belongs_to"),
    ("包含", "contains"),
    ("支持", "supports"),
    ("实现", "implements"),
    ("位于", "located_at"),
    ("名为", "named"),
    ("是", "is"),
    ("为", "is"),
)

#: 英文谓语动词（要求词边界，避免 "this" 命中 "is"）
_ASCII_VERB_RE = re.compile(
    r"\b(?P<verb>depends on|based on|uses|supports|contains|implements|is|has)\b",
    re.IGNORECASE,
)

_ASCII_VERB_PREDICATES = {
    "depends on": "depends_on",
    "based on": "based_on",
    "uses": "uses",
    "supports": "supports",
    "contains": "contains",
    "implements": "implements",
    "is": "is",
    "has": "has",
}

#: value 前缀需剥除的引导词（"X 的 Y" → value="Y"）
_VALUE_PREFIX_NOISE = ("的", "是", "为")


def _collapse(text: str) -> str:
    """折叠空白（换行 / 多空格 → 单空格）并去首尾空白。"""
    return re.sub(r"\s+", " ", text or "").strip()


def _split_key_value(raw: str) -> Optional[Tuple[str, str]]:
    """拆 ``key: value`` / ``key=value``；拆不出返回 ``None``。"""
    match = _KEY_VALUE_SEP_RE.search(raw)
    if not match:
        return None
    key = raw[: match.start()].strip()
    value = raw[match.end() :].strip()
    if not key or not value:
        return None
    return key, value


def _find_verb(raw: str) -> Optional[Tuple[int, str, str]]:
    """定位最早出现的谓语动词 → ``(位置, 原样动词, 归一 predicate)``。"""
    best: Optional[Tuple[int, str, str]] = None

    def _consider(pos: int, verb: str, predicate: str) -> None:
        nonlocal best
        if pos < 0:
            return
        if best is None or pos < best[0] or (pos == best[0] and len(verb) > len(best[1])):
            best = (pos, verb, predicate)

    for verb, predicate in _CN_VERBS:
        _consider(raw.find(verb), verb, predicate)
    match = _ASCII_VERB_RE.search(raw)
    if match:
        verb = match.group("verb").lower()
        _consider(match.start(), verb, _ASCII_VERB_PREDICATES.get(verb, "is"))
    return best


def _build_key_value(
    key_value: Tuple[str, str], source: Optional[str]
) -> Optional[NormalizedFact]:
    """由 ``(key, value)`` 对构造事实；结构不可靠时返回 ``None``。"""
    key, raw_value = key_value
    subject = _collapse(key).rstrip("：:，,、 ")
    value = _collapse(raw_value).rstrip("。.;；")
    if not subject or not value:
        return None
    if len(subject) > MAX_SUBJECT_CHARS or len(value) > MAX_VALUE_CHARS:
        return None
    return NormalizedFact(
        subject=subject,
        predicate="value",
        value=value,
        source=source,
    )


def _build_verb(raw: str, source: Optional[str]) -> Optional[NormalizedFact]:
    """由「主语+谓语+宾语」构造事实；结构不可靠时返回 ``None``。"""
    verb_hit = _find_verb(raw)
    if verb_hit is None:
        return None
    pos, verb, predicate = verb_hit
    subject = _collapse(raw[:pos]).rstrip("：:，,、 ")
    value = raw[pos + len(verb) :].strip().lstrip("：:，,、 ")
    for noise in _VALUE_PREFIX_NOISE:
        if value.startswith(noise) and len(value) > len(noise) + 1:
            value = value[len(noise) :].lstrip("：:，,、 ")
            break
    value = _collapse(value).rstrip("。.;；")
    if not subject or not value:
        return None
    if len(subject) > MAX_SUBJECT_CHARS or len(value) > MAX_VALUE_CHARS:
        return None
    return NormalizedFact(
        subject=subject,
        predicate=predicate,
        value=value,
        source=source,
    )


def normalize_fact(text: str, source: Optional[str] = None) -> Optional[NormalizedFact]:
    """把 scout 自由文本事实拆成 ``(subject, predicate, value)``。

    保守启发式：拆不出可靠结构时返回 ``None`` —— 调用方只计入 unparsed
    计数、不写入脏数据（流程 fail-open，但不落脏行）。

    支持两种形态：

    - 键值形：``"Python版本: 3.10"`` → ``(Python版本, value, 3.10)``
    - 主谓宾形：``"项目使用 FastAPI"`` → ``(项目, uses, FastAPI)``
    """
    raw = _BULLET_RE.sub("", text or "", count=1).strip()
    if not raw:
        return None

    cleaned_source = _collapse(source)[:MAX_SOURCE_CHARS] if source else None

    key_value = _split_key_value(raw)
    if key_value is not None:
        return _build_key_value(key_value, cleaned_source)
    return _build_verb(raw, cleaned_source)


def make_fact(
    scope: str,
    normalized: NormalizedFact,
    fact_id: str,
    confidence: float = 1.0,
    now_ms: int = 0,
) -> Fact:
    """由归一化三元组构造待写入的 ``Fact``（未落库）。

    ``now_ms`` 为 Unix 毫秒；同时作为 ``valid_from`` 与 ``created_at``。
    """
    return Fact(
        fact_id=fact_id,
        scope=scope,
        subject=normalized.subject,
        predicate=normalized.predicate,
        value=normalized.value,
        source=normalized.source,
        confidence=confidence,
        status=STATUS_ACTIVE,
        valid_from=now_ms,
        valid_to=None,
        superseded_by=None,
        created_at=now_ms,
    )


def _normalize_source(source: Optional[str]) -> str:
    return _collapse(source).lower() if source else ""


def decide(existing: Sequence[Fact], candidate: Fact) -> FactDecision:
    """判定候选事实相对同键既有事实的写入方式。

    Args:
        existing: 同 scope 下已存在的事实（是否 active 由本函数判定）
        candidate: 待写入的候选事实

    Returns:
        ``FactDecision`` —— kind ∈ create / idempotent / supersede / contest。
    """
    active = [
        fact
        for fact in existing
        if fact.status == STATUS_ACTIVE
        and fact.scope == candidate.scope
        and fact.subject == candidate.subject
        and fact.predicate == candidate.predicate
    ]
    if not active:
        return FactDecision(DECISION_CREATE, candidate.fact_id, reason="no_active_fact")

    same_value = [fact for fact in active if fact.value == candidate.value]
    if same_value:
        best = max(same_value, key=lambda fact: (fact.confidence, fact.valid_from))
        return FactDecision(
            DECISION_IDEMPOTENT,
            best.fact_id,
            existing_id=best.fact_id,
            reason="same_value",
        )

    if len({fact.value for fact in active}) > 1:
        return FactDecision(
            DECISION_CONTEST,
            candidate.fact_id,
            conflict_ids=tuple(fact.fact_id for fact in active),
            reason="existing_values_conflict",
        )

    incumbent = active[0]
    incumbent_source = _normalize_source(incumbent.source)
    candidate_source = _normalize_source(candidate.source)
    if (
        incumbent_source
        and candidate_source
        and incumbent_source != candidate_source
        and abs(candidate.confidence - incumbent.confidence) <= CONFLICT_CONFIDENCE_EPS
    ):
        return FactDecision(
            DECISION_CONTEST,
            candidate.fact_id,
            conflict_ids=tuple(fact.fact_id for fact in active),
            reason="source_conflict",
        )

    return FactDecision(
        DECISION_SUPERSEDE,
        candidate.fact_id,
        conflict_ids=tuple(fact.fact_id for fact in active),
        reason="value_changed",
    )


__all__ = [
    "CONFLICT_CONFIDENCE_EPS",
    "DECISION_CONTEST",
    "DECISION_CREATE",
    "DECISION_IDEMPOTENT",
    "DECISION_SUPERSEDE",
    "FACT_STATUSES",
    "Fact",
    "FactDecision",
    "MAX_SOURCE_CHARS",
    "MAX_SUBJECT_CHARS",
    "MAX_VALUE_CHARS",
    "NormalizedFact",
    "STATUS_ACTIVE",
    "STATUS_CONTESTED",
    "STATUS_RETRACTED",
    "STATUS_SUPERSEDED",
    "decide",
    "make_fact",
    "normalize_fact",
]
