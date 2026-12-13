# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v35：service_leases —— 多实例服务租约表。

Phase 3 调度 leader lease：多个后端实例共享同一 SQLite 时，只有持有
``scheduler`` 租约的实例启动 APScheduler / WakeScheduler / ReviewQueue
并执行"进程崩溃"类启动恢复；其它实例以 API-only follower 运行，靠租约
过期（leader 崩溃后 TTL 90s）接管。

时间列为 UTC ISO 8601 字符串（与全库其余时间列一致）；租约有效性由
应用层比较，迁移只负责建表。
"""

from __future__ import annotations

from typing import Any


def _v35_service_leases(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS service_leases (
            lease_name TEXT PRIMARY KEY,
            holder_id TEXT NOT NULL,
            heartbeat_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_service_leases_expires "
        "ON service_leases(expires_at)"
    )
    conn.commit()
