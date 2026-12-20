"""M4 预写答案页（Pages / mental models 简化版，对标 Hindsight pages）。

一条 page = 一个**常驻问题**及其后台维护的答案（如「项目约定」「架构决策」
「当前进行中」）。内容由观察层（observations）合成，delta 刷新（只读上次
刷新后的新观察），每次改写保留历史（memory_page_history）；来源观察失效时
``retract`` 标记待刷新。

注入：会话绑定工作区时页面随检索结果进 ``MemoryContext.observations``
（读 DB、无检索无 LLM），替代手工维护的项目画像条目。
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from backend.memory.observation import ObservationStore
from backend.memory.summary_text import truncate_summary
from backend.memory.time_utils import now_ms as _now_ms

logger = logging.getLogger(__name__)

#: 投影文件名禁用字符（保留中文等原生字符，只替换 OS 非法字符）
_ILLEGAL_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_filename(name: str) -> str:
    cleaned = _ILLEGAL_FILENAME_RE.sub("_", (name or "").strip())
    return (cleaned or "page")[:60]


def project_pages_dir(project_key: Optional[str]) -> Optional[str]:
    """工作区页面投影目录 ``<project_key>/.sage/memory/pages``。

    项目目录不存在 / 未绑定 project_key 返回 None —— 不制造垃圾目录。
    """
    if not project_key:
        return None
    base = Path(project_key)
    if not base.is_dir():
        return None
    return str(base / ".sage" / "memory" / "pages")

#: 默认的每工作区常驻问题（name → question）
DEFAULT_PAGE_QUESTIONS: Dict[str, str] = {
    "项目约定": "这个项目有哪些约定（风格/流程/规范）？",
    "架构决策": "这个项目做过哪些关键架构决策，为什么？",
    "当前进行中": "这个项目当前进行中/待办的事情是什么？",
}

#: 单页内容上限（字符）
MAX_PAGE_CHARS = 600

#: 每次刷新的新观察上限
MAX_REFRESH_OBSERVATIONS = 12

_PAGE_DDL = """
CREATE TABLE IF NOT EXISTS memory_pages (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'project',
    project_key TEXT,
    agent_id TEXT,
    name TEXT NOT NULL,
    question TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    source_observation_ids TEXT NOT NULL DEFAULT '[]',
    tags TEXT,
    structured_content TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    last_refreshed_at INTEGER,
    invalid_at INTEGER,
    UNIQUE(scope, project_key, agent_id, name)
)
"""

_HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS memory_page_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id TEXT NOT NULL,
    content TEXT NOT NULL,
    replaced_at INTEGER NOT NULL
)
"""

_REFRESH_PROMPT = """你是记忆整理助手。下面是一个「常驻问题」页面（项目知识的现成答案）、
它的现有内容，以及上次刷新后的新观察（证据支撑的事实）。请增量更新页面：
1. 保留仍然正确的旧内容；吸收新观察带来的变化/补充（矛盾时以新观察为准）；
2. 输出更新后的页面正文（不超过 400 字，条目式）；
3. 只输出页面正文，不要解释。

问题：{question}
现有内容：{content}
新观察：
{observations}"""

CompleteFn = Callable[[str], Awaitable[str]]


def _parse_ids(raw: Any) -> List[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(i) for i in parsed] if isinstance(parsed, list) else []


class PagesStore:
    """memory_pages 持久层（幂等建表，与 migrations v52 同构）。"""

    def __init__(self, db: Any):
        self.db = db
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(_PAGE_DDL)
        cursor.execute(_HISTORY_DDL)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_pages_project "
            "ON memory_pages(scope, project_key)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_page_history_page "
            "ON memory_page_history(page_id, replaced_at DESC)"
        )
        conn.commit()

    # ---- 写 ----------------------------------------------------------------

    def upsert_page(
        self,
        name: str,
        question: str = "",
        *,
        content: str = "",
        scope: str = "project",
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        source_observation_ids: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        now_ms: Optional[int] = None,
    ) -> str:
        """按 (scope, project_key, agent_id, name) 幂等建页；已存在返回既有 ID。"""
        now = now_ms if now_ms is not None else _now_ms()
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT id FROM memory_pages WHERE scope = ? AND project_key IS ? "
            "AND agent_id IS ? AND name = ?",
            (scope or "project", project_key, agent_id, name),
        ).fetchone()
        if row is not None:
            return row["id"]
        page_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO memory_pages (id, scope, project_key, agent_id, name, "
            "question, content, source_observation_ids, tags, created_at, "
            "updated_at, last_refreshed_at, invalid_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            (
                page_id,
                scope or "project",
                project_key,
                agent_id,
                name,
                question,
                content,
                json.dumps(list(source_observation_ids or []), ensure_ascii=False),
                json.dumps(list(tags or []), ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.commit()
        return page_id

    def ensure_default_pages(
        self, project_key: str, *, agent_id: Optional[str] = None
    ) -> List[str]:
        """为一个项目幂等建好默认常驻问题页，返回页面 ID 列表。"""
        ids = []
        for name, question in DEFAULT_PAGE_QUESTIONS.items():
            ids.append(
                self.upsert_page(
                    name,
                    question,
                    scope="project",
                    project_key=project_key,
                    agent_id=agent_id,
                )
            )
        return ids

    async def refresh(
        self,
        page_id: str,
        *,
        complete: Optional[CompleteFn] = None,
        now_ms: Optional[int] = None,
    ) -> Dict[str, int]:
        """delta 刷新：只读上次刷新后的新观察；无新观察零 LLM 调用。

        - LLM 可用：增量改写（保留仍正确的旧内容 + 吸收新观察）；
        - LLM 不可用：确定性兜底（空页 → 列出观察；非空页 → 追加新条目）。
        每次改写把旧内容写 memory_page_history。
        """
        stats = {"updated": 0, "observations_consumed": 0, "llm_calls": 0}
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM memory_pages WHERE id = ? AND invalid_at IS NULL",
            (page_id,),
        ).fetchone()
        if row is None:
            return stats
        page = dict(row)
        cutoff = int(page.get("last_refreshed_at") or 0)
        obs_store = ObservationStore(self.db)
        # delta：以「最近活动时间」（updated_at / last_evidence_at 大者）> 上次
        # 刷新时刻为准 —— 已入来源集的观察被 refine/attach 修订后仍应重刷；
        # retract 把 last_refreshed_at 置 NULL 后 cutoff=0 → 全量活跃观察重消费
        # （已撤观察已 invalid 不在 active 列表，页面随之去掉被撤事实）。
        observations = [
            obs
            for obs in obs_store.list_active(
                200, scope=page["scope"], project_key=page.get("project_key")
            )
            if max(
                int(obs.get("updated_at") or 0),
                int(obs.get("last_evidence_at") or 0),
            )
            > cutoff
        ][:MAX_REFRESH_OBSERVATIONS]
        if not observations:
            return stats
        stats["observations_consumed"] = len(observations)
        old_content = str(page.get("content") or "")
        new_content = None
        if complete is not None:
            prompt = _REFRESH_PROMPT.format(
                question=page.get("question") or page["name"],
                content=old_content[:400] or "（空）",
                observations="\n".join(
                    f"- {str(o.get('content', ''))[:120]}" for o in observations
                ),
            )
            try:
                new_content = (await complete(prompt) or "").strip() or None
                if new_content:
                    stats["llm_calls"] = 1
            except Exception as exc:  # noqa: BLE001 — LLM 失败走确定性兜底
                logger.debug("page 增量刷新 LLM 失败: %s", exc)
                new_content = None
        if new_content is None:
            # 确定性兜底：把新观察条目并入页面（去重）
            lines = [ln for ln in old_content.splitlines() if ln.strip()]
            for obs in observations:
                text = str(obs.get("content", ""))
                if text and text not in old_content:
                    lines.append(f"- {text}")
            new_content = "\n".join(lines)
        new_content = truncate_summary(new_content, MAX_PAGE_CHARS)
        now = now_ms if now_ms is not None else _now_ms()
        cursor = conn.cursor()
        if old_content:
            cursor.execute(
                "INSERT INTO memory_page_history (page_id, content, replaced_at) "
                "VALUES (?, ?, ?)",
                (page_id, old_content, now),
            )
        merged_ids = list(
            dict.fromkeys(
                _parse_ids(page.get("source_observation_ids"))
                + [o["id"] for o in observations]
            )
        )
        cursor.execute(
            "UPDATE memory_pages SET content = ?, source_observation_ids = ?, "
            "updated_at = ?, last_refreshed_at = ? WHERE id = ?",
            (
                new_content,
                json.dumps(merged_ids, ensure_ascii=False),
                now,
                now,
                page_id,
            ),
        )
        conn.commit()
        stats["updated"] = 1
        # M4 后续批次：把刷新后的页面投影到工作区 markdown（best-effort）
        self.project_markdown(page_id)
        return stats

    def project_markdown(self, page_id: str) -> Optional[str]:
        """把页面投影为工作区 markdown（``<project>/.sage/memory/pages/<name>.md``）。

        项目目录不存在 / 未绑定 project_key 时静默跳过（不制造垃圾目录）。
        返回写入路径或 None（best-effort，任何失败只记日志）。
        """
        page = self.get_by_id(page_id)
        if page is None or page.get("invalid_at") is not None:
            return None
        pages_dir = project_pages_dir(page.get("project_key"))
        if pages_dir is None:
            return None
        try:
            os.makedirs(pages_dir, exist_ok=True)
            path = os.path.join(pages_dir, f"{_safe_filename(page['name'])}.md")
            front = [
                "---",
                f"name: {page.get('name') or ''}",
                f"question: {page.get('question') or ''}",
                f"updated_at: {int(page.get('updated_at') or 0)}",
                f"sources: {len(page.get('source_observation_ids') or [])}",
                "---",
                "",
            ]
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(front) + str(page.get("content") or "") + "\n")
            return path
        except OSError as exc:
            logger.debug(f"page markdown 投影失败(已忽略): {exc}")
            return None

    def retract(self, invalidated_observation_ids: List[str]) -> int:
        """来源观察失效 → 从页面来源集移除并把 last_refreshed_at 置空（待刷新）。"""
        removed = {str(i) for i in invalidated_observation_ids}
        if not removed:
            return 0
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT id, source_observation_ids FROM memory_pages WHERE invalid_at IS NULL"
        ).fetchall()
        touched = 0
        for row in rows:
            ids = _parse_ids(row["source_observation_ids"])
            if not (set(ids) & removed):
                continue
            remaining = [i for i in ids if i not in removed]
            conn.execute(
                "UPDATE memory_pages SET source_observation_ids = ?, "
                "last_refreshed_at = NULL WHERE id = ?",
                (json.dumps(remaining, ensure_ascii=False), row["id"]),
            )
            touched += 1
        conn.commit()
        return touched

    # ---- 读 ----------------------------------------------------------------

    def get_by_id(self, page_id: str) -> Optional[Dict[str, Any]]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM memory_pages WHERE id = ?", (page_id,)
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["source_observation_ids"] = _parse_ids(item.get("source_observation_ids"))
        return item

    def list_for_project(
        self, project_key: str, *, limit: int = 5
    ) -> List[Dict[str, Any]]:
        """项目常驻页（按最近刷新倒序），供会话注入。"""
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM memory_pages WHERE invalid_at IS NULL "
            "AND scope = 'project' AND project_key = ? "
            "AND content != '' "
            "ORDER BY COALESCE(last_refreshed_at, updated_at) DESC LIMIT ?",
            (project_key, int(limit)),
        ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["source_observation_ids"] = _parse_ids(item.get("source_observation_ids"))
            out.append(item)
        return out

    def list_history(self, page_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM memory_page_history WHERE page_id = ? "
            "ORDER BY replaced_at DESC, id DESC LIMIT ?",
            (page_id, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def count(self) -> int:
        conn = self.db.get_connection()
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM memory_pages WHERE invalid_at IS NULL"
            ).fetchone()
            return int(row[0] or 0) if row else 0
        except sqlite3.DatabaseError:
            return 0


__all__ = ["DEFAULT_PAGE_QUESTIONS", "MAX_PAGE_CHARS", "PagesStore"]
