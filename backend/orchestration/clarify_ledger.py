"""澄清决策账本（P2-N，round5 批次 B）。

``plan_preflight`` 的需求澄清此前只产出文本结论：用户跳过（Escape 空提交）
直接丢弃、超时只写泛化提示。本模块把逐题澄清决策结构化
（``answered`` / ``skipped`` / ``unanswered``）并写入事实账本：

- ``answered`` → ``predicate="clarified"``，置信度 1.0（已确认边界）；
- ``skipped`` / ``unanswered`` → ``predicate="assumed"``，置信度 0.5
  （关键假设 / 待定问题；skip ≠ 授权）。

结论文案仍为字符串列表（``clarifications`` 下游兼容），已答形态与现状一致：
``问: {question}\\n{rendered}``。入账全程 fail-open（受 ``fact_ledger_enabled``
门控）。纯逻辑 + 一个入账助手，不触碰事件/UI。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

STATUS_ANSWERED = "answered"
STATUS_SKIPPED = "skipped"
STATUS_UNANSWERED = "unanswered"

PREDICATE_CLARIFIED = "clarified"
PREDICATE_ASSUMED = "assumed"

CONFIDENCE_CLARIFIED = 1.0
CONFIDENCE_ASSUMED = 0.5

#: 未答假设的固定取值文案（模型在计划「关键假设」中展开）。
ASSUMED_VALUE = "未答→按合理默认值执行"

_UNRESOLVED_HINT = "按合理默认值执行，并在计划中写明关键假设"


@dataclass(frozen=True)
class ClarifyEntry:
    """单题澄清决策。"""

    question: str
    status: str
    answer: str = ""
    header: Optional[str] = None


@dataclass(frozen=True)
class ClarifyOutcome:
    """一次澄清轮的逐题结果集合（实现 len/真值语义，兼容既有调用点）。"""

    entries: Tuple[ClarifyEntry, ...] = ()

    def __len__(self) -> int:
        return len(self.entries)

    def __bool__(self) -> bool:
        return bool(self.entries)

    @property
    def conclusions(self) -> List[str]:
        return format_conclusions(self.entries)


def format_conclusions(entries: Iterable[ClarifyEntry]) -> List[str]:
    """逐题结论文案；已答形态与既有 `问: …\\n{rendered}` 保持一致。"""
    lines: List[str] = []
    for entry in entries:
        question = str(entry.question or "").strip()
        if entry.status == STATUS_ANSWERED:
            lines.append(f"问: {question}\n{entry.answer}")
        elif entry.status == STATUS_SKIPPED:
            lines.append(f"未答澄清（用户跳过）: {question}（{_UNRESOLVED_HINT}）")
        else:
            lines.append(f"未答澄清（超时）: {question}（{_UNRESOLVED_HINT}）")
    return lines


def _clip(text: str, limit: int) -> str:
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def to_normalized_facts(entries: Iterable[ClarifyEntry]) -> List[Any]:
    """逐题决策 → ``NormalizedFact`` 列表（长度按账本上限裁剪）。"""
    from backend.orchestration.fact_ledger import (
        MAX_SUBJECT_CHARS,
        MAX_VALUE_CHARS,
        NormalizedFact,
    )

    facts: List[NormalizedFact] = []
    for entry in entries:
        question = _clip(str(entry.question or ""), MAX_SUBJECT_CHARS)
        if not question:
            continue
        if entry.status == STATUS_ANSWERED:
            answer = _clip(str(entry.answer or ""), MAX_VALUE_CHARS)
            if not answer:
                continue
            facts.append(
                NormalizedFact(
                    subject=question,
                    predicate=PREDICATE_CLARIFIED,
                    value=answer,
                    source=None,
                )
            )
        else:
            facts.append(
                NormalizedFact(
                    subject=question,
                    predicate=PREDICATE_ASSUMED,
                    value=ASSUMED_VALUE,
                    source=None,
                )
            )
    return facts


def confidence_for(entry: ClarifyEntry) -> float:
    """answered → 1.0（已确认）；skipped/unanswered → 0.5（假设）。"""
    return (
        CONFIDENCE_CLARIFIED
        if entry.status == STATUS_ANSWERED
        else CONFIDENCE_ASSUMED
    )


def ingest_clarify_facts(
    session_id: Optional[str],
    entries: Iterable[ClarifyEntry],
    settings_loader: Optional[Callable[[], Any]] = None,
) -> int:
    """把逐题澄清决策写入事实账本（fail-open，受 fact_ledger_enabled 门控）。

    Returns:
        实际尝试入账的条数（测试/观测用）；门控关闭或异常 → 0。
    """
    entry_list = [entry for entry in entries if isinstance(entry, ClarifyEntry)]
    if not session_id or not entry_list:
        return 0
    try:
        if settings_loader is None:
            from backend.orchestration.orch_settings import load_orch_settings

            settings_loader = load_orch_settings
        if not settings_loader().fact_ledger_enabled:
            return 0
        from backend.data.fact_ledger_repository import FactLedgerRepository
        from backend.orchestration.scout_fact_pipeline import build_fact

        repo = FactLedgerRepository()
        count = 0
        for entry in entry_list:
            for nf in to_normalized_facts([entry]):
                repo.record(
                    candidate=build_fact(
                        session_id, nf, confidence=confidence_for(entry)
                    )
                )
                count += 1
        return count
    except Exception:  # noqa: BLE001 — 账本入账失败不影响澄清主流程
        logger.debug("clarify 事实入账失败，跳过", exc_info=True)
        return 0


__all__ = [
    "ASSUMED_VALUE",
    "CONFIDENCE_ASSUMED",
    "CONFIDENCE_CLARIFIED",
    "ClarifyEntry",
    "ClarifyOutcome",
    "PREDICATE_ASSUMED",
    "PREDICATE_CLARIFIED",
    "STATUS_ANSWERED",
    "STATUS_SKIPPED",
    "STATUS_UNANSWERED",
    "confidence_for",
    "format_conclusions",
    "ingest_clarify_facts",
    "to_normalized_facts",
]
