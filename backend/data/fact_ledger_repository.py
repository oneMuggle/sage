"""事实账本持久化（2026-12-03，智能体能力优化 M2）。

``orch_facts`` 表的读写 + 写入语义落地（复用 ``backend.orchestration.
fact_ledger.decide`` 的纯逻辑判定）。与其它 ``backend/data/*_repo.py``
同模式：``self.db = get_database()``，测试 fixture 换 DB 后自动生效。

时间统一为 Unix 毫秒 INTEGER（与 ``orch_lanes.created_at`` 同口径）。
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from backend.data.database import get_database
from backend.orchestration.fact_ledger import (
    DECISION_CONTEST,
    DECISION_IDEMPOTENT,
    DECISION_SUPERSEDE,
    FACT_STATUSES,
    STATUS_ACTIVE,
    STATUS_CONTESTED,
    STATUS_RETRACTED,
    STATUS_SUPERSEDED,
    Fact,
    FactDecision,
    decide,
)

#: ``(scope, subject, predicate, valid_from)`` 唯一约束冲突时的顺延重试次数
_MAX_VALID_FROM_RETRIES = 5


def _row_to_fact(row: object) -> Fact:
    """数据库行 → ``Fact``。"""
    return Fact(
        fact_id=row["fact_id"],  # type: ignore[index]
        scope=row["scope"],  # type: ignore[index]
        subject=row["subject"],  # type: ignore[index]
        predicate=row["predicate"],  # type: ignore[index]
        value=row["value"],  # type: ignore[index]
        source=row["source"],  # type: ignore[index]
        confidence=float(row["confidence"]),  # type: ignore[index]
        status=row["status"],  # type: ignore[index]
        valid_from=int(row["valid_from"]),  # type: ignore[index]
        valid_to=(
            int(row["valid_to"]) if row["valid_to"] is not None else None  # type: ignore[index]
        ),
        superseded_by=row["superseded_by"],  # type: ignore[index]
        created_at=int(row["created_at"]),  # type: ignore[index]
    )


class FactLedgerRepository:
    """SQLite-backed ``orch_facts`` storage。"""

    def __init__(self) -> None:
        self.db = get_database()

    # ---------- 读 ----------

    def get(self, fact_id: str) -> Optional[Fact]:
        """按 ID 取单条事实。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM orch_facts WHERE fact_id = ?", (fact_id,))
        row = cursor.fetchone()
        return _row_to_fact(row) if row else None

    def find_active(
        self, scope: str, subject: str, predicate: str
    ) -> List[Fact]:
        """取同 ``(scope, subject, predicate)`` 下仍 active 的事实。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT * FROM orch_facts
            WHERE scope = ? AND subject = ? AND predicate = ? AND status = ?
            ORDER BY valid_from DESC
            """,
            (scope, subject, predicate, STATUS_ACTIVE),
        )
        return [_row_to_fact(row) for row in cursor.fetchall()]

    def list_facts(
        self,
        scope: Optional[str] = None,
        subject: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Fact], int]:
        """按条件分页查询，返回 ``(本页事实, 命中总数)``。"""
        where, params = self._build_filters(scope, subject, status)
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM orch_facts" + where, params)
        total = int(cursor.fetchone()[0])
        cursor.execute(
            "SELECT * FROM orch_facts"
            + where
            + " ORDER BY created_at DESC, fact_id DESC LIMIT ? OFFSET ?",
            tuple(params) + (limit, offset),
        )
        return [_row_to_fact(row) for row in cursor.fetchall()], total

    def stats(self, scope: Optional[str] = None) -> Dict[str, int]:
        """按状态聚合统计。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        if scope:
            cursor.execute(
                "SELECT status, COUNT(*) FROM orch_facts WHERE scope = ? GROUP BY status",
                (scope,),
            )
        else:
            cursor.execute("SELECT status, COUNT(*) FROM orch_facts GROUP BY status")
        counts: Dict[str, int] = {name: 0 for name in FACT_STATUSES}
        total = 0
        for row in cursor.fetchall():
            count = int(row[1])
            counts[str(row[0])] = count
            total += count
        counts["total"] = total
        return counts

    # ---------- 写 ----------

    def insert(self, fact: Fact) -> Fact:
        """插入事实。

        ``(scope, subject, predicate, valid_from)`` 唯一约束冲突时顺延
        ``valid_from`` 1ms 重试 —— 同毫秒内连续入账是常态（一次侦察产出
        多条事实）。
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        valid_from = fact.valid_from
        for _ in range(_MAX_VALID_FROM_RETRIES):
            try:
                cursor.execute(
                    """
                    INSERT INTO orch_facts
                    (fact_id, scope, subject, predicate, value, source, confidence,
                     status, valid_from, valid_to, superseded_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fact.fact_id,
                        fact.scope,
                        fact.subject,
                        fact.predicate,
                        fact.value,
                        fact.source,
                        fact.confidence,
                        fact.status,
                        valid_from,
                        fact.valid_to,
                        fact.superseded_by,
                        fact.created_at,
                    ),
                )
                conn.commit()
                return replace(fact, valid_from=valid_from)
            except sqlite3.IntegrityError:
                conn.rollback()
                valid_from += 1
        raise sqlite3.IntegrityError(
            "orch_facts 唯一约束冲突：valid_from 顺延 "
            f"{_MAX_VALID_FROM_RETRIES} 次后仍失败"
        )

    def set_status(
        self,
        fact_id: str,
        status: str,
        valid_to: Optional[int] = None,
        superseded_by: Optional[str] = None,
    ) -> bool:
        """更新事实状态。

        ``valid_to`` / ``superseded_by`` 为 ``None`` 时**不覆盖**既有值
        （contested 场景需保留原有 ``valid_to``）。
        """
        sets = ["status = ?"]
        params: List[object] = [status]
        if valid_to is not None:
            sets.append("valid_to = ?")
            params.append(valid_to)
        if superseded_by is not None:
            sets.append("superseded_by = ?")
            params.append(superseded_by)
        params.append(fact_id)
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE orch_facts SET " + ", ".join(sets) + " WHERE fact_id = ?",
            tuple(params),
        )
        conn.commit()
        return cursor.rowcount > 0

    def retract(self, fact_id: str, now_ms: int) -> bool:
        """软失效一条事实（``status='retracted'`` + 写 ``valid_to``）。"""
        return self.set_status(fact_id, STATUS_RETRACTED, valid_to=now_ms)

    def record(self, candidate: Fact) -> Tuple[FactDecision, Fact]:
        """按 ``decide`` 语义写入候选事实，返回 ``(判定, 实际存储的事实)``。

        - idempotent：不写库，返回既有事实
        - supersede：旧事实置 superseded（``superseded_by`` 指向新事实），写入新事实
        - contest：旧事实与新事实均置 contested（不自动取代）
        - create：直接写入新事实
        """
        existing = self.find_active(
            candidate.scope, candidate.subject, candidate.predicate
        )
        decision = decide(existing, candidate)
        if decision.kind == DECISION_IDEMPOTENT:
            stored = self.get(decision.fact_id)
            if stored is None:  # pragma: no cover — 既有事实刚被并发删除
                stored = self.insert(candidate)
            return decision, stored
        if decision.kind == DECISION_SUPERSEDE:
            for fact_id in decision.conflict_ids:
                self.set_status(
                    fact_id,
                    STATUS_SUPERSEDED,
                    valid_to=candidate.valid_from,
                    superseded_by=candidate.fact_id,
                )
            return decision, self.insert(candidate)
        if decision.kind == DECISION_CONTEST:
            for fact_id in decision.conflict_ids:
                self.set_status(fact_id, STATUS_CONTESTED)
            return decision, self.insert(replace(candidate, status=STATUS_CONTESTED))
        return decision, self.insert(candidate)

    # ---------- 内部 ----------

    @staticmethod
    def _build_filters(
        scope: Optional[str],
        subject: Optional[str],
        status: Optional[str],
    ) -> Tuple[str, Tuple[object, ...]]:
        """构造 WHERE 片段（片段来自固定集合，值全部走参数绑定）。"""
        clauses: List[str] = []
        params: List[object] = []
        if scope:
            clauses.append("scope = ?")
            params.append(scope)
        if subject:
            clauses.append("subject = ?")
            params.append(subject)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if not clauses:
            return "", ()
        return " WHERE " + " AND ".join(clauses), tuple(params)


def new_fact_id() -> str:
    """生成事实 ID（uuid4 hex，带 ``fact-`` 前缀便于日志辨认）。"""
    return "fact-" + uuid.uuid4().hex


__all__ = ["FactLedgerRepository", "new_fact_id"]
