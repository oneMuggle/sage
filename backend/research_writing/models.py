"""学术论文结构化写作（Writing）领域模型。

全部使用冻结 dataclass，typing 一律 Py3.8 原生形态
（``Optional`` / ``List`` / ``Dict`` / ``Tuple``），不得改为 PEP 585/604。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from backend.literature.pipeline_models import validate_section_id


class WritingSessionStatus(str, Enum):
    """写作会话整体状态。"""

    DRAFTING = "drafting"  # 会话已建，大纲尚未生成
    OUTLINED = "outlined"  # 大纲已生成，待用户确认
    WRITING = "writing"  # 大纲已确认，逐节写作中
    ASSEMBLED = "assembled"  # 已完成汇编


class SectionStatus(str, Enum):
    """单个章节状态（比计划书多出 pending/drafted 以表达"刚生成待确认"）。"""

    PENDING = "pending"  # 未生成
    DRAFTING = "drafting"  # 正在生成
    DRAFTED = "drafted"  # 已生成（含自动核验），待用户确认
    REVIEWED = "reviewed"  # 用户已确认
    FINAL = "final"  # 定稿


#: 视为"已确认"、允许参与汇编 / 解锁下一节的章节状态。
CONFIRMED_SECTION_STATUSES = frozenset({SectionStatus.REVIEWED, SectionStatus.FINAL})


@dataclass(frozen=True)
class SectionTemplate:
    """模板中的单个章节定义（来自 YAML）。"""

    id: str
    title: str
    order: int
    guidance: str
    target_words_min: int
    target_words_max: int
    requires_citations: bool
    min_sources: int


@dataclass(frozen=True)
class PaperTemplate:
    """论文结构模板（有序章节列表 + 元信息）。"""

    id: str
    name: str
    description: str
    sections: Tuple[SectionTemplate, ...]

    def section_by_id(self, section_id: str) -> Optional[SectionTemplate]:
        for section in self.sections:
            if section.id == section_id:
                return section
        return None


@dataclass(frozen=True)
class SectionPlan:
    """大纲中的单个章节规划（LLM 产出 + 服务端校验后的结果）。"""

    id: str
    title: str
    summary: str
    source_keys: Tuple[str, ...]
    order: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "source_keys": list(self.source_keys),
            "order": self.order,
        }


@dataclass(frozen=True)
class WritingOutline:
    """写作大纲。

    ``to_dict`` 保留写作层额外字段（order / rejected_keys）供会话存储回读；
    ``to_pipeline_dict`` 去掉它们，产出
    ``backend.literature.pipeline_models.outline_from_dict`` 可解析的形状
    （影子 run 的 ``outline.json`` 必须用后者）。
    """

    title: str
    sections: Tuple[SectionPlan, ...]
    rejected_keys: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "sections": [section.to_dict() for section in self.sections],
            "rejected_keys": list(self.rejected_keys),
        }

    def to_pipeline_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "sections": [
                {
                    "id": section.id,
                    "title": section.title,
                    "summary": section.summary,
                    "source_keys": list(section.source_keys),
                }
                for section in self.sections
            ],
        }


@dataclass(frozen=True)
class SectionState:
    """会话中单节的运行态（正文 + 状态 + 最近一次核验结果）。"""

    section_id: str
    position: int
    status: SectionStatus
    content: str = ""
    word_count: int = 0
    verification: Optional[Dict[str, Any]] = None
    updated_at: Optional[datetime] = None

    @property
    def is_confirmed(self) -> bool:
        return self.status in CONFIRMED_SECTION_STATUSES


@dataclass(frozen=True)
class WritingSession:
    """一次完整的论文写作会话。"""

    id: uuid.UUID
    workspace_id: Optional[str]
    workspace_path: str
    ideation_session_id: Optional[str]
    passport_dir: Optional[str]
    template_id: Optional[str]
    title: str
    status: WritingSessionStatus
    outline: Optional[WritingOutline]
    sections: Tuple[SectionState, ...] = ()
    draft: str = ""
    #: 风格校准画像（确定性统计 JSON；None 表示未校准）。
    style_profile: Optional[Dict[str, Any]] = None
    #: 双语摘要（``BilingualAbstract.to_dict()`` 形状；None 表示未生成）。
    bilingual_abstract: Optional[Dict[str, Any]] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+


# ── 解析 / 工具 ───────────────────────────────────────────────────────


def _require_str(value: Any, name: str, required: bool = True) -> str:
    if not isinstance(value, str) or not value.strip():
        if required:
            raise ValueError(f"{name} 必填")
        return ""
    return value.strip()


def _str_tuple(value: Any, name: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):  # noqa: UP038 — py38 兼容
        raise ValueError(f"{name} 必须是字符串数组")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{name} 不能包含空值")
        result.append(item.strip())
    return tuple(result)


def _section_plan_from_dict(item: Any, index: int) -> SectionPlan:
    if not isinstance(item, dict):
        raise ValueError("outline.sections 元素必须是对象")
    section_id = _require_str(item.get("id"), "section.id")
    if not validate_section_id(section_id):
        raise ValueError(f"section.id 只能含 [A-Za-z0-9_-]: {section_id!r}")
    order = item.get("order", index)
    if not isinstance(order, int) or isinstance(order, bool):
        raise ValueError("section.order 必须是整数")
    return SectionPlan(
        id=section_id,
        title=_require_str(item.get("title"), "section.title"),
        summary=_require_str(item.get("summary"), "section.summary", required=False),
        source_keys=_str_tuple(item.get("source_keys"), "section.source_keys"),
        order=order,
    )


def outline_from_dict(raw: Any) -> WritingOutline:
    """从存储的 ``outline_json``（``WritingOutline.to_dict`` 形状）还原大纲。"""
    if not isinstance(raw, dict):
        raise ValueError("outline 必须是对象")
    sections_raw = raw.get("sections")
    if not isinstance(sections_raw, list) or not sections_raw:
        raise ValueError("outline.sections 必须是非空数组")
    sections = tuple(
        _section_plan_from_dict(item, index) for index, item in enumerate(sections_raw)
    )
    seen = set()
    for section in sections:
        if section.id in seen:
            raise ValueError(f"section.id 重复: {section.id}")
        seen.add(section.id)
    return WritingOutline(
        title=_require_str(raw.get("title"), "outline.title"),
        sections=sections,
        rejected_keys=_str_tuple(raw.get("rejected_keys"), "outline.rejected_keys"),
    )


_CJK_RE = re.compile(r"[一-鿿]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z0-9]+")


def count_words(text: str) -> int:
    """确定性近似字数：中文字符逐个计，西文按字母数字串分词计。"""
    if not text or not text.strip():
        return 0
    cjk = len(_CJK_RE.findall(text))
    latin = len(_LATIN_WORD_RE.findall(text))
    return cjk + latin
