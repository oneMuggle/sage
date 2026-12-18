"""规划大纲（PlanningStage 章节树）的持久化仓储。

规划阶段的大纲是前端编辑的章节树 ``[{id, title, level}]``；此前只存在 Zustand
本地态，刷新 / 重开项目即丢失。本模块提供：

- ``normalize_outline_items(raw)``：纯函数校验 / 规范化（≤100 项，title 非空
  ≤200 字符，level ∈ {1,2,3}，缺 id 生成 uuid4 hex，重复 id 保留首个）；
- ``MemoryPlanningOutlineStore``：内存实现（测试 / 缺省）；
- ``PlanningOutlineRepository``：SQLite 表 ``research_pipeline_outlines``
  （每个项目一行 ``outline_json`` + ``updated_at``，幂等建表）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional``）。
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol

from backend.data.database import _SQLITE_LOCK, Database

MAX_OUTLINE_ITEMS = 100
MAX_TITLE_CHARS = 200
MAX_ID_CHARS = 128
VALID_LEVELS = (1, 2, 3)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017


def normalize_outline_items(raw: Any) -> List[Dict[str, Any]]:
    """校验并规范化大纲条目；非法输入抛 ValueError（中文消息）。"""
    if not isinstance(raw, list):
        raise ValueError("items 必须是数组")
    if len(raw) > MAX_OUTLINE_ITEMS:
        raise ValueError(f"items 过多：最多 {MAX_OUTLINE_ITEMS} 项")
    items: List[Dict[str, Any]] = []
    seen_ids = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"items[{index}] 必须是对象")
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"items[{index}].title 不能为空")
        title_text = title.strip()
        if len(title_text) > MAX_TITLE_CHARS:
            raise ValueError(
                f"items[{index}].title 过长（最多 {MAX_TITLE_CHARS} 字）"
            )
        level = item.get("level")
        if (
            isinstance(level, bool)
            or not isinstance(level, int)
            or level not in VALID_LEVELS
        ):
            raise ValueError(f"items[{index}].level 必须是 1/2/3")
        raw_id = item.get("id")
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            item_id = uuid.uuid4().hex
        elif isinstance(raw_id, str):
            item_id = raw_id.strip()
            if len(item_id) > MAX_ID_CHARS:
                raise ValueError(
                    f"items[{index}].id 过长（最多 {MAX_ID_CHARS} 字符）"
                )
        else:
            raise ValueError(f"items[{index}].id 必须是字符串")
        if item_id in seen_ids:
            continue  # 重复 id 保留首个（保证前端 key 稳定）
        seen_ids.add(item_id)
        items.append({"id": item_id, "title": title_text, "level": level})
    return items


def _sanitize_stored_items(items: Any) -> Optional[List[Dict[str, Any]]]:
    """过滤持久化行中的损坏条目（形状合法但字段缺失 / 类型错误 → 跳过）。"""
    if not isinstance(items, list):
        return None
    cleaned: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        title = item.get("title")
        level = item.get("level")
        if (
            not isinstance(item_id, str)
            or not item_id.strip()
            or not isinstance(title, str)
            or not title.strip()
            or isinstance(level, bool)
            or not isinstance(level, int)
            or level not in VALID_LEVELS
        ):
            continue
        cleaned.append({"id": item_id, "title": title, "level": level})
    return cleaned


class PlanningOutlineStore(Protocol):
    """规划大纲存储协议（内存 / SQLite 实现同构）。"""

    def get(self, project_id: str) -> Optional[Dict[str, Any]]:
        """返回 ``{"items": [...], "updated_at": str}``；无记录返回 None。"""

    def save(self, project_id: str, items: List[Dict[str, Any]]) -> str:
        """覆盖保存并返回 updated_at（ISO 时间）。"""


class MemoryPlanningOutlineStore:
    """规划大纲内存存储（测试 / 缺省实现）。"""

    def __init__(self) -> None:
        self._rows: Dict[str, Dict[str, Any]] = {}

    def get(self, project_id: str) -> Optional[Dict[str, Any]]:
        row = self._rows.get(project_id)
        if row is None:
            return None
        return copy.deepcopy(row)

    def save(self, project_id: str, items: List[Dict[str, Any]]) -> str:
        updated_at = _now_iso()
        self._rows[project_id] = {
            "items": copy.deepcopy(items),
            "updated_at": updated_at,
        }
        return updated_at


class PlanningOutlineRepository:
    """规划大纲 SQLite 仓储（每个项目一行）。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            caller_owns_transaction = conn.in_transaction
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS research_pipeline_outlines (
                    project_id TEXT PRIMARY KEY,
                    outline_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            if not caller_owns_transaction:
                conn.commit()

    def get(self, project_id: str) -> Optional[Dict[str, Any]]:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            row = conn.execute(
                """SELECT outline_json, updated_at FROM research_pipeline_outlines
                   WHERE project_id = ?""",
                (project_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            items = json.loads(row["outline_json"])
        except ValueError:
            return None  # 损坏 JSON 读侧 fail-open
        if not isinstance(items, list):
            return None
        cleaned = _sanitize_stored_items(items)
        if cleaned is None or (items and not cleaned):
            return None  # 合法 JSON 但条目全部损坏 → 按无记录处理
        return {"items": cleaned, "updated_at": row["updated_at"]}

    def save(self, project_id: str, items: List[Dict[str, Any]]) -> str:
        updated_at = _now_iso()
        payload = json.dumps(items, ensure_ascii=False)
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "outline repository requires an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """INSERT OR REPLACE INTO research_pipeline_outlines
                       (project_id, outline_json, updated_at)
                       VALUES (?, ?, ?)""",
                    (project_id, payload, updated_at),
                )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        return updated_at


__all__ = [
    "MAX_ID_CHARS",
    "MAX_OUTLINE_ITEMS",
    "MAX_TITLE_CHARS",
    "MemoryPlanningOutlineStore",
    "PlanningOutlineRepository",
    "PlanningOutlineStore",
    "VALID_LEVELS",
    "normalize_outline_items",
]
