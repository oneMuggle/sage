# ruff: noqa: UP006, UP007, UP035, UP045
"""规划大纲（章节树）→ OutlineArchitect ``outline_hint``（P2-1 ④）。

规划阶段前端编辑的章节树形如 ``[{id, title, level}]``（见 outline_store）；
``OutlineArchitect.generate_outline(outline_hint=...)`` 期望的是与文献护照
``outline.json`` 对齐的形状 ``{"title", "sections": [{id, title, summary,
source_keys}]}``。本模块做确定性转换：

- 只取 ``level <= 2`` 的条目（章 / 节；level 3 为要点，不算 section）；
- id 生成为 ``s01`` / ``s02`` …（满足 ``validate_section_id``）；
- 无可用条目 → ``None``（调用方据此不注入 hint）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional``）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

MAX_HINT_SECTIONS = 30
MAX_HINT_TITLE_CHARS = 200


def outline_hint_from_planning_items(items: Any) -> Optional[Dict[str, Any]]:
    """把规划大纲条目转成 outline_hint；无 level≤2 的可用条目返回 None。"""
    if not isinstance(items, (list, tuple)):  # noqa: UP038
        return None
    sections: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        level = item.get("level")
        if isinstance(level, bool) or not isinstance(level, int):
            continue
        if level > 2:
            continue
        sections.append(
            {
                "id": f"s{len(sections) + 1:02d}",
                "title": title[:MAX_HINT_TITLE_CHARS],
                "summary": "",
                "source_keys": [],
            }
        )
        if len(sections) >= MAX_HINT_SECTIONS:
            break
    if not sections:
        return None
    return {"title": "", "sections": sections}


def planning_outline_hint(db: Any, project_id: str) -> Optional[Dict[str, Any]]:
    """从 SQLite 规划大纲仓储读 hint；表缺失/读失败 fail-open 返回 None。"""
    try:
        from backend.research_pipeline.outline_store import (
            PlanningOutlineRepository,
        )

        record = PlanningOutlineRepository(db).get(project_id)
    except Exception:  # noqa: BLE001 — 表缺失/读失败 fail-open
        return None
    if not record:
        return None
    return outline_hint_from_planning_items(record.get("items"))


__all__ = [
    "MAX_HINT_SECTIONS",
    "MAX_HINT_TITLE_CHARS",
    "outline_hint_from_planning_items",
    "planning_outline_hint",
]
