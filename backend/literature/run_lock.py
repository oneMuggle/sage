# ruff: noqa: UP006, UP007, UP035, UP045
"""文献 run 目录的进程间咨询锁（``run.lock``）。

文档 182 §九自认「同一 run 咨询锁（run.lock，pid + 心跳 + 5 分钟接管）尚未实现」；
本模块补齐该缺口，语义与 spec 一致：

- 锁文件位于 ``<run_dir>/run.lock``，JSON 载荷：
  ``{pid, owner, token, acquired_at, heartbeat_at, heartbeat_epoch}``；
- ``os.open(O_CREAT | O_EXCL)`` 原子建锁；锁存在且心跳未过期 → ``RunLockBusy``；
- 心跳超过 ``stale_after``（默认 300 秒，可用环境变量
  ``SAGE_LITERATURE_LOCK_STALE_SECONDS`` 覆盖）→ 视为持有者已死，经
  ``run.lock.takeover`` 守卫串行化接管（两竞争者只有一个成功，二次确认锁仍过期）；
- 写入窗口：建锁后写入载荷前的瞬间文件为空（size 0）→ 按**真实 mtime** 判忙
  （不立即判过期），关闭「刚创建尚未写入即被接管」的竞态；
- 上下文管理器持锁期间后台心跳线程按 ``stale_after/3``（≤60s）自动刷新
  ``heartbeat()``，长操作（record/gates/export）不会被误判过期；
- 释放仅当锁内 ``token`` 与文件 inode 仍属于自己（``replace`` 会换 inode，
  绝不删别人的锁）；
- 纯咨询锁：只在可注入时钟 / pid / token 的前提下有确定性测试，不依赖 fcntl
  （Windows / Win7 LTS 分支同样可用）。残留竞态窗口（读 token 与 unlink 之间
  的微秒级 TOCTOU）属咨询锁固有——真正的写盘互斥仍由 transactions 的哈希
  冲突检查（concurrent_overwrite）兜底。

typing 一律 Py3.8 原生形态（``Dict`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional

LOCK_FILENAME = "run.lock"
TAKEOVER_FILENAME = "run.lock.takeover"
DEFAULT_STALE_SECONDS = 300
STALE_ENV = "SAGE_LITERATURE_LOCK_STALE_SECONDS"


def _now_iso(epoch: float) -> str:
    return datetime.fromtimestamp(
        epoch, timezone.utc  # noqa: UP017 — py38 兼容
    ).isoformat()


def _resolve_now(now: Optional[Any]) -> float:
    """``now`` 可为 None（time.time）、float、或返回 float 的可调用对象。"""
    if now is None:
        return time.time()
    if callable(now):
        return float(now())
    return float(now)


def default_stale_seconds() -> float:
    """心跳过期阈值：env 覆盖优先，非法值回落默认 300 秒。"""
    raw = os.environ.get(STALE_ENV)
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return DEFAULT_STALE_SECONDS
        if value > 0:
            return value
    return DEFAULT_STALE_SECONDS


class RunLockBusy(RuntimeError):  # noqa: N818 — 语义是「忙」而非异常基类
    """同一 run 已被其他持有者锁住（心跳未过期）。"""

    def __init__(self, run_dir: Path, holder: Optional[Dict[str, Any]]):
        self.run_dir = str(run_dir)
        self.holder = holder or {}
        pid = self.holder.get("pid")
        since = self.holder.get("acquired_at")
        super().__init__(f"run 被占用（pid={pid}，acquired_at={since}）")


def _read_lock_file(path: Path) -> Optional[Dict[str, Any]]:
    """读锁文件；缺失 / 损坏 / 非对象均返回 None。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _heartbeat_epoch(holder: Optional[Dict[str, Any]]) -> Optional[float]:
    if not isinstance(holder, dict):
        return None
    epoch = holder.get("heartbeat_epoch")
    if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):  # noqa: UP038
        return float(epoch)
    return None


def _is_stale(
    path: Path,
    holder: Optional[Dict[str, Any]],
    now_epoch: float,
    stale_after: float,
) -> bool:
    """判断锁是否过期（可接管）。

    - 有合法 ``heartbeat_epoch`` → 按 ``now_epoch - heartbeat > stale_after``；
    - 空文件（O_EXCL 建锁后、写入载荷前的窗口）→ 按**真实时钟**与 mtime 比较：
      写入窗口内 mtime 是新的 → 视为忙；崩溃遗留的空文件超过阈值 → 过期；
    - 其它损坏（非空不可解析 / 缺心跳字段）→ 视为过期（避免永久死锁）。
    """
    epoch = _heartbeat_epoch(holder)
    if epoch is not None:
        return (now_epoch - epoch) > stale_after
    try:
        st = path.stat()
    except OSError:
        return True
    if st.st_size == 0:
        return (time.time() - st.st_mtime) > stale_after
    return True


def lock_status(
    run_dir: Path,
    *,
    now: Optional[Any] = None,
    stale_after: Optional[float] = None,
) -> Dict[str, Any]:
    """只读查询锁状态（不创建、不修改任何文件）。"""
    path = Path(run_dir) / LOCK_FILENAME
    if not path.exists():
        return {"locked": False, "stale": False, "holder": None}
    holder = _read_lock_file(path)
    now_epoch = _resolve_now(now)
    threshold = (
        float(stale_after) if stale_after is not None else default_stale_seconds()
    )
    stale = _is_stale(path, holder, now_epoch, threshold)
    return {
        "locked": True,
        "stale": stale,
        "holder": holder,
    }


class RunLock:
    """已持有的 run 锁句柄（由 ``acquire_run_lock`` 产出）。"""

    def __init__(
        self,
        path: Path,
        token: str,
        pid: int,
        owner: str,
        acquired_at: str,
        now_fn: Callable[[], float],
        takeovers: int = 0,
        inode: Optional[int] = None,
    ) -> None:
        self.path = path
        self.token = token
        self.pid = pid
        self.owner = owner
        self.acquired_at = acquired_at
        self._now_fn = now_fn
        self.takeovers = takeovers
        self._inode = inode

    def heartbeat(self) -> None:
        """刷新心跳（仅当锁仍是自己的；否则保持静默不改）。"""
        holder = _read_lock_file(self.path)
        if not isinstance(holder, dict) or holder.get("token") != self.token:
            return
        epoch = self._now_fn()
        holder["heartbeat_at"] = _now_iso(epoch)
        holder["heartbeat_epoch"] = epoch
        tmp = self.path.with_name(
            f"{self.path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp"
        )
        tmp.write_text(json.dumps(holder, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        try:
            self._inode = self.path.stat().st_ino
        except OSError:
            self._inode = None

    def release(self) -> bool:
        """释放锁：token 与 inode 都属于自己才 unlink；返回是否真正删除。"""
        holder = _read_lock_file(self.path)
        if not isinstance(holder, dict) or holder.get("token") != self.token:
            return False
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return False
        # 被接管后锁文件经 replace 换过 inode → 绝不删别人的锁。
        if self._inode is not None and st.st_ino != self._inode:
            return False
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True


def _make_payload(pid: int, owner: str, token: str, epoch: float) -> Dict[str, Any]:
    iso = _now_iso(epoch)
    return {
        "pid": pid,
        "owner": owner,
        "token": token,
        "acquired_at": iso,
        "heartbeat_at": iso,
        "heartbeat_epoch": epoch,
    }


def _takeover_stale_lock(
    rd: Path,
    lock_path: Path,
    payload: Dict[str, Any],
    now_fn: Callable[[], float],
    threshold: float,
    existing: Optional[Dict[str, Any]],
) -> None:
    """经 ``run.lock.takeover`` 守卫串行化接管过期锁。

    守卫用 O_CREAT|O_EXCL 创建（同一时刻只有一个接管者）；拿到守卫后
    二次确认锁仍过期（可能已被前一个接管者换成新持有者），再 replace。
    """
    guard_path = lock_path.with_name(TAKEOVER_FILENAME)
    try:
        fd = os.open(
            str(guard_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644
        )
    except FileExistsError:
        guard = _read_lock_file(guard_path)
        guard_epoch = _heartbeat_epoch(guard)
        if guard_epoch is not None and (now_fn() - guard_epoch) <= threshold:
            raise RunLockBusy(rd, existing)
        # 陈旧守卫（接管者崩溃遗留）→ 清掉重试一次；仍抢不到 → 忙。
        with contextlib.suppress(FileNotFoundError):
            guard_path.unlink()
        try:
            fd = os.open(
                str(guard_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644
            )
        except FileExistsError:
            raise RunLockBusy(rd, existing)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps({"epoch": now_fn()}, ensure_ascii=False)
            )
        current = _read_lock_file(lock_path)
        if not _is_stale(lock_path, current, now_fn(), threshold):
            raise RunLockBusy(rd, current)
        tmp = lock_path.with_name(
            f"{lock_path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp"
        )
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(lock_path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            guard_path.unlink()


@contextmanager
def acquire_run_lock(
    run_dir: Path,
    *,
    owner: str = "",
    pid: Optional[int] = None,
    now: Optional[Any] = None,
    stale_after: Optional[float] = None,
    token: Optional[str] = None,
    auto_heartbeat: bool = True,
) -> Iterator[RunLock]:
    """获取 run 咨询锁（上下文管理器）；忙则抛 ``RunLockBusy``。

    持锁期间（``auto_heartbeat=True``，默认）后台线程按 ``stale_after/3``
    （上限 60s）自动刷新心跳，长操作不会被误判过期。
    """
    rd = Path(run_dir)
    lock_path = rd / LOCK_FILENAME
    holder_pid = os.getpid() if pid is None else int(pid)
    holder_owner = owner or f"pid-{holder_pid}"
    holder_token = token or secrets.token_hex(8)
    threshold = (
        float(stale_after) if stale_after is not None else default_stale_seconds()
    )
    now_fn = now if callable(now) else (lambda: _resolve_now(now))
    payload = _make_payload(holder_pid, holder_owner, holder_token, now_fn())

    takeovers = 0
    try:
        fd = os.open(
            str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644
        )
    except FileExistsError:
        existing = _read_lock_file(lock_path)
        if not _is_stale(lock_path, existing, now_fn(), threshold):
            raise RunLockBusy(rd, existing)
        _takeover_stale_lock(rd, lock_path, payload, now_fn, threshold, existing)
        takeovers = 1
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False))

    try:
        inode: Optional[int] = lock_path.stat().st_ino
    except OSError:
        inode = None
    lock = RunLock(
        path=lock_path,
        token=holder_token,
        pid=holder_pid,
        owner=holder_owner,
        acquired_at=payload["acquired_at"],
        now_fn=now_fn,
        takeovers=takeovers,
        inode=inode,
    )

    stop = threading.Event()
    beat_thread: Optional[threading.Thread] = None
    if auto_heartbeat:
        interval = max(min(threshold / 3.0, 60.0), 0.05)

        def _beat() -> None:
            while not stop.wait(interval):
                # 心跳失败不击穿持锁方
                with contextlib.suppress(Exception):
                    lock.heartbeat()

        beat_thread = threading.Thread(
            target=_beat, name="sage-run-lock-heartbeat", daemon=True
        )
        beat_thread.start()
    try:
        yield lock
    finally:
        stop.set()
        if beat_thread is not None:
            beat_thread.join(timeout=1.0)
        lock.release()


__all__ = [
    "DEFAULT_STALE_SECONDS",
    "LOCK_FILENAME",
    "STALE_ENV",
    "TAKEOVER_FILENAME",
    "RunLock",
    "RunLockBusy",
    "acquire_run_lock",
    "default_stale_seconds",
    "lock_status",
]
