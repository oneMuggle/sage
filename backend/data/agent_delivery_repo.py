"""后台子代理结果持久交付账本（P1-1，2026-12-09）。

此前后台子代理的完成结果只进主 agent 的内存系统提示队列：注入窗口关闭
或进程重启即丢失（JobRegistry 只有 result_summary）。本仓储提供
write-ahead 落库 + pending 补达：

- ``record``：完成/失败/取消先落库（唯一键 ``(session_id, handle_id, kind)``
  去重，重复记录为 no-op）；
- ``list_pending``：补达读侧，按 created_at 升序、默认最多 10 条；
- ``mark_delivered`` / ``mark_dropped``：投递状态迁移。

表由迁移 v42 创建；本仓储假定表存在，只做 CRUD。异常向上抛，调用方降级。
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import List, Optional

from backend.data.database import _SQLITE_LOCK, get_database

logger = logging.getLogger(__name__)

#: 补达读侧默认上限（每轮最多补达 10 条，其余留待下一轮）。
DEFAULT_PENDING_LIMIT = 10


@dataclass(frozen=True)
class AgentDelivery:
    """一条后台子代理交付记录。"""

    delivery_id: str
    session_id: str
    stream_id: Optional[str]
    handle_id: str
    job_id: Optional[str]
    kind: str
    description: str
    content: str
    status: str
    created_at: int
    delivered_at: Optional[int]

    @property
    def is_pending(self) -> bool:
        return self.status == "pending"


def _row_to_delivery(row) -> AgentDelivery:
    return AgentDelivery(
        delivery_id=row["delivery_id"],
        session_id=row["session_id"],
        stream_id=row["stream_id"],
        handle_id=row["handle_id"],
        job_id=row["job_id"],
        kind=row["kind"],
        description=row["description"],
        content=row["content"],
        status=row["status"],
        created_at=row["created_at"],
        delivered_at=row["delivered_at"],
    )


class AgentDeliveryRepository:
    """``agent_deliveries`` 追加写 + pending 查询。"""

    def __init__(self) -> None:
        self.db = get_database()

    def record(
        self,
        *,
        session_id: str,
        handle_id: str,
        kind: str,
        description: str,
        content: str,
        stream_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> Optional[str]:
        """写入一条交付记录；唯一键冲突返回 None（幂等 no-op）。

        成功返回 ``delivery_id``，调用方据此在注入成功后标记 delivered。
        """
        delivery_id = f"adl-{uuid.uuid4().hex[:16]}"
        now_ms = int(time.time() * 1000)
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO agent_deliveries (
                    delivery_id, session_id, stream_id, handle_id, job_id,
                    kind, description, content, status, created_at,
                    delivered_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, NULL)
                """,
                (
                    delivery_id,
                    session_id,
                    stream_id,
                    handle_id,
                    job_id,
                    kind,
                    description,
                    content,
                    now_ms,
                ),
            )
            conn.commit()
        return delivery_id if cursor.rowcount > 0 else None

    def list_pending(
        self, session_id: str, limit: int = DEFAULT_PENDING_LIMIT
    ) -> List[AgentDelivery]:
        """该会话未投递的记录（旧 → 新，最多 ``limit`` 条）。"""
        safe_limit = max(1, min(int(limit), 100))
        rows = self.db.get_connection().execute(
            "SELECT * FROM agent_deliveries "
            "WHERE session_id = ? AND status = 'pending' "
            "ORDER BY created_at ASC LIMIT ?",
            (session_id, safe_limit),
        ).fetchall()
        return [_row_to_delivery(row) for row in rows]

    def get_by_handle(
        self, session_id: str, handle_id: str, kind: str
    ) -> Optional[AgentDelivery]:
        """按幂等键 (session_id, handle_id, kind) 查记录；不存在返回 None（P2-X）。"""
        row = self.db.get_connection().execute(
            "SELECT * FROM agent_deliveries "
            "WHERE session_id = ? AND handle_id = ? AND kind = ?",
            (session_id, handle_id, kind),
        ).fetchone()
        return _row_to_delivery(row) if row is not None else None

    def mark_delivered(self, delivery_id: str) -> None:
        """投递成功 → delivered（幂等）。"""
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                "UPDATE agent_deliveries SET status = 'delivered', "
                "delivered_at = ? WHERE delivery_id = ? AND status = 'pending'",
                (int(time.time() * 1000), delivery_id),
            )
            conn.commit()

    def mark_dropped(self, delivery_id: str) -> None:
        """主动丢弃（如过期/不再相关）→ dropped（幂等）。"""
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                "UPDATE agent_deliveries SET status = 'dropped' "
                "WHERE delivery_id = ? AND status = 'pending'",
                (delivery_id,),
            )
            conn.commit()


__all__ = [
    "AgentDelivery",
    "AgentDeliveryRepository",
    "DEFAULT_PENDING_LIMIT",
]
