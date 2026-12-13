"""JobRegistry —— 后台作业统一注册表。

对标 deepseek-harness ``JobRegistry``，为 sage 的后台作业提供：

- **统一注册**：任何后台工作（后台子代理、长跑脚本、闲时任务）都登记为
  一个 Job，获得 job_id，可查询、可取消。
- **owner 隔离**：并发上限按 owner（会话）独立计数，一个会话不能占满全局
  名额；owner 消失时其在飞 job 随之中止（生命周期绑定）。
- **状态快照**：``list_jobs(owner)`` 返回只读 ``JobSnapshot`` 列表，供 API
  与通知层直接序列化。
- **持久化对账（v36）**：运行态快照写入 ``background_jobs`` 表。进程重启后
  上一世代的 RUNNING/STOPPING 作业被显式标记为 ``lost``，不再静默消失；
  输出写入独立 log 文件，支持按字节 offset 增量读取。

持久化是 fail-open 的：数据库不可用时内存注册表仍然工作。
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Set

from backend.domain.job import (
    JOB_CHANNEL,
    JobKind,
    JobSnapshot,
    JobSpec,
    JobStatus,
)
from backend.domain.time_utils import utc_now

logger = logging.getLogger(__name__)

#: 每个 job 保留的输出行数（内存输出环上限；完整输出见 log 文件）。
OUTPUT_RING_LINES = 50

#: 单行输出最大字符数（防止超长行撑爆内存 / 响应体）。
MAX_OUTPUT_LINE_CHARS = 500

#: 运行中 job 超过该时长（秒）无进度信号即视为卡死（进度式卡死检测）。
STALL_AFTER_SECONDS = 600.0

#: 持久化进度/输出的节流间隔（秒）；注册与终态不受此限制。
PERSIST_INTERVAL_SECONDS = 1.0

#: 取消请求后等待执行体收敛的宽限（秒），超时强制置 KILLED。
STOP_GRACE_SECONDS = 10.0

#: 本进程世代（用于重启后区分"上一世代遗留"与"本进程执行"）。
REGISTRY_BOOT_ID = f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


class JobRegistry:
    """后台作业注册表（进程内 + SQLite 快照）。

    线程安全性：所有状态变更都在 asyncio 单线程内同步完成，无 await 间隙，
    因此不需要显式锁。
    """

    #: 单个 owner 同时在飞的作业上限。
    MAX_CONCURRENT_PER_OWNER = 4

    #: J9：``job`` 通道的组预算——全局同时在跑的后台作业上限。
    #: 超出时新作业进入 ``pending`` 队列排队，不拒绝、不丢。
    JOB_GROUP_BUDGET = 3

    #: J9：单个 owner 在 ``job`` 通道内的串行 lane 并发。
    #: 一个会话的 fan-out 逐个跑，不会互相踩踏。
    LANE_MAX_CONCURRENT = 1

    #: 终态作业保留时长（秒）。超过后由 ``prune_terminal`` 回收，
    #: 防止长运行进程的 ``_jobs`` / ``_by_owner`` 无限膨胀。
    TERMINAL_TTL_SECONDS = 3600

    def __init__(
        self,
        max_concurrent_per_owner: Optional[int] = None,
        repository: Optional[Any] = None,
    ) -> None:
        if max_concurrent_per_owner is not None:
            self.MAX_CONCURRENT_PER_OWNER = max_concurrent_per_owner
        # job_id → 运行态记录
        self._jobs: Dict[str, Dict[str, Any]] = {}
        # job_id → 可取消的 asyncio 任务
        self._tasks: Dict[str, asyncio.Task[Any]] = {}
        # owner → 在飞 job_id 集合
        self._by_owner: Dict[str, Set[str]] = {}
        # v36：持久化与输出文件
        self._repo = (
            repository if repository is not None else self._default_repository()
        )
        self._boot_id = REGISTRY_BOOT_ID
        self._output_paths: Dict[str, Optional[Path]] = {}
        self._output_offsets: Dict[str, int] = {}
        self._output_lossy: Dict[str, bool] = {}
        self._last_persist: Dict[str, float] = {}
        # J6：完成通知去重（作业终态或 output 读取只送达一次）。
        self._notified: Set[str] = set()
        # J7：Stop 级联后的投递抑制窗口（owner → monotonic 截止时间）。
        self._suppressed_owners: Dict[str, float] = {}
        # J9：per-owner 串行 lane + 组预算。
        # 准入可能来自任意线程（取消端点是同步路由，跑在线程池），故加锁。
        self._admit_lock = threading.RLock()
        # 排队等待起跑的作业（先到先得）。
        self._pending_order: List[str] = []
        # job_id → 起跑回调（拿到槽位时调用，参数为 job_id）。
        self._starters: Dict[str, Callable[[str], None]] = {}
        # job_id → 排队期间被取消时的回调（回收调用方侧配额）。
        self._cancel_handlers: Dict[str, Callable[[str], None]] = {}
        # job_id → 注册时所在的事件循环（跨线程起跑时投递用）。
        self._job_loops: Dict[str, Optional[asyncio.AbstractEventLoop]] = {}

    @staticmethod
    def _default_repository() -> Optional[Any]:
        try:
            from backend.data.background_job_repository import (
                BackgroundJobRepository,
            )

            return BackgroundJobRepository()
        except Exception:  # noqa: BLE001 — 持久化不可用时退化为纯内存
            logger.debug("background job persistence unavailable", exc_info=True)
            return None

    # ─── 注册与查询 ──────────────────────────────────────────────────

    def register(
        self,
        spec: JobSpec,
        *,
        starter: Optional[Callable[[str], None]] = None,
        on_pending_cancel: Optional[Callable[[str], None]] = None,
        pid: Optional[int] = None,
    ) -> str:
        """登记一个作业，返回 job_id。

        登记时即占用 owner 的并发名额；若该 owner 已达上限则抛出
        ``RuntimeError``，由调用方决定是否降级。

        J9 准入：``spec.channel`` 非空的作业参与「per-owner 串行 lane +
        组预算」两道门。拿不到槽位时作业进入 ``pending`` 状态排队（前到
        先得），不拒绝、不丢；槽位释放后由 ``_admit_ready`` 提升起跑，
        此刻才调用 ``starter(job_id)``。``spec.channel`` 为空的作业
        （如闲时任务，由容量组 O10 管控）豁免这两道门，立即起跑。

        ``on_pending_cancel`` 只在**排队期间**被取消时调用（执行体从未
        启动，调用方需要自己回收配额）。

        J10：进程型作业可传 ``pid``——登记时捕获 ``process_start_token``
        双因子身份并落库；重启恢复时据以判定 adopt（存活）或 lost
        （PID 复用/进程消失）。
        """
        running = self._owner_running_count(spec.owner_session_id)
        if running >= self.MAX_CONCURRENT_PER_OWNER:
            raise RuntimeError(
                f"owner_concurrency_limit: owner={spec.owner_session_id} "
                f"limit={self.MAX_CONCURRENT_PER_OWNER}"
            )

        # 顺手回收过期终态记录（简单、摊销式清理，无需独立定时器）。
        self.prune_terminal()

        job_id = f"job-{uuid.uuid4().hex[:12]}"
        now = time.monotonic()
        wall = time.time()
        gated = bool(spec.channel) and not self._can_start(spec.owner_session_id)
        proc_start_token: Optional[str] = None
        if pid:
            from backend.tools.subprocess_util import process_start_token

            proc_start_token = process_start_token(int(pid))
        self._jobs[job_id] = {
            "spec": spec,
            "status": JobStatus.PENDING if gated else JobStatus.RUNNING,
            "started_at": now,
            "started_at_wall": datetime.fromtimestamp(
                wall, tz=timezone.utc  # noqa: UP017 — py3.8 兼容（datetime.UTC 是 3.11+）
            ),
            "last_progress_at": now,
            "last_progress_wall": wall,
            "progress_reason": "queued" if gated else "registered",
            "output": deque(maxlen=OUTPUT_RING_LINES),
            "ended_at": None,
            "result_summary": None,
            "error": None,
            "cause": None,
            "pid": int(pid) if pid else None,
            "proc_start_token": proc_start_token,
        }
        self._by_owner.setdefault(spec.owner_session_id, set()).add(job_id)
        if gated:
            self._pending_order.append(job_id)
        if starter is not None:
            self._starters[job_id] = starter
        if on_pending_cancel is not None:
            self._cancel_handlers[job_id] = on_pending_cancel
        self._job_loops[job_id] = self._current_loop()
        self._prepare_output_file(job_id)
        self._persist_now(job_id)
        logger.info(
            "job registered id=%s kind=%s owner=%s channel=%s status=%s",
            job_id,
            spec.kind.value,
            spec.owner_session_id,
            spec.channel or "-",
            self._jobs[job_id]["status"].value,
        )
        if not gated:
            self._start_job(job_id)
        return job_id

    # ─── 进程身份（J10）─────────────────────────────────────────────

    def has_job(self, job_id: str) -> bool:
        """该 job 是否正被本进程管理（内存注册表命中）。"""
        return job_id in self._jobs

    def attach_process(self, job_id: str, pid: int) -> bool:
        """为已登记的作业绑定宿主进程 PID（延迟启动的进程型作业）。

        绑定后 ``pid`` + 启动令牌落库；取消与兜底强杀会对该进程发信号
        （发前双因子复验，复用 PID 绝不触碰）。作业不存在或已终态时
        返回 False。
        """
        record = self._jobs.get(job_id)
        if record is None or record["status"].is_terminal:
            return False
        from backend.tools.subprocess_util import process_start_token

        record["pid"] = int(pid)
        record["proc_start_token"] = process_start_token(int(pid))
        self._persist_now(job_id)
        logger.info("job process attached id=%s pid=%s", job_id, pid)
        return True

    def _adopted_process_fate(self, record: Dict[str, Any]) -> str:
        """对记录的 pid 做双因子复验（发信号前必须过）。"""
        pid = record.get("pid")
        if not pid:
            return "gone"
        from backend.tools.subprocess_util import classify_process_fate

        return classify_process_fate(int(pid), record.get("proc_start_token"))

    def _signal_process(self, job_id: str, *, force: bool) -> bool:
        """向进程型作业的宿主进程发信号；双因子复验不过则不发。

        POSIX 发 SIGTERM/SIGKILL；Windows 上 ``os.kill`` 任意信号即
        TerminateProcess。返回是否真的发出了信号。
        """
        record = self._jobs.get(job_id)
        if record is None or not record.get("pid"):
            return False
        if self._adopted_process_fate(record) != "running":
            return False
        sig = signal.SIGTERM
        if force:
            sig = getattr(signal, "SIGKILL", signal.SIGTERM)
        try:
            os.kill(int(record["pid"]), sig)
            return True
        except (ProcessLookupError, PermissionError, OSError) as exc:
            logger.warning(
                "job process signal failed id=%s pid=%s err=%s",
                job_id,
                record["pid"],
                exc,
            )
            return False

    def adopt_from_row(self, row: Dict[str, Any]) -> bool:
        """把持久化行恢复为内存记录（重启重挂，不启动新执行体）。

        只应在调用方已用双因子判定进程仍存活后调用（见
        ``task_recovery.recover_lost_background_jobs``）。恢复的记录带
        ``adopted=True``、无 asyncio task；elapsed / progress_age 改用
        wall 时间（持久化行）派生。同 job_id 已有内存记录、状态非活跃
        或 kind 非法时返回 False。
        """
        job_id = str(row.get("job_id") or "")
        if not job_id or job_id in self._jobs:
            return False
        try:
            status = JobStatus(str(row.get("status") or "running"))
        except ValueError:
            return False
        if status not in (JobStatus.RUNNING, JobStatus.STOPPING):
            return False
        try:
            kind = JobKind(str(row.get("kind") or JobKind.AGENT.value))
        except ValueError:
            kind = JobKind.AGENT
        owner = str(row.get("owner_session_id") or "")
        spec = JobSpec(
            kind=kind,
            label=str(row.get("label") or job_id),
            owner_session_id=owner,
            metadata={},
            channel="",
        )
        now_wall = time.time()
        try:
            started_wall = float(row.get("started_at") or now_wall)
        except (TypeError, ValueError):
            started_wall = now_wall
        try:
            progress_wall = float(row.get("last_progress_at") or started_wall)
        except (TypeError, ValueError):
            progress_wall = started_wall
        now = time.monotonic()
        self._jobs[job_id] = {
            "spec": spec,
            "status": status,
            "started_at": now - max(0.0, now_wall - started_wall),
            "started_at_wall": datetime.fromtimestamp(
                started_wall, tz=timezone.utc  # noqa: UP017 — py3.8 兼容
            ),
            "last_progress_at": now - max(0.0, now_wall - progress_wall),
            "last_progress_wall": progress_wall,
            "progress_reason": str(row.get("progress_reason") or "adopted"),
            "output": deque(maxlen=OUTPUT_RING_LINES),
            "ended_at": None,
            "result_summary": row.get("result_summary"),
            "error": row.get("error"),
            "cause": row.get("cause"),
            "adopted": True,
            "pid": row.get("pid"),
            "proc_start_token": row.get("proc_start_token"),
        }
        if owner:
            self._by_owner.setdefault(owner, set()).add(job_id)
        output_path = row.get("output_path")
        self._output_paths[job_id] = Path(str(output_path)) if output_path else None
        self._output_offsets[job_id] = int(row.get("output_offset") or 0)
        self._output_lossy[job_id] = bool(row.get("output_lossy"))
        if status is JobStatus.STOPPING:
            try:
                loop = asyncio.get_running_loop()
                loop.call_later(STOP_GRACE_SECONDS, self._force_kill, job_id)
            except RuntimeError:  # 无运行中事件循环
                self._force_kill(job_id)
        logger.info(
            "job adopted id=%s pid=%s status=%s", job_id, row.get("pid"), status.value
        )
        return True

    def reconcile_adopted(self, job_id: str, fate: str) -> bool:
        """把已 adopt 的作业按进程归宿结算为终态。

        ``fate`` 为 ``classify_process_fate`` 的结论（reused / gone）。
        只结算 ``adopted`` 记录——本进程正常持有的作业返回 False，交给
        它自己的状态机收尾（绝不误杀在跑的协程作业）。结算不发明退出
        码：RUNNING 行记 LOST，STOPPING 行记 KILLED（宽限已到）。
        """
        record = self._jobs.get(job_id)
        if record is None or not record.get("adopted"):
            return False
        if record["status"].is_terminal:
            return False
        if fate == "reused":
            summary = "process pid was reused by another program"
            cause = "pid_reused"
        else:
            summary = "process exited after backend restart (result unknown)"
            cause = "process_gone"
        status = (
            JobStatus.KILLED
            if record["status"] is JobStatus.STOPPING
            else JobStatus.LOST
        )
        self._finish(job_id, status, summary, cause=cause)
        logger.warning("job adopted process %s id=%s", fate, job_id)
        return True

    def list_jobs(self, owner: Optional[str] = None) -> List[JobSnapshot]:
        """列出作业快照；``owner=None`` 时列出全部。

        v36：内存注册表之外，合并持久化表中的最近作业（含重启后标记为
        ``lost`` 的作业），避免任务中心在重启后完全看不到它们。
        """
        job_ids = (
            list(self._by_owner.get(owner, ()))
            if owner is not None
            else list(self._jobs.keys())
        )
        snapshots = [
            s for s in (self._snapshot(jid) for jid in job_ids) if s is not None
        ]
        seen = {snapshot.job_id for snapshot in snapshots}
        if self._repo is not None:
            try:
                for row in self._repo.list_recent(limit=100):
                    job_id = str(row["job_id"])
                    if job_id in seen:
                        continue
                    row_owner = row.get("owner_session_id")
                    if owner is not None and row_owner != owner:
                        continue
                    snapshots.append(self._snapshot_from_row(row))
                    seen.add(job_id)
            except Exception:  # noqa: BLE001 — 持久化读取失败不影响内存视图
                logger.debug("background job persistence read failed", exc_info=True)
        return snapshots

    def get(self, job_id: str) -> Optional[JobSnapshot]:
        """查询单个作业快照（内存优先，其次持久化快照）。"""
        snapshot = self._snapshot(job_id)
        if snapshot is not None:
            return snapshot
        if self._repo is not None:
            try:
                row = self._repo.get(job_id)
                if row is not None:
                    return self._snapshot_from_row(row)
            except Exception:  # noqa: BLE001
                logger.debug("background job persistence get failed", exc_info=True)
        return None

    def status_of(self, job_id: str) -> Optional[JobStatus]:
        """查询作业状态。"""
        record = self._jobs.get(job_id)
        return record["status"] if record else None

    def attach_task(self, job_id: str, task: asyncio.Task[Any]) -> None:
        """把 asyncio 任务绑定到 job，使其可被 registry 取消。"""
        self._tasks[job_id] = task

    # ─── J6/J7：完成通知去重与 Stop 抑制窗口 ─────────────────────────

    def suppress_owner(self, session_id: str, seconds: float = 15.0) -> None:
        """在窗口内抑制该 owner 的完成通知（用户 Stop/删除会话时）。"""
        self._suppressed_owners[session_id] = time.monotonic() + float(seconds)

    def is_owner_suppressed(self, session_id: str) -> bool:
        until = self._suppressed_owners.get(session_id)
        if until is None:
            return False
        if until > time.monotonic():
            return True
        self._suppressed_owners.pop(session_id, None)
        return False

    def claim_notification(self, job_id: str) -> bool:
        """J6：完成通知与读取的原子去重——同一作业只允许送达一次。

        返回 False 表示已通知过或 owner 处于 Stop 抑制窗口；此时调用方
        应跳过通知（但 output 仍可读取）。
        """
        if job_id in self._notified:
            return False
        record = self._jobs.get(job_id)
        if record is not None:
            owner = record["spec"].owner_session_id
            if owner and self.is_owner_suppressed(owner):
                return False
        self._notified.add(job_id)
        if self._repo is not None:
            try:
                self._repo.mark_notified(job_id)
            except Exception:  # noqa: BLE001 — 持久化失败不阻断通知
                logger.debug("job notified persist failed id=%s", job_id)
        return True

    # ─── 输出环与进度信号 ────────────────────────────────────────────

    def record_output(self, job_id: str, chunk: str) -> bool:
        """向作业输出环追加文本，并把该动作视为一次进度信号。

        只保留非空行；每行截断到 ``MAX_OUTPUT_LINE_CHARS``，环上限
        ``OUTPUT_RING_LINES``。完整输出同时追加到 log 文件（v36），
        暴露 ``output_offset`` 供增量读取。未知作业返回 False。
        """
        record = self._jobs.get(job_id)
        if record is None:
            return False
        ring: Deque[str] = record["output"]
        kept_lines: List[str] = []
        for line in str(chunk).splitlines():
            if line.strip():
                kept_lines.append(line[:MAX_OUTPUT_LINE_CHARS])
                ring.append(line[:MAX_OUTPUT_LINE_CHARS])
        record["last_progress_at"] = time.monotonic()
        record["last_progress_wall"] = time.time()
        record["progress_reason"] = "output"
        self._append_output_file(job_id, kept_lines)
        self._persist_throttled(job_id)
        return True

    def record_progress(self, job_id: str, reason: str = "progress") -> bool:
        """显式进度信号；未知作业返回 False。

        ``reason`` 用于区分进度来源（``output`` / ``token_delta`` /
        ``agent_turn`` / ...），供诊断判断 stall 是否误报。
        """
        record = self._jobs.get(job_id)
        if record is None:
            return False
        record["last_progress_at"] = time.monotonic()
        record["last_progress_wall"] = time.time()
        record["progress_reason"] = reason
        self._persist_throttled(job_id)
        return True

    def output_tail(self, job_id: str, lines: int = OUTPUT_RING_LINES) -> List[str]:
        """返回作业输出环的最新 ``lines`` 行；未知作业返回空列表。"""
        record = self._jobs.get(job_id)
        if record is None:
            return []
        limit = max(0, int(lines))
        if limit == 0:
            return []
        return list(record["output"])[-limit:]

    def read_output(
        self,
        job_id: str,
        offset: int = 0,
        max_bytes: int = 65_536,
    ) -> Dict[str, Any]:
        """按字节 offset 增量读取输出文件（v36）。

        返回 ``{"lines", "next_offset", "lossy", "eof"}``；文件不可用时
        回落到内存输出环（``next_offset=0``）。
        """
        path = self._output_paths.get(job_id)
        lossy = self._output_lossy.get(job_id, False)
        if path is None and self._repo is not None:
            try:
                row = self._repo.get(job_id)
                if row is not None and row.get("output_path"):
                    path = Path(str(row["output_path"]))
                    lossy = bool(row.get("output_lossy"))
            except Exception:  # noqa: BLE001 — 持久化读取失败回落内存环
                logger.debug(
                    "job output path lookup failed id=%s", job_id, exc_info=True
                )
        if path is not None:
            try:
                size = path.stat().st_size
                start = max(0, min(int(offset), size))
                with path.open("rb") as handle:
                    handle.seek(start)
                    data = handle.read(max(0, int(max_bytes)))
                text = data.decode("utf-8", errors="replace")
                lines = [line for line in text.splitlines() if line.strip()]
                next_offset = start + len(data)
                return {
                    "lines": lines,
                    "next_offset": next_offset,
                    "lossy": lossy,
                    "eof": next_offset >= size,
                }
            except OSError:  # noqa: BLE001 — 文件损坏/被清理时回落内存环
                logger.debug(
                    "job output file read failed id=%s", job_id, exc_info=True
                )
        return {
            "lines": self.output_tail(job_id, OUTPUT_RING_LINES),
            "next_offset": 0,
            "lossy": lossy,
            "eof": True,
        }

    def list_stalled(self, owner: Optional[str] = None) -> List[JobSnapshot]:
        """列出进度式卡死（``stalled``）的运行中作业。"""
        return [snapshot for snapshot in self.list_jobs(owner) if snapshot.stalled]

    # ─── 状态流转 ────────────────────────────────────────────────────

    def complete(
        self,
        job_id: str,
        summary: Optional[str] = None,
        cause: str = "normal",
    ) -> None:
        """标记作业完成。"""
        self._finish(job_id, JobStatus.COMPLETED, summary, cause=cause)

    def fail(
        self,
        job_id: str,
        summary: Optional[str] = None,
        cause: str = "error",
    ) -> None:
        """标记作业失败。"""
        self._finish(
            job_id, JobStatus.FAILED, summary, cause=cause, error=summary
        )

    def kill(
        self,
        job_id: str,
        summary: Optional[str] = None,
        cause: str = "caller",
    ) -> bool:
        """标记作业被杀（不请求取消 asyncio 任务）。

        用于作业自身感知到取消/中止的场景——此时任务已经在取消流程中，
        再调 ``task.cancel()`` 会污染任务状态。
        """
        record = self._jobs.get(job_id)
        if record is None or record["status"].is_terminal:
            return False
        self._finish(job_id, JobStatus.KILLED, summary, cause=cause)
        logger.info("job killed id=%s cause=%s", job_id, cause)
        return True

    def cancel(self, job_id: str, cause: str = "caller") -> bool:
        """取消作业（v36：先进入 ``stopping``，再请求任务取消）。

        返回是否成功发起取消（作业不存在或已终态时返回 False）。
        执行体未在宽限期内收敛时，由 ``_force_kill`` 兜底置 KILLED。

        J9：排队中（``pending``）的作业还没有执行体，直接置 KILLED 并
        回调 ``on_pending_cancel``（调用方需回收自己占的配额）。
        """
        record = self._jobs.get(job_id)
        if record is None or record["status"].is_terminal:
            return False
        if record["status"] is JobStatus.STOPPING:
            return True
        if record["status"] is JobStatus.PENDING:
            self._finish(
                job_id,
                JobStatus.KILLED,
                "cancelled before start",
                cause=cause,
            )
            self._notify_pending_cancel(job_id)
            logger.info("job cancel requested (queued) id=%s cause=%s", job_id, cause)
            return True
        record["status"] = JobStatus.STOPPING
        record["cause"] = cause
        record["progress_reason"] = "stopping"
        self._persist_now(job_id)

        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            self._request_task_cancel(task)
        else:
            # J10：重启重挂（或纯进程型）作业没有 asyncio task，
            # 直接对宿主进程发 TERM（发前双因子复验，复用 PID 绝不碰）。
            self._signal_process(job_id, force=False)
        try:
            loop = asyncio.get_running_loop()
            loop.call_later(STOP_GRACE_SECONDS, self._force_kill, job_id)
        except RuntimeError:  # 无运行中事件循环（同步测试/退出路径）
            self._force_kill(job_id)
        logger.info("job cancel requested id=%s cause=%s", job_id, cause)
        return True

    def _force_kill(self, job_id: str) -> None:
        record = self._jobs.get(job_id)
        if record is None:
            return
        if record["status"] is JobStatus.STOPPING:
            # J10：宽限到期，对仍存活（双因子复验）的宿主进程发 KILL。
            if record.get("pid"):
                self._signal_process(job_id, force=True)
            self._finish(
                job_id,
                JobStatus.KILLED,
                "stopped after grace period",
                cause="timeout",
            )

    def on_owner_disposed(self, session_id: str) -> int:
        """owner 生命周期终结：中止其全部在飞作业。

        返回被中止的作业数。
        """
        job_ids = list(self._by_owner.get(session_id, ()))
        # J7：Stop/删除会话后的 15s 内不再弹出被停作业的完成通知。
        self.suppress_owner(session_id, seconds=15.0)
        killed = 0
        for job_id in job_ids:
            if self.cancel(job_id, cause="teardown"):
                killed += 1
        # 不摘除 owner 索引：作业已进入终态但仍归属该 owner，
        # ``list_jobs(owner)`` 与 ``list_jobs()`` 才不会给出两套视图。
        if killed:
            logger.info(
                "owner disposed: killed %d job(s) of owner=%s", killed, session_id
            )
        return killed

    def prune_terminal(self, ttl_seconds: Optional[int] = None) -> int:
        """回收超过 TTL 的终态作业记录，返回回收数量。

        ``_jobs`` / ``_by_owner`` 此前只增不减，长运行进程里会无限增长。
        """
        ttl = self.TERMINAL_TTL_SECONDS if ttl_seconds is None else ttl_seconds
        now = time.monotonic()
        stale = [
            job_id
            for job_id, record in self._jobs.items()
            if record["status"].is_terminal
            and record.get("ended_at") is not None
            and (now - record["ended_at"]) >= ttl
        ]
        for job_id in stale:
            record = self._jobs.pop(job_id, None)
            if record is None:
                continue
            owner = record["spec"].owner_session_id
            owner_jobs = self._by_owner.get(owner)
            if owner_jobs is not None:
                owner_jobs.discard(job_id)
                if not owner_jobs:
                    self._by_owner.pop(owner, None)
            self._tasks.pop(job_id, None)
            self._output_paths.pop(job_id, None)
            self._output_offsets.pop(job_id, None)
            self._output_lossy.pop(job_id, None)
            self._last_persist.pop(job_id, None)
            self._notified.discard(job_id)
            self._drop_pending(job_id)
            self._starters.pop(job_id, None)
            self._cancel_handlers.pop(job_id, None)
            self._job_loops.pop(job_id, None)
            if self._repo is not None:
                try:
                    self._repo.delete(job_id)
                except Exception:  # noqa: BLE001 — TTL 清理失败不影响内存回收
                    logger.debug(
                        "job terminal persist delete failed id=%s",
                        job_id,
                        exc_info=True,
                    )
        if stale:
            logger.debug("pruned %d terminal job record(s)", len(stale))
        return len(stale)

    # ─── 内部 ────────────────────────────────────────────────────────

    def _request_task_cancel(self, task: asyncio.Task[Any]) -> None:
        """线程安全地请求取消 asyncio 任务。

        会话删除端点是同步路由（FastAPI 跑在线程池），此时直接
        ``task.cancel()`` 会跨线程操作事件循环。改用
        ``call_soon_threadsafe`` 投递到任务所属 loop。
        """
        loop = task.get_loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            task.cancel()
            return
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:  # pragma: no cover — loop 已关闭
            logger.debug("job task loop closed, skip cancel")

    def _owner_running_count(self, owner: str) -> int:
        """owner 在飞（非终态）作业数。"""
        count = 0
        for job_id in self._by_owner.get(owner, ()):
            record = self._jobs.get(job_id)
            if record is not None and not record["status"].is_terminal:
                count += 1
        return count

    # ─── J9：per-owner 串行 lane + 组预算 ───────────────────────────

    @staticmethod
    def _current_loop() -> Optional[asyncio.AbstractEventLoop]:
        """当前线程的事件循环；无运行中循环时返回 None。"""
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _channel_active_count(self) -> int:
        """``job`` 通道里真正在跑（RUNNING/STOPPING）的作业数。

        排队中的作业不计入——它们还没占槽，否则永远不会有人被提升。
        """
        count = 0
        for record in self._jobs.values():
            if record["spec"].channel != JOB_CHANNEL:
                continue
            if record["status"] in (JobStatus.RUNNING, JobStatus.STOPPING):
                count += 1
        return count

    def _owner_channel_active_count(self, owner: str) -> int:
        """owner 在 ``job`` 通道里真正在跑的作业数（lane 占用）。"""
        count = 0
        for job_id in self._by_owner.get(owner, ()):
            record = self._jobs.get(job_id)
            if record is None:
                continue
            if record["spec"].channel != JOB_CHANNEL:
                continue
            if record["status"] in (JobStatus.RUNNING, JobStatus.STOPPING):
                count += 1
        return count

    def _can_start(self, owner: str) -> bool:
        """该 owner 的作业此刻能否起跑（lane 未占 + 组预算未满）。"""
        if self._channel_active_count() >= self.JOB_GROUP_BUDGET:
            return False
        if self._owner_channel_active_count(owner) >= self.LANE_MAX_CONCURRENT:
            return False
        return True

    def _drop_pending(self, job_id: str) -> None:
        """把作业移出排队队列（幂等）。"""
        if job_id in self._pending_order:
            self._pending_order.remove(job_id)

    def _start_job(self, job_id: str) -> None:
        """起跑作业：调用 ``starter``，必要时投递到作业所属的事件循环。

        取消端点是同步路由（FastAPI 线程池），触发提升时当前线程**没有**
        运行中的事件循环，直接调 ``starter`` 里的 ``asyncio.create_task``
        会抛 "no running event loop"。因此按注册时捕获的 loop 投递。
        """
        starter = self._starters.get(job_id)
        if starter is None:
            return
        loop = self._job_loops.get(job_id)
        running = self._current_loop()
        if loop is None or running is loop:
            self._invoke_starter(job_id, starter)
            return
        try:
            loop.call_soon_threadsafe(self._invoke_starter, job_id, starter)
        except RuntimeError:  # pragma: no cover — loop 已关闭
            logger.debug("job starter loop closed id=%s", job_id)
            self._invoke_starter(job_id, starter)

    def _invoke_starter(self, job_id: str, starter: Callable[[str], None]) -> None:
        """执行起跑回调；失败则把作业结算为失败（不留悬空 running）。"""
        try:
            starter(job_id)
        except Exception:  # noqa: BLE001 — 启动失败不应连带注册表崩
            logger.warning("job starter failed id=%s", job_id, exc_info=True)
            self._finish(
                job_id,
                JobStatus.FAILED,
                "job starter failed",
                cause="error",
            )

    def _admit_ready(self) -> None:
        """把排队中的作业按先到先得提升为 RUNNING（J9 准入）。

        跳过「owner lane 仍被占用」或「组预算已满」的作业——它们留在队列
        里等下一个空位。同一 owner 的排队作业保持相对顺序：前一个占住
        lane 时，后面的自然排队。
        """
        with self._admit_lock:
            for job_id in list(self._pending_order):
                record = self._jobs.get(job_id)
                if record is None or record["status"] is not JobStatus.PENDING:
                    self._drop_pending(job_id)
                    continue
                owner = record["spec"].owner_session_id
                if not self._can_start(owner):
                    continue
                self._drop_pending(job_id)
                record["status"] = JobStatus.RUNNING
                record["progress_reason"] = "admitted"
                self._persist_now(job_id)
                self._start_job(job_id)

    def _notify_pending_cancel(self, job_id: str) -> None:
        """通知调用方：排队中的作业被取消（执行体从未启动）。"""
        handler = self._cancel_handlers.pop(job_id, None)
        if handler is None:
            return
        try:
            handler(job_id)
        except Exception:  # noqa: BLE001 — 回收失败不影响注册表状态
            logger.warning(
                "job pending-cancel handler failed id=%s", job_id, exc_info=True
            )

    def _finish(
        self,
        job_id: str,
        status: JobStatus,
        summary: Optional[str],
        *,
        cause: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        record = self._jobs.get(job_id)
        if record is None:
            return
        if record["status"].is_terminal:
            return
        record["status"] = status
        record["ended_at"] = time.monotonic()
        if summary is not None:
            record["result_summary"] = summary
        if error is not None:
            record["error"] = error
        if cause is not None:
            record["cause"] = cause
        self._tasks.pop(job_id, None)
        self._drop_pending(job_id)
        self._persist_terminal(job_id)
        # J9：作业让出 lane / 组预算的槽位后，立刻给排队中的作业让路。
        self._admit_ready()

    def _snapshot(self, job_id: str) -> Optional[JobSnapshot]:
        record = self._jobs.get(job_id)
        if record is None:
            return None
        spec: JobSpec = record["spec"]
        now = time.monotonic()
        if record.get("adopted"):
            # J10：重启重挂的作业没有本代 monotonic 起点，用 wall 时间派生。
            now_wall = time.time()
            elapsed_ms = int(
                max(0.0, now_wall - record["started_at_wall"].timestamp()) * 1000
            )
            progress_wall = record.get("last_progress_wall")
            progress_age_s: Optional[float] = (
                max(0.0, now_wall - float(progress_wall))
                if progress_wall is not None
                else None
            )
        else:
            elapsed_ms = int((now - record["started_at"]) * 1000)
            last_progress = record.get("last_progress_at")
            progress_age_s = None
            if last_progress is not None:
                progress_age_s = max(0.0, now - float(last_progress))
        running = record["status"] in (
            JobStatus.RUNNING,
            JobStatus.STOPPING,
        )
        stalled = (
            running
            and progress_age_s is not None
            and progress_age_s >= STALL_AFTER_SECONDS
        )
        task = self._tasks.get(job_id)
        transport_dead = running and task is not None and task.done()
        stall_reason: Optional[str] = None
        if stalled or transport_dead:
            stall_reason = "transport_dead" if transport_dead else "no_progress"
        return JobSnapshot(
            job_id=job_id,
            kind=spec.kind,
            label=spec.label,
            owner_session_id=spec.owner_session_id,
            status=record["status"],
            started_at=record["started_at_wall"],
            elapsed_ms=elapsed_ms,
            result_summary=record["result_summary"],
            progress_age_s=progress_age_s,
            stalled=bool(stalled or transport_dead),
            stall_reason=stall_reason,
            cause=record.get("cause"),
            output_offset=self._output_offsets.get(job_id, 0),
            output_lossy=self._output_lossy.get(job_id, False),
        )

    @staticmethod
    def _snapshot_from_row(row: Dict[str, Any]) -> JobSnapshot:
        try:
            kind = JobKind(str(row.get("kind") or JobKind.AGENT.value))
        except ValueError:
            kind = JobKind.AGENT
        try:
            status = JobStatus(str(row.get("status") or JobStatus.FAILED.value))
        except ValueError:
            status = JobStatus.FAILED
        started_raw = row.get("started_at")
        try:
            started_at = datetime.fromtimestamp(
                float(started_raw),
                tz=timezone.utc,  # noqa: UP017 — py3.8 兼容
            )
        except (TypeError, ValueError, OSError):
            started_at = utc_now()
        return JobSnapshot(
            job_id=str(row["job_id"]),
            kind=kind,
            label=str(row.get("label") or ""),
            owner_session_id=str(row.get("owner_session_id") or ""),
            status=status,
            started_at=started_at,
            elapsed_ms=0,
            result_summary=row.get("result_summary"),
            progress_age_s=None,
            stalled=False,
            cause=row.get("cause"),
            output_offset=int(row.get("output_offset") or 0),
            output_lossy=bool(row.get("output_lossy")),
        )

    # ─── 持久化 / 输出文件 ───────────────────────────────────────────

    def _output_dir(self) -> Path:
        base = Path(os.environ.get("SAGE_USER_DATA_DIR") or "backend/data")
        return base / "background_jobs"

    def _prepare_output_file(self, job_id: str) -> None:
        try:
            directory = self._output_dir()
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{job_id}.log"
            path.touch(exist_ok=True)
            self._output_paths[job_id] = path
            self._output_offsets[job_id] = path.stat().st_size
            self._output_lossy[job_id] = False
        except OSError:  # noqa: BLE001 — 落盘失败不影响作业执行
            logger.debug("job output file unavailable id=%s", job_id, exc_info=True)
            self._output_paths[job_id] = None
            self._output_offsets[job_id] = 0
            self._output_lossy[job_id] = True

    def _append_output_file(self, job_id: str, lines: List[str]) -> None:
        if not lines:
            return
        path = self._output_paths.get(job_id)
        if path is None:
            return
        payload = ("\n".join(lines) + "\n").encode("utf-8", errors="replace")
        try:
            with path.open("ab") as handle:
                handle.write(payload)
            self._output_offsets[job_id] = (
                self._output_offsets.get(job_id, 0) + len(payload)
            )
        except OSError:  # noqa: BLE001
            self._output_lossy[job_id] = True
            logger.debug("job output append failed id=%s", job_id, exc_info=True)

    def _persist_rows(self, job_id: str) -> Dict[str, Any]:
        record = self._jobs[job_id]
        spec: JobSpec = record["spec"]
        return {
            "job_id": job_id,
            "kind": spec.kind.value,
            "label": spec.label,
            "owner_session_id": spec.owner_session_id,
            "boot_id": self._boot_id,
            "status": record["status"].value,
            "started_at": record["started_at_wall"].timestamp(),
            "last_progress_at": record.get("last_progress_wall"),
            "progress_reason": record.get("progress_reason"),
            "output_path": (
                str(self._output_paths[job_id])
                if self._output_paths.get(job_id) is not None
                else None
            ),
            "output_offset": self._output_offsets.get(job_id, 0),
            "output_lossy": self._output_lossy.get(job_id, False),
            "result_summary": record.get("result_summary"),
            "error": record.get("error"),
            "cause": record.get("cause"),
            "notified": False,
            "updated_at": utc_now().isoformat(),
            "pid": record.get("pid"),
            "proc_start_token": record.get("proc_start_token"),
        }

    def _persist_now(self, job_id: str) -> None:
        if self._repo is None:
            return
        try:
            self._repo.upsert(self._persist_rows(job_id))
            self._last_persist[job_id] = time.monotonic()
        except Exception:  # noqa: BLE001 — 持久化失败不阻断作业
            logger.debug("job persist failed id=%s", job_id, exc_info=True)

    def _persist_throttled(self, job_id: str) -> None:
        if self._repo is None:
            return
        now = time.monotonic()
        if now - self._last_persist.get(job_id, 0.0) < PERSIST_INTERVAL_SECONDS:
            return
        try:
            self._repo.touch(
                job_id,
                last_progress_at=time.time(),
                progress_reason=self._jobs[job_id].get("progress_reason"),
                output_offset=self._output_offsets.get(job_id, 0),
                output_lossy=self._output_lossy.get(job_id, False),
                updated_at=utc_now().isoformat(),
            )
            self._last_persist[job_id] = now
        except Exception:  # noqa: BLE001
            logger.debug("job touch failed id=%s", job_id, exc_info=True)

    def _persist_terminal(self, job_id: str) -> None:
        if self._repo is None:
            return
        record = self._jobs.get(job_id)
        if record is None:
            return
        try:
            self._repo.mark_terminal(
                job_id,
                status=record["status"].value,
                result_summary=record.get("result_summary"),
                error=record.get("error"),
                cause=record.get("cause"),
                updated_at=utc_now().isoformat(),
            )
        except Exception:  # noqa: BLE001
            logger.debug(
                "job terminal persist failed id=%s", job_id, exc_info=True
            )


_registry: Optional[JobRegistry] = None


def get_job_registry() -> JobRegistry:
    """获取全局 JobRegistry 单例。"""
    global _registry
    if _registry is None:
        _registry = JobRegistry()
    return _registry


def reset_job_registry() -> None:
    """重置单例（测试用）。"""
    global _registry
    _registry = None


__all__ = [
    "JobKind",
    "JobRegistry",
    "JobSnapshot",
    "JobSpec",
    "JobStatus",
    "OUTPUT_RING_LINES",
    "MAX_OUTPUT_LINE_CHARS",
    "PERSIST_INTERVAL_SECONDS",
    "REGISTRY_BOOT_ID",
    "STOP_GRACE_SECONDS",
    "STALL_AFTER_SECONDS",
    "get_job_registry",
    "reset_job_registry",
]
