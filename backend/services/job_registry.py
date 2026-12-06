"""JobRegistry —— 后台作业统一注册表。

对标 deepseek-harness ``JobRegistry``，为 sage 的后台作业提供：

- **统一注册**：任何后台工作（后台子代理、长跑脚本、闲时任务）都登记为
  一个 Job，获得 job_id，可查询、可取消。
- **owner 隔离**：并发上限按 owner（会话）独立计数，一个会话不能占满全局
  名额；owner 消失时其在飞 job 随之中止（生命周期绑定）。
- **状态快照**：``list_jobs(owner)`` 返回只读 ``JobSnapshot`` 列表，供 API
  与通知层直接序列化。

本模块是进程内单例（``get_job_registry()``），不落库——作业是短生命周期的
进程内活动，持久化由各自子系统负责（TEC 的 TaskRunLedger 等）。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set

from backend.domain.job import (
    JobKind,
    JobSnapshot,
    JobSpec,
    JobStatus,
)
from backend.domain.time_utils import utc_now

logger = logging.getLogger(__name__)

#: 每个 job 保留的输出行数（输出环上限）。
OUTPUT_RING_LINES = 50

#: 单行输出最大字符数（防止超长行撑爆内存 / 响应体）。
MAX_OUTPUT_LINE_CHARS = 500

#: 运行中 job 超过该时长（秒）无进度信号即视为卡死（进度式卡死检测）。
STALL_AFTER_SECONDS = 600.0


class JobRegistry:
    """后台作业注册表（进程内）。

    线程安全性：所有状态变更都在 asyncio 单线程内同步完成，无 await 间隙，
    因此不需要显式锁。
    """

    #: 单个 owner 同时在飞的作业上限。
    MAX_CONCURRENT_PER_OWNER = 4

    #: 终态作业保留时长（秒）。超过后由 ``prune_terminal`` 回收，
    #: 防止长运行进程的 ``_jobs`` / ``_by_owner`` 无限膨胀。
    TERMINAL_TTL_SECONDS = 3600

    def __init__(self, max_concurrent_per_owner: Optional[int] = None) -> None:
        if max_concurrent_per_owner is not None:
            self.MAX_CONCURRENT_PER_OWNER = max_concurrent_per_owner
        # job_id → 运行态记录
        self._jobs: Dict[str, Dict[str, Any]] = {}
        # job_id → 可取消的 asyncio 任务
        self._tasks: Dict[str, asyncio.Task[Any]] = {}
        # owner → 在飞 job_id 集合
        self._by_owner: Dict[str, Set[str]] = {}

    # ─── 注册与查询 ──────────────────────────────────────────────────

    def register(self, spec: JobSpec) -> str:
        """登记一个作业，返回 job_id。

        登记时即占用 owner 的并发名额；若该 owner 已达上限则抛出
        ``RuntimeError``，由调用方决定是否降级。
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
        self._jobs[job_id] = {
            "spec": spec,
            "status": JobStatus.RUNNING,
            "started_at": now,
            "last_progress_at": now,
            "output": deque(maxlen=OUTPUT_RING_LINES),
            "ended_at": None,
            "result_summary": None,
        }
        self._by_owner.setdefault(spec.owner_session_id, set()).add(job_id)
        logger.info(
            "job registered id=%s kind=%s owner=%s",
            job_id,
            spec.kind.value,
            spec.owner_session_id,
        )
        return job_id

    def list_jobs(self, owner: Optional[str] = None) -> List[JobSnapshot]:
        """列出作业快照；``owner=None`` 时列出全部。"""
        job_ids = (
            list(self._by_owner.get(owner, ()))
            if owner is not None
            else list(self._jobs.keys())
        )
        return [s for s in (self._snapshot(jid) for jid in job_ids) if s is not None]

    def get(self, job_id: str) -> Optional[JobSnapshot]:
        """查询单个作业快照。"""
        return self._snapshot(job_id)

    def status_of(self, job_id: str) -> Optional[JobStatus]:
        """查询作业状态。"""
        record = self._jobs.get(job_id)
        return record["status"] if record else None

    def attach_task(self, job_id: str, task: asyncio.Task[Any]) -> None:
        """把 asyncio 任务绑定到 job，使其可被 registry 取消。"""
        self._tasks[job_id] = task

    # ─── 输出环与进度信号 ────────────────────────────────────────────

    def record_output(self, job_id: str, chunk: str) -> bool:
        """向作业输出环追加文本，并把该动作视为一次进度信号。

        只保留非空行；每行截断到 ``MAX_OUTPUT_LINE_CHARS``，环上限
        ``OUTPUT_RING_LINES``。未知作业返回 False。
        """
        record = self._jobs.get(job_id)
        if record is None:
            return False
        ring: Deque[str] = record["output"]
        for line in str(chunk).splitlines():
            if line.strip():
                ring.append(line[:MAX_OUTPUT_LINE_CHARS])
        record["last_progress_at"] = time.monotonic()
        return True

    def record_progress(self, job_id: str) -> bool:
        """显式进度心跳（无输出文本时使用）；未知作业返回 False。"""
        record = self._jobs.get(job_id)
        if record is None:
            return False
        record["last_progress_at"] = time.monotonic()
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

    def list_stalled(self, owner: Optional[str] = None) -> List[JobSnapshot]:
        """列出进度式卡死（``stalled``）的运行中作业。"""
        return [snapshot for snapshot in self.list_jobs(owner) if snapshot.stalled]

    # ─── 状态流转 ────────────────────────────────────────────────────

    def complete(self, job_id: str, summary: Optional[str] = None) -> None:
        """标记作业完成。"""
        self._finish(job_id, JobStatus.COMPLETED, summary)

    def fail(self, job_id: str, summary: Optional[str] = None) -> None:
        """标记作业失败。"""
        self._finish(job_id, JobStatus.FAILED, summary)

    def kill(self, job_id: str, summary: Optional[str] = None) -> bool:
        """标记作业被杀（不请求取消 asyncio 任务）。

        用于作业自身感知到取消/中止的场景——此时任务已经在取消流程中，
        再调 ``task.cancel()`` 会污染任务状态。
        """
        record = self._jobs.get(job_id)
        if record is None or record["status"].is_terminal:
            return False
        self._finish(job_id, JobStatus.KILLED, summary)
        logger.info("job killed id=%s", job_id)
        return True

    def cancel(self, job_id: str) -> bool:
        """取消作业。

        若绑定了 asyncio 任务则先请求其取消；作业状态置为 KILLED。
        返回是否成功取消（作业不存在或已终态时返回 False）。
        """
        record = self._jobs.get(job_id)
        if record is None or record["status"].is_terminal:
            return False

        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            self._request_task_cancel(task)
        self._finish(job_id, JobStatus.KILLED, "cancelled")
        logger.info("job cancelled id=%s", job_id)
        return True

    def on_owner_disposed(self, session_id: str) -> int:
        """owner 生命周期终结：中止其全部在飞作业。

        返回被中止的作业数。
        """
        job_ids = list(self._by_owner.get(session_id, ()))
        killed = 0
        for job_id in job_ids:
            if self.cancel(job_id):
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

    def _finish(
        self, job_id: str, status: JobStatus, summary: Optional[str]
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
        self._tasks.pop(job_id, None)

    def _snapshot(self, job_id: str) -> Optional[JobSnapshot]:
        record = self._jobs.get(job_id)
        if record is None:
            return None
        spec: JobSpec = record["spec"]
        now = time.monotonic()
        elapsed_ms = int((now - record["started_at"]) * 1000)
        last_progress = record.get("last_progress_at")
        progress_age_s: Optional[float] = None
        if last_progress is not None:
            progress_age_s = max(0.0, now - float(last_progress))
        stalled = (
            record["status"] is JobStatus.RUNNING
            and progress_age_s is not None
            and progress_age_s >= STALL_AFTER_SECONDS
        )
        return JobSnapshot(
            job_id=job_id,
            kind=spec.kind,
            label=spec.label,
            owner_session_id=spec.owner_session_id,
            status=record["status"],
            started_at=utc_now(),
            elapsed_ms=elapsed_ms,
            result_summary=record["result_summary"],
            progress_age_s=progress_age_s,
            stalled=stalled,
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
    "get_job_registry",
    "reset_job_registry",
]
