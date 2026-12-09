# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""摘要质量审计 + 一次纠错重试（P1-A）。

对标 openclaw ``compaction-safeguard-quality``：LLM 摘要容易丢"针尖事实"
（PR 编号 / commit SHA / 文件路径 / 链接）或漏掉固定小节。这里做**确定性**
审计：小节完整性与关键标识符逐字覆盖。不达标时给模型一次纠错机会；仍有
问题只告警、绝不阻断压缩（fail-open —— 压缩失败远比摘要不完美严重）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Awaitable, Callable, List, Sequence, Tuple

from backend.chat.compaction_floor import anchor_tokens_for_audit
from backend.chat.compaction_support import MessageLike

logger = logging.getLogger(__name__)

#: 全量摘要必需小节（与 ``_COMPACTION_SYSTEM_PREFIX`` 的 7 节一致）
FULL_SECTIONS: Tuple[str, ...] = (
    "目标",
    "决策",
    "涉及文件与代码",
    "错误与修复",
    "关键事实",
    "待办事项",
    "当前状态与下一步",
)

#: 增量摘要必需小节（与 ``_INCREMENTAL_SUMMARY_PREFIX`` 的 4 节一致）
INCREMENTAL_SECTIONS: Tuple[str, ...] = (
    "目标",
    "决策",
    "关键事实",
    "待办事项",
)

_SECTION_RE = re.compile(r"^\s*##\s*([^\n#]{1,30}?)\s*$", re.MULTILINE)

#: 纠错回调：``async (修正指令) -> 新摘要``
RepairCall = Callable[[str], Awaitable[str]]


@dataclass(frozen=True)
class SummaryAudit:
    """一次摘要审计的结果（全部为确定性检查项）。"""

    ok: bool
    missing_sections: Tuple[str, ...] = ()
    duplicated_sections: Tuple[str, ...] = ()
    missing_anchors: Tuple[str, ...] = ()

    @property
    def violation_count(self) -> int:
        """违规总数（纠错稿判定"是否更优"用）。"""
        return (
            len(self.missing_sections)
            + len(self.duplicated_sections)
            + len(self.missing_anchors)
        )


def _section_names(digest: str) -> List[str]:
    return [match.group(1).strip() for match in _SECTION_RE.finditer(digest or "")]


def audit_summary(
    digest: str,
    messages: Sequence[MessageLike],
    *,
    incremental: bool = False,
    anchor_limit: int = 10,
) -> SummaryAudit:
    """确定性审计摘要：小节完整性 + 关键标识符逐字覆盖。

    Args:
        digest: LLM 生成的摘要正文。
        messages: 被摘要的消息段（标识符来源）。
        incremental: True 时按增量摘要的 4 节检查。
        anchor_limit: 要求逐字出现的标识符上限。

    Returns:
        :class:`SummaryAudit`；``ok=True`` 表示全部检查通过。
    """
    text = str(digest or "")
    required = INCREMENTAL_SECTIONS if incremental else FULL_SECTIONS
    found = _section_names(text)
    missing = tuple(section for section in required if section not in found)
    duplicated = tuple(sorted({s for s in found if found.count(s) > 1}))
    anchors = anchor_tokens_for_audit(messages, limit=anchor_limit) if text else []
    missing_anchors = tuple(token for token in anchors if token not in text)
    ok = not missing and not duplicated and not missing_anchors
    return SummaryAudit(
        ok=ok,
        missing_sections=missing,
        duplicated_sections=duplicated,
        missing_anchors=missing_anchors,
    )


def build_repair_instruction(audit: SummaryAudit) -> str:
    """把审计问题转成给模型的纠错指令。"""
    parts = [
        "上一版摘要未通过质量审计。请只输出修正后的完整摘要"
        "（保持原有小节结构，不要寒暄）。"
    ]
    if audit.missing_sections:
        parts.append("必须补齐以下小节：" + "、".join(audit.missing_sections))
    if audit.duplicated_sections:
        parts.append(
            "以下小节重复出现，只能保留一次：" + "、".join(audit.duplicated_sections)
        )
    if audit.missing_anchors:
        parts.append(
            "以下标识符必须逐字保留在摘要中（不得改写、翻译或概括）："
            + "、".join(audit.missing_anchors)
        )
    return "\n".join(parts)


async def audit_with_repair(
    digest: str,
    messages: Sequence[MessageLike],
    *,
    incremental: bool,
    repair_call: RepairCall,
    anchor_limit: int = 10,
) -> str:
    """审计摘要；未通过时尝试一次纠错重试。

    采用规则：修复稿的违规数**严格更少**才替换原稿；任何异常、空稿或
    没有改善都保留原稿。审计本身永不抛出（fail-open）。
    """
    original = str(digest or "")
    audit = audit_summary(
        original,
        messages,
        incremental=incremental,
        anchor_limit=anchor_limit,
    )
    if audit.ok:
        return original
    logger.warning(
        "摘要质量审计未通过：缺失小节=%s 重复小节=%s 缺失锚点=%s，尝试纠错重试",
        list(audit.missing_sections),
        list(audit.duplicated_sections),
        list(audit.missing_anchors),
    )
    instruction = build_repair_instruction(audit)
    try:
        repaired = await repair_call(instruction)
    except Exception as exc:  # noqa: BLE001 — 纠错是增强逻辑，失败保留原稿
        logger.warning("摘要纠错重试失败(保留原稿): %s", exc)
        return original
    candidate = str(repaired or "").strip()
    if not candidate:
        return original
    repaired_audit = audit_summary(
        candidate,
        messages,
        incremental=incremental,
        anchor_limit=anchor_limit,
    )
    if repaired_audit.violation_count < audit.violation_count:
        logger.info(
            "摘要纠错稿已采用（违规 %d → %d）",
            audit.violation_count,
            repaired_audit.violation_count,
        )
        return candidate
    return original


__all__ = [
    "FULL_SECTIONS",
    "INCREMENTAL_SECTIONS",
    "RepairCall",
    "SummaryAudit",
    "audit_summary",
    "audit_with_repair",
    "build_repair_instruction",
]
