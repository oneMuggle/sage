# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""多实例调度 leader lease（任务系统 Phase 3）。

多个后端实例共享同一 SQLite 时，只有持有 ``scheduler`` 租约的实例启动
APScheduler / WakeScheduler / ReviewQueue 并执行"进程崩溃"类启动恢复；
其余实例以 API-only follower 运行。leader 崩溃后，follower 在租约过期
（TTL 90s）后接管。

为什么用 SQLite 租约而不是文件锁：sage 同时发布 Windows（Win7 LTS）与
POSIX 桌面端，OS 文件锁需要分平台实现；SQLite 租约与全库任务认领
（claim_running / lease_expires_at）语义一致、可单测、跨平台一致。

时间列为 UTC ISO 8601 字符串（``YYYY-MM-DDTHH:MM:SS.ffffff+00:00``），
同进程生成的格式一致，字符串比较等价于时间比较。
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from contextlib import suppress
from datetime import timedelta
from typing import Any, Callable, Dict, Optional

from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: 默认租约名——调度执行权。
DEFAULT_LEASE_NAME = "scheduler"

#: 租约有效期（秒）；leader 崩溃后最长等待这么久才允许接管。
DEFAULT_TTL_SECONDS = 90.0

#: leader 心跳续约间隔（秒）。
DEFAULT_HEARTBEAT_SECONDS = 30.0

#: follower 尝试接管（acquire）的轮询间隔（秒）。
LEADER_RETRY_SECONDS = 30.0


def _default_instance_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class LeaderLease:
    """基于 ``service_leases`` 表的服务租约。

    - ``try_acquire``：无持主 / 自己已是持主 / 原持主已过期 → 抢占成功；
    - ``renew``：仅当前持主且租约未过期时续约；
    - ``release``：正常退出时立即释放，避免 follower 等满 TTL；
    - ``start_heartbeat``：async 心跳；续约失败（被抢占）触发 ``on_lost``。
    """

    def __init__(
        self,
        lease_name: str = DEFAULT_LEASE_NAME,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
        instance_id: Optional[str] = None,
        clock: Optional[Callable[[], Any]] = None,
        db: Optional[Any] = None,
    ) -> None:
        self.lease_name = lease_name
        self.ttl_seconds = float(ttl_seconds)
        self.heartbeat_seconds = float(heartbeat_seconds)
        self.instance_id = instance_id or _default_instance_id()
        self._clock = clock or utc_now
        self._db = db
        self._heartbeat_task: Optional[asyncio.Task[Any]] = None

    # ─── 底层 ────────────────────────────────────────────────────────

    def _connection(self) -> Any:
        if self._db is not None:
            return self._db.get_connection()
        from backend.data.database import get_database

        return get_database().get_connection()

    def _now_iso(self) -> str:
        return self._clock().isoformat()

    def _expires_iso(self) -> str:
        return (self._clock() + timedelta(seconds=self.ttl_seconds)).isoformat()

    # ─── 租约操作 ────────────────────────────────────────────────────

    def try_acquire(self) -> bool:
        """尝试成为持主；成功返回 True。"""
        conn = self._connection()
        now_iso = self._now_iso()
        expires_iso = self._expires_iso()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO service_leases "
                "(lease_name, holder_id, heartbeat_at, expires_at) "
                "VALUES (?, ?, ?, ?)",
                (self.lease_name, self.instance_id, now_iso, expires_iso),
            )
            conn.execute(
                "UPDATE service_leases "
                "SET holder_id = ?, heartbeat_at = ?, expires_at = ? "
                "WHERE lease_name = ? AND (holder_id = ? OR expires_at <= ?)",
                (
                    self.instance_id,
                    now_iso,
                    expires_iso,
                    self.lease_name,
                    self.instance_id,
                    now_iso,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT holder_id, expires_at FROM service_leases "
                "WHERE lease_name = ?",
                (self.lease_name,),
            ).fetchone()
        except Exception:
            conn.rollback()
            raise
        return bool(
            row
            and row["holder_id"] == self.instance_id
            and row["expires_at"] > now_iso
        )

    def renew(self) -> bool:
        """续约；只有当前持主且租约未过期时成功。"""
        conn = self._connection()
        now_iso = self._now_iso()
        expires_iso = self._expires_iso()
        try:
            cursor = conn.execute(
                "UPDATE service_leases "
                "SET heartbeat_at = ?, expires_at = ? "
                "WHERE lease_name = ? AND holder_id = ? AND expires_at > ?",
                (now_iso, expires_iso, self.lease_name, self.instance_id, now_iso),
            )
            conn.commit()
            return cursor.rowcount > 0
        except Exception:
            conn.rollback()
            raise

    def release(self) -> None:
        """释放租约（仅删除自己持有的行；fail-open）。"""
        try:
            conn = self._connection()
            conn.execute(
                "DELETE FROM service_leases WHERE lease_name = ? AND holder_id = ?",
                (self.lease_name, self.instance_id),
            )
            conn.commit()
        except Exception:  # noqa: BLE001 — 释放失败只记日志
            logger.debug("leader lease release failed", exc_info=True)

    def is_holder(self) -> bool:
        """当前是否仍持有未过期租约。"""
        try:
            conn = self._connection()
            row = conn.execute(
                "SELECT holder_id, expires_at FROM service_leases "
                "WHERE lease_name = ?",
                (self.lease_name,),
            ).fetchone()
        except Exception:  # noqa: BLE001 — 查询失败按未持有处理
            logger.debug("leader lease query failed", exc_info=True)
            return False
        return bool(
            row
            and row["holder_id"] == self.instance_id
            and row["expires_at"] > self._now_iso()
        )

    def current_holder(self) -> Optional[Dict[str, Any]]:
        """返回租约当前状态（诊断端点用）；无行返回 None。"""
        try:
            conn = self._connection()
            row = conn.execute(
                "SELECT holder_id, heartbeat_at, expires_at FROM service_leases "
                "WHERE lease_name = ?",
                (self.lease_name,),
            ).fetchone()
        except Exception:  # noqa: BLE001
            logger.debug("leader lease query failed", exc_info=True)
            return None
        if row is None:
            return None
        now_iso = self._now_iso()
        return {
            "lease_name": self.lease_name,
            "holder_id": row["holder_id"],
            "heartbeat_at": row["heartbeat_at"],
            "expires_at": row["expires_at"],
            "is_expired": row["expires_at"] <= now_iso,
            "is_holder": row["holder_id"] == self.instance_id,
            "instance_id": self.instance_id,
        }

    # ─── 心跳 ────────────────────────────────────────────────────────

    async def start_heartbeat(
        self,
        on_lost: Optional[Callable[[], None]] = None,
    ) -> None:
        """启动续约心跳；续约失败（被抢占/过期）时回调 ``on_lost`` 并停止。"""
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(self.heartbeat_seconds)
                if self.renew():
                    continue
                logger.error(
                    "leader lease lost (lease=%s instance=%s)",
                    self.lease_name,
                    self.instance_id,
                )
                if on_lost is not None:
                    try:
                        on_lost()
                    except Exception:  # noqa: BLE001 — 回调异常不得拖垮心跳
                        logger.exception("leader lease on_lost callback failed")
                return

        self._heartbeat_task = asyncio.create_task(
            _loop(), name=f"leader-lease-heartbeat-{self.lease_name}"
        )

    async def stop(self) -> None:
        """停心跳并释放租约（shutdown 用）。"""
        task = self._heartbeat_task
        self._heartbeat_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self.release()


_lease: Optional[LeaderLease] = None


def get_leader_lease() -> LeaderLease:
    """获取全局调度租约单例。"""
    global _lease
    if _lease is None:
        _lease = LeaderLease()
    return _lease


def reset_leader_lease() -> None:
    """重置单例（测试用）。"""
    global _lease
    _lease = None


__all__ = [
    "DEFAULT_HEARTBEAT_SECONDS",
    "DEFAULT_LEASE_NAME",
    "DEFAULT_TTL_SECONDS",
    "LEADER_RETRY_SECONDS",
    "LeaderLease",
    "get_leader_lease",
    "reset_leader_lease",
]
