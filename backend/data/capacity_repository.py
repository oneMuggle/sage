# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""容量组仓储（O10）。

持久化两类数据：

- ``capacity_group_specs``：容量规格（组总额 + 组内子通道预留）；
- ``capacity_leases``：运行期占用租约（带 TTL，跨进程共享）。

准入判定在 ``BEGIN IMMEDIATE`` 事务内完成——"读在用数 + 写租约"必须是
原子的，否则两个进程会同时看到还有空槽而双双准入，超出组预留。

时间列为 UTC ISO 8601 字符串（``YYYY-MM-DDTHH:MM:SS.ffffff+00:00``）。
"""

from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, Dict, Iterator, Optional, Tuple

from backend.data.database import _SQLITE_LOCK, get_database
from backend.domain.capacity import DEFAULT_GROUP_SPECS, LANE_KEY_GROUP_TOTAL
from backend.domain.time_utils import utc_now

logger = logging.getLogger(__name__)

#: 准入被拒的原因码。
DENY_GLOBAL_BUDGET = "global_budget_exhausted"
DENY_GROUP_EXHAUSTED = "group_exhausted"
DENY_LANE_EXHAUSTED = "lane_exhausted"

#: 默认租约 TTL（秒）；到期未续约视为持主进程已消失。
DEFAULT_LEASE_TTL_SECONDS = 300.0


def _lane_reservation(group_spec: Dict[str, int], lane_key: str) -> int:
    """某通道的预留槽数。

    规格表用 ``lane_key=''`` 表示「组总额」行，而运行期的**默认通道**同样用空串
    表示——两者必须区分，否则默认通道会误取组总额当自己的预留，共享池随之算错。
    因此：默认通道（空串）没有自己的预留槽，只能走组内共享池；具名子通道
    （如 ``evolution/heavy``）的预留从组总额中扣除，兄弟通道不可借用。
    """
    if lane_key == LANE_KEY_GROUP_TOTAL:
        return 0
    return int(group_spec.get(lane_key, 0))


class CapacityRepository:
    """容量规格 + 租约的 SQLite 仓储。"""

    def __init__(self, db: Optional[Any] = None) -> None:
        self.db = db or get_database()

    # ─── 事务 ────────────────────────────────────────────────────────

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        """BEGIN IMMEDIATE 事务：整个事务期间持有共享 SQLite 锁。

        与 ``OffPeakRepository._transaction`` 同款：连接是全库共享的单连接，
        事务跨越多个语句时必须持锁，否则其他线程的单条语句会插入/提前提交
        本事务。
        """
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "capacity transactions require an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    # ─── 规格 ────────────────────────────────────────────────────────

    def load_specs(self) -> Dict[str, Dict[str, int]]:
        """返回 ``group → {lane_key: reserved_slots}``。

        DB 中已存在的组以 DB 为准；缺失的组回落到域层默认规格（表刚建、
        尚未写入默认行时也能工作）。
        """
        specs: Dict[str, Dict[str, int]] = {}
        try:
            conn = self.db.get_connection()
            rows = conn.execute(
                "SELECT group_key, lane_key, reserved_slots FROM capacity_group_specs"
            ).fetchall()
        except Exception:  # noqa: BLE001 — 表缺失等异常交由调用方 fail-open
            logger.debug("capacity specs query failed", exc_info=True)
            rows = []

        for row in rows:
            group_key = row["group_key"]
            specs.setdefault(group_key, {})[row["lane_key"]] = int(row["reserved_slots"])

        for group_key, lane_key, reserved in DEFAULT_GROUP_SPECS:
            group_spec = specs.setdefault(group_key, {})
            group_spec.setdefault(lane_key, int(reserved))
        return specs

    def total_budget(self) -> int:
        """全局总预算 = 各组预留槽之和。"""
        specs = self.load_specs()
        total = 0
        for group_spec in specs.values():
            total += int(group_spec.get(LANE_KEY_GROUP_TOTAL, 0))
        return total

    # ─── 租约 ────────────────────────────────────────────────────────

    def acquire(
        self,
        group: str,
        lane: str,
        holder: str,
        ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """原子地尝试占用一个槽位。

        返回 ``(租约行, None)`` 或 ``(None, 拒绝原因码)``。

        准入规则（组 G / 通道 L）：

        - 组总额 ``T_G`` 来自 ``lane_key=''`` 的规格行；
        - 子通道预留 ``r_L`` 从 ``T_G`` 中扣除，兄弟通道**不可借用**；
        - 通道 L 的可用量 = 自身预留 + 组内共享池 ``S_G = T_G - Σ r_L``；
        - 共享池在组内所有通道间共享，先到先得。
        """
        now = utc_now()
        expires_at = now + timedelta(seconds=float(ttl_seconds))
        lease_id = f"lease-{uuid.uuid4().hex[:12]}"

        with self._transaction() as conn:
            self._purge_expired(conn, now)
            specs = self._load_specs_conn(conn)
            in_use_by_lane = self._in_use_by_lane(conn, group, now)
            global_in_use = self._global_in_use(conn, now)

            group_spec = specs.get(group, {})
            total_budget = sum(
                int(spec.get(LANE_KEY_GROUP_TOTAL, 0)) for spec in specs.values()
            )
            denial = self._evaluate_admission(
                group_spec,
                in_use_by_lane,
                lane,
                global_in_use=global_in_use,
                total_budget=total_budget,
            )
            if denial is not None:
                return None, denial

            conn.execute(
                "INSERT INTO capacity_leases "
                "(lease_id, group_key, lane_key, holder, acquired_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    lease_id,
                    group,
                    lane,
                    holder,
                    now.isoformat(),
                    expires_at.isoformat(),
                ),
            )
            return (
                {
                    "lease_id": lease_id,
                    "group_key": group,
                    "lane_key": lane,
                    "holder": holder,
                    "acquired_at": now.isoformat(),
                    "expires_at": expires_at.isoformat(),
                },
                None,
            )

    def renew(
        self,
        lease_id: str,
        ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
    ) -> bool:
        """续约；租约不存在或已过期时返回 False（持主需重新准入）。"""
        now = utc_now()
        expires_at = now + timedelta(seconds=float(ttl_seconds))
        conn = self.db.get_connection()
        cursor = conn.execute(
            "UPDATE capacity_leases SET expires_at = ? "
            "WHERE lease_id = ? AND expires_at > ?",
            (expires_at.isoformat(), lease_id, now.isoformat()),
        )
        conn.commit()
        return cursor.rowcount > 0

    def release(self, lease_id: str) -> None:
        """释放租约（幂等；失败只记日志）。"""
        try:
            conn = self.db.get_connection()
            conn.execute("DELETE FROM capacity_leases WHERE lease_id = ?", (lease_id,))
            conn.commit()
        except Exception:  # noqa: BLE001 — 释放失败只记日志
            logger.debug("capacity lease release failed", exc_info=True)

    def status(self, group: str) -> Dict[str, Any]:
        """返回某组占用快照（诊断用）。"""
        now = utc_now()
        conn = self.db.get_connection()
        specs = self.load_specs()
        group_spec = specs.get(group, {})
        in_use_by_lane = self._in_use_by_lane(conn, group, now)
        lane_reservations = {
            key: int(value)
            for key, value in group_spec.items()
            if key != LANE_KEY_GROUP_TOTAL
        }
        total_budget = sum(
            int(spec.get(LANE_KEY_GROUP_TOTAL, 0)) for spec in specs.values()
        )
        return {
            "group": group,
            "reserved_slots": int(group_spec.get(LANE_KEY_GROUP_TOTAL, 0)),
            "lane_reservations": lane_reservations,
            "in_use": sum(in_use_by_lane.values()),
            "in_use_by_lane": dict(in_use_by_lane),
            "total_budget": total_budget,
            "global_in_use": self._global_in_use(conn, now),
        }

    def active_leases(self) -> Dict[str, Any]:
        """返回全部未过期租约（诊断用）。"""
        now = utc_now()
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT lease_id, group_key, lane_key, holder, acquired_at, expires_at "
            "FROM capacity_leases WHERE expires_at > ? ORDER BY acquired_at",
            (now.isoformat(),),
        ).fetchall()
        return {
            "leases": [dict(row) for row in rows],
            "total_budget": self.total_budget(),
        }

    # ─── 内部 ────────────────────────────────────────────────────────

    @staticmethod
    def _evaluate_admission(
        group_spec: Dict[str, int],
        in_use_by_lane: Dict[str, int],
        lane: str,
        *,
        global_in_use: int,
        total_budget: int,
    ) -> Optional[str]:
        """准入判定（纯函数）：返回拒绝原因码，``None`` 表示准入。

        规则：

        - 全局预算：在用总数达到 ``total_budget`` 时一律拒绝；
        - 通道 L 的预留 ``r_L`` **不可被兄弟借用**：L 在用数 < ``r_L`` 时可占用
          自己的预留；
        - 组内共享池 ``S_G = T_G - Σ r_L`` 由组内所有通道共享，先到先得；
          通道超出自身预留的部分计入共享池占用。
        """
        if total_budget > 0 and global_in_use >= total_budget:
            return DENY_GLOBAL_BUDGET
        group_total = int(group_spec.get(LANE_KEY_GROUP_TOTAL, 0))
        lane_reserved = _lane_reservation(group_spec, lane)
        shared_pool = max(
            0,
            group_total
            - sum(
                int(value)
                for key, value in group_spec.items()
                if key != LANE_KEY_GROUP_TOTAL
            ),
        )
        used_shared = sum(
            max(0, count - _lane_reservation(group_spec, key))
            for key, count in in_use_by_lane.items()
        )
        if lane_reserved > 0:
            if int(in_use_by_lane.get(lane, 0)) < lane_reserved:
                return None
            return None if used_shared < shared_pool else DENY_LANE_EXHAUSTED
        return None if used_shared < shared_pool else DENY_GROUP_EXHAUSTED

    def can_acquire(self, group: str, lane: str = "") -> Optional[bool]:
        """当前是否还能占用一个槽位（只读近似判断）。

        返回 ``True``/``False``；数据库不可用时返回 ``None``（状态未知）。
        注意：这是**快照**判断，不含事务原子性——真正的准入仍以 ``acquire``
        的事务结果为准。
        """
        try:
            now = utc_now()
            conn = self.db.get_connection()
            specs = self._load_specs_conn(conn)
            in_use_by_lane = self._in_use_by_lane(conn, group, now)
            global_in_use = self._global_in_use(conn, now)
        except Exception:  # noqa: BLE001 — 诊断失败交由调用方 fail-open
            logger.debug("capacity can_acquire query failed", exc_info=True)
            return None
        total_budget = sum(
            int(spec.get(LANE_KEY_GROUP_TOTAL, 0)) for spec in specs.values()
        )
        denial = self._evaluate_admission(
            specs.get(group, {}),
            in_use_by_lane,
            lane,
            global_in_use=global_in_use,
            total_budget=total_budget,
        )
        return denial is None

    @staticmethod
    def _load_specs_conn(conn: Any) -> Dict[str, Dict[str, int]]:
        """在事务内读取规格（避免二次查询带来的竞态）。"""
        specs: Dict[str, Dict[str, int]] = {}
        rows = conn.execute(
            "SELECT group_key, lane_key, reserved_slots FROM capacity_group_specs"
        ).fetchall()
        for row in rows:
            group_key = row["group_key"]
            specs.setdefault(group_key, {})[row["lane_key"]] = int(row["reserved_slots"])
        for group_key, lane_key, reserved in DEFAULT_GROUP_SPECS:
            specs.setdefault(group_key, {}).setdefault(lane_key, int(reserved))
        return specs

    @staticmethod
    def _in_use_by_lane(conn: Any, group: str, now: Any) -> Dict[str, int]:
        """某组各通道的未过期租约数。"""
        rows = conn.execute(
            "SELECT lane_key, COUNT(*) AS n FROM capacity_leases "
            "WHERE group_key = ? AND expires_at > ? GROUP BY lane_key",
            (group, now.isoformat()),
        ).fetchall()
        return {row["lane_key"]: int(row["n"]) for row in rows}

    @staticmethod
    def _global_in_use(conn: Any, now: Any) -> int:
        """全部未过期租约数。"""
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM capacity_leases WHERE expires_at > ?",
            (now.isoformat(),),
        ).fetchone()
        return int(row["n"]) if row else 0

    @staticmethod
    def _purge_expired(conn: Any, now: Any) -> None:
        """清理过期租约（进程崩溃后的自然回收）。"""
        conn.execute(
            "DELETE FROM capacity_leases WHERE expires_at <= ?", (now.isoformat(),)
        )


__all__ = [
    "DEFAULT_LEASE_TTL_SECONDS",
    "DENY_GLOBAL_BUDGET",
    "DENY_GROUP_EXHAUSTED",
    "DENY_LANE_EXHAUSTED",
    "CapacityRepository",
]
