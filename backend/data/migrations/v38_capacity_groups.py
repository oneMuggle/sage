# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v38：容量组与预留槽（批次 2C，O10）。

把此前各自为政的后台子系统（闲时任务 / 进化任务 / 审阅队列 / 记忆提取）
纳入统一的容量组：每组有自己的预留槽，兄弟组不可借用；组内可再切子通道
（如 ``evolution/heavy``），子通道的预留从组总额中扣除。

- ``capacity_group_specs``：容量规格。``lane_key=''`` 的行表示组总额
  （预留槽）；``lane_key`` 非空的行表示组内子通道的预留（从组总额扣除）。
- ``capacity_leases``：运行期占用租约，按 ``(group_key, lane_key)`` 统计在用；
  每条租约有 TTL，持主进程需定期续约（进程崩溃后租约自然过期释放）。

时间列为 UTC ISO 8601 字符串（``YYYY-MM-DDTHH:MM:SS.ffffff+00:00``），
与应用层其余时间列一致；字符串比较等价于时间比较。

幂等：CREATE TABLE IF NOT EXISTS + INSERT OR IGNORE 默认规格。
"""

from __future__ import annotations

from typing import Any

from backend.domain.capacity import DEFAULT_GROUP_SPECS


def _v38_capacity_groups(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS capacity_group_specs (
            group_key TEXT NOT NULL,
            lane_key TEXT NOT NULL,
            reserved_slots INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (group_key, lane_key)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS capacity_leases (
            lease_id TEXT PRIMARY KEY,
            group_key TEXT NOT NULL,
            lane_key TEXT NOT NULL,
            holder TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_capacity_leases_group "
        "ON capacity_leases(group_key, lane_key)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_capacity_leases_expires "
        "ON capacity_leases(expires_at)"
    )

    from backend.utils.timezones import utc_now

    now_iso = utc_now().isoformat()
    for group_key, lane_key, reserved_slots in DEFAULT_GROUP_SPECS:
        cursor.execute(
            "INSERT OR IGNORE INTO capacity_group_specs "
            "(group_key, lane_key, reserved_slots, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (group_key, lane_key, int(reserved_slots), now_iso),
        )
    conn.commit()
