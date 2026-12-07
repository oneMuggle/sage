# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""容量组协调器（O10）。

把"还能不能再起一个后台子系统"这件事从各处散落的 if 判断收敛到一处：

- ``acquire(group, lane)``：原子占用一个槽位，拿不到就返回拒绝原因；
- ``release(lease)``：释放；
- ``renew(lease)``：续约（长任务靠它防止 TTL 到期被回收）；
- ``status(group)`` / ``snapshot()``：诊断视图。

设计要点：

- **预留不可借用**：组内子通道（如 ``evolution/heavy``）的预留槽从组总额中
  扣除，兄弟通道用不了；组与组之间同样互不借用。
- **DB 不可用时 fail-open**：容量是保护措施，不是业务正确性的前提。数据库
  不可用时放行（``untracked=True``），避免数据库故障连带后台任务全部停摆。
- **跨进程安全**：准入判定与写租约在同一 ``BEGIN IMMEDIATE`` 事务内完成，
  租约本身落库并带 TTL，进程崩溃后租约自然过期释放。

单例见 ``get_capacity_coordinator()``。
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Tuple

from backend.data.capacity_repository import (
    DEFAULT_LEASE_TTL_SECONDS,
    DENY_GLOBAL_BUDGET,
    DENY_GROUP_EXHAUSTED,
    DENY_LANE_EXHAUSTED,
    CapacityRepository,
)
from backend.domain.capacity import (
    CapacityDenial,
    CapacityGroup,
    CapacityLease,
    CapacityStatus,
)
from backend.domain.time_utils import utc_now

logger = logging.getLogger(__name__)

#: 拒绝原因码 → 可读说明。
DENIAL_DETAILS = {
    DENY_GLOBAL_BUDGET: "全局后台总预算已满",
    DENY_GROUP_EXHAUSTED: "容量组预留槽已满（兄弟组不可借用）",
    DENY_LANE_EXHAUSTED: "容量组内通道预留槽已满",
}


def _default_holder() -> str:
    """本进程的占用者标识（诊断用）。"""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _parse_iso(value: Any) -> datetime:
    """解析仓储返回的 ISO 时间串；失败时退回当前时间。"""
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return utc_now()


class CapacityCoordinator:
    """容量组准入协调器。"""

    def __init__(
        self,
        repository: Optional[CapacityRepository] = None,
        ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
        holder: Optional[str] = None,
    ) -> None:
        self._repository = repository
        self.ttl_seconds = float(ttl_seconds)
        self.holder = holder or _default_holder()
        #: 本进程持有的租约（lease_id → lease），供心跳续约。
        self._leases: Dict[str, CapacityLease] = {}
        self._renewer_thread: Optional[threading.Thread] = None
        self._renewer_stop: Optional[threading.Event] = None

    # ─── 仓储 ────────────────────────────────────────────────────────

    @property
    def repository(self) -> CapacityRepository:
        """惰性获取仓储（避免模块导入期就要求数据库已初始化）。"""
        if self._repository is None:
            self._repository = CapacityRepository()
        return self._repository

    # ─── 准入 ────────────────────────────────────────────────────────

    def acquire(
        self,
        group: str,
        lane: str = "",
        holder: Optional[str] = None,
    ) -> Tuple[Optional[CapacityLease], Optional[CapacityDenial]]:
        """尝试占用一个槽位。

        返回 ``(租约, None)`` 或 ``(None, 拒绝原因)``。数据库不可用时
        fail-open：返回一个未落库的租约（``untracked=True``）。
        """
        holder_id = holder or self.holder
        try:
            row, denial = self.repository.acquire(
                group, lane, holder_id, ttl_seconds=self.ttl_seconds
            )
        except Exception:  # noqa: BLE001 — 容量是保护措施，DB 故障时放行
            logger.warning(
                "capacity acquire failed (group=%s lane=%s) — fail-open",
                group,
                lane,
                exc_info=True,
            )
            now = utc_now()
            return (
                CapacityLease(
                    lease_id=f"untracked-{uuid.uuid4().hex[:12]}",
                    group=group,
                    lane=lane,
                    holder=holder_id,
                    acquired_at=now,
                    expires_at=now,
                    untracked=True,
                ),
                None,
            )

        if row is None:
            reason = denial or DENY_GROUP_EXHAUSTED
            return None, CapacityDenial(
                group=group,
                lane=lane,
                reason=reason,
                detail=DENIAL_DETAILS.get(reason),
            )

        lease = CapacityLease(
            lease_id=str(row["lease_id"]),
            group=str(row["group_key"]),
            lane=str(row["lane_key"]),
            holder=str(row["holder"]),
            acquired_at=_parse_iso(row["acquired_at"]),
            expires_at=_parse_iso(row["expires_at"]),
        )
        self._leases[lease.lease_id] = lease
        self._ensure_renewer()
        return lease, None

    def release(self, lease: Optional[CapacityLease]) -> None:
        """释放租约（幂等；``None`` 与未落库租约直接忽略）。"""
        if lease is None or lease.untracked:
            return
        self._leases.pop(lease.lease_id, None)
        try:
            self.repository.release(lease.lease_id)
        except Exception:  # noqa: BLE001 — 释放失败只记日志
            logger.debug("capacity release failed", exc_info=True)

    def renew(self, lease: Optional[CapacityLease]) -> bool:
        """续约；未落库的租约恒为 True（无需续约）。"""
        if lease is None or lease.untracked:
            return True
        try:
            return self.repository.renew(lease.lease_id, ttl_seconds=self.ttl_seconds)
        except Exception:  # noqa: BLE001 — 续约失败只记日志
            logger.debug("capacity renew failed", exc_info=True)
            return False

    @contextmanager
    def slot(
        self,
        group: str,
        lane: str = "",
        holder: Optional[str] = None,
    ) -> Iterator[Tuple[Optional[CapacityLease], Optional[CapacityDenial]]]:
        """上下文管理器：拿不到槽位时以 ``(None, denial)`` 交还调用方。"""
        lease, denial = self.acquire(group, lane, holder=holder)
        try:
            yield lease, denial
        finally:
            self.release(lease)

    # ─── 诊断 ────────────────────────────────────────────────────────

    def status(self, group: str) -> CapacityStatus:
        """返回某组的占用快照。"""
        try:
            raw = self.repository.status(group)
        except Exception:  # noqa: BLE001 — 诊断失败不应影响主流程
            logger.debug("capacity status query failed", exc_info=True)
            return CapacityStatus(group=group, reserved_slots=0)
        return CapacityStatus(
            group=str(raw["group"]),
            reserved_slots=int(raw["reserved_slots"]),
            lane_reservations=dict(raw["lane_reservations"]),
            in_use=int(raw["in_use"]),
            in_use_by_lane=dict(raw["in_use_by_lane"]),
            total_budget=int(raw["total_budget"]),
            global_in_use=int(raw["global_in_use"]),
        )

    def has_capacity(self, group: str, lane: str = "") -> Optional[bool]:
        """该组（或组内通道）是否还有空槽。

        返回 ``True``/``False``；数据库不可用（状态未知）时返回 ``None``，
        调用方据此"不因容量拒绝任务"。
        """
        try:
            return self.repository.can_acquire(group, lane)
        except Exception:  # noqa: BLE001 — 诊断失败不应影响主流程
            logger.debug("capacity status query failed", exc_info=True)
            return None

    def snapshot(self) -> Dict[str, Any]:
        """返回全部容量组的诊断快照。"""
        statuses: List[Dict[str, Any]] = [
            self.status(group.value).to_dict() for group in CapacityGroup
        ]
        try:
            active = self.repository.active_leases()
        except Exception:  # noqa: BLE001 — 诊断失败不应影响主流程
            active = {"leases": [], "total_budget": 0}
        return {
            "groups": statuses,
            "leases": active.get("leases", []),
            "total_budget": active.get("total_budget", 0),
            "local_lease_count": len(self._leases),
        }

    # ─── 续约心跳 ────────────────────────────────────────────────────

    def _ensure_renewer(self) -> None:
        """按需启动续约心跳。

        用**守护线程**而非 asyncio 任务：容量租约的持有者既有事件循环里的
        协程（闲时派发），也有工作线程（进化任务、审阅队列 worker），线程
        方案对两者都成立。
        """
        thread = self._renewer_thread
        if thread is not None and thread.is_alive():
            return
        stop_event = threading.Event()
        self._renewer_stop = stop_event
        thread = threading.Thread(
            target=self._renew_loop,
            name="capacity-lease-renewer",
            daemon=True,
        )
        thread.start()
        self._renewer_thread = thread

    def _renew_loop(self) -> None:
        """周期性续约本进程持有的全部租约。"""
        interval = max(5.0, self.ttl_seconds / 3.0)
        stop_event = self._renewer_stop
        while stop_event is not None and not stop_event.wait(interval):
            for lease_id, lease in list(self._leases.items()):
                if not self.renew(lease):
                    logger.warning(
                        "capacity lease expired (group=%s lane=%s)",
                        lease.group,
                        lease.lane,
                    )
                    self._leases.pop(lease_id, None)

    def stop(self) -> None:
        """停心跳并释放本进程全部租约（关停用）。"""
        stop_event = self._renewer_stop
        self._renewer_stop = None
        if stop_event is not None:
            stop_event.set()
        thread = self._renewer_thread
        self._renewer_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        for lease in list(self._leases.values()):
            self.release(lease)


_coordinator: Optional[CapacityCoordinator] = None


def get_capacity_coordinator() -> CapacityCoordinator:
    """获取全局容量协调器单例。"""
    global _coordinator
    if _coordinator is None:
        _coordinator = CapacityCoordinator()
    return _coordinator


def reset_capacity_coordinator() -> None:
    """重置单例（测试用）。"""
    global _coordinator
    _coordinator = None


__all__ = [
    "DENIAL_DETAILS",
    "CapacityCoordinator",
    "get_capacity_coordinator",
    "reset_capacity_coordinator",
]
