"""持久化协作任务板（P2-T）。

在 ``orch_tasks`` 之上封装 write-ahead claim / 有界自动续跑账本，供
``ChatDispatcher``、``lane_recovery`` 与任务板 API 共用（对标 DSH
TeamTaskBoard CAS / openclaw Workboard / opencode claim+resume_attempts）：

- ``claim(run_id, task_id, owner)``：子代理真正开跑前落 claim（owner + 租约），
  CAS 阻止并发执行者重复跑同一任务；
- ``release(run_id, task_id, owner)``：终态/恢复释放 claim；
- ``try_claim_auto_resume(...)``：孤儿任务有界自动续跑 —— write-ahead 递增
  ``resume_attempts`` 并把任务回到 ``pending``（先记账再续跑），超限返回 None；
- ``snapshot(run_id)``：任务板快照（状态 / claim / resume_attempts / counts）。

上限由 env ``SAGE_ORCH_MAX_RESUME_ATTEMPTS`` 控制（默认 2；0 = 关闭自动续跑）。
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List, Optional

from backend.data.orch_task_repo import OrchTaskRepository

logger = logging.getLogger(__name__)

#: write-ahead claim 默认租约（30 分钟，> 单子任务默认 900s 超时）。
DEFAULT_CLAIM_LEASE_MS = 1_800_000

#: 进程崩溃后单任务有界自动续跑默认上限（0 = 关闭，全部等人工 rerun）。
DEFAULT_MAX_RESUME_ATTEMPTS = 2

ENV_MAX_RESUME_ATTEMPTS = "SAGE_ORCH_MAX_RESUME_ATTEMPTS"

#: 重启恢复提示：中断时的工具结果视为未知，先验证效果再重试副作用操作。
RESUME_PROMPT = (
    "上次运行被应用重启中断，已进入自动续跑；中断时的工具结果视为未知"
    "（UNKNOWN），请先检查 git status 与上一次工具调用的实际效果，"
    "确认未重复副作用后再继续。"
)

#: 契约：状态计数只统计以下已知状态（未知状态只进 total）。
_KNOWN_STATUSES = frozenset(
    {
        "done",
        "failed",
        "pending",
        "queued",
        "running",
        "paused",
        "cancelled",
        "skipped",
    }
)


def max_resume_attempts() -> int:
    """读取有界自动续跑上限（env 非负整数；非法/负数回落默认 2）。"""
    raw = os.environ.get(ENV_MAX_RESUME_ATTEMPTS)
    if raw is None or not str(raw).strip():
        return DEFAULT_MAX_RESUME_ATTEMPTS
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning(
            "忽略非法 %s=%r（回落默认 %d）",
            ENV_MAX_RESUME_ATTEMPTS,
            raw,
            DEFAULT_MAX_RESUME_ATTEMPTS,
        )
        return DEFAULT_MAX_RESUME_ATTEMPTS
    if value < 0:
        return DEFAULT_MAX_RESUME_ATTEMPTS
    return value


class TaskBoard:
    """持久化协作任务板（claim / 有界续跑 / 快照）。"""

    def __init__(self, repo: Optional[OrchTaskRepository] = None) -> None:
        self._repo = repo or OrchTaskRepository()

    def claim(
        self,
        run_id: str,
        task_id: str,
        owner: str,
        lease_ms: Optional[int] = None,
        now_ms: Optional[int] = None,
    ) -> bool:
        """write-ahead claim：开跑前落执行者 + 租约（CAS）。"""
        return self._repo.claim_task(
            run_id,
            task_id,
            owner,
            lease_ms=DEFAULT_CLAIM_LEASE_MS if lease_ms is None else lease_ms,
            now_ms=now_ms,
        )

    def release(
        self, run_id: str, task_id: str, owner: Optional[str] = None
    ) -> bool:
        """释放 claim（仅匹配 owner 才清理；owner=None 无条件清理）。"""
        return self._repo.release_claim(run_id, task_id, owner=owner)

    def try_claim_auto_resume(
        self,
        run_id: str,
        task_id: str,
        owner: str,
        max_attempts: Optional[int] = None,
        lease_ms: Optional[int] = None,
        now_ms: Optional[int] = None,
        force: bool = False,
    ) -> Optional[int]:
        """有界自动续跑 CAS：先记账（resume_attempts+1）再续跑。"""
        limit = max_resume_attempts() if max_attempts is None else int(max_attempts)
        return self._repo.try_claim_auto_resume(
            run_id,
            task_id,
            owner,
            max_attempts=limit,
            lease_ms=DEFAULT_CLAIM_LEASE_MS if lease_ms is None else lease_ms,
            now_ms=now_ms,
            force=force,
        )

    def snapshot(self, run_id: str) -> Dict[str, Any]:
        """任务板快照（状态 / claim / resume 账本 / counts）。"""
        tasks = self._repo.list_by_run(run_id)
        now = int(time.time() * 1000)
        counts: Dict[str, int] = {
            "total": len(tasks),
            "done": 0,
            "failed": 0,
            "pending": 0,
            "queued": 0,
            "running": 0,
            "paused": 0,
            "cancelled": 0,
            "skipped": 0,
            "active_claims": 0,
            "resume_pending": 0,
            "resume_attempts_total": 0,
        }
        items: List[Dict[str, Any]] = []
        for task in tasks:
            status = str(task.status)
            if status in _KNOWN_STATUSES:
                counts[status] += 1
            active_claim = bool(task.claim_owner) and (
                task.claim_expires_at is None or task.claim_expires_at > now
            )
            if active_claim:
                counts["active_claims"] += 1
            if task.resume_attempts > 0 and status != "done":
                counts["resume_pending"] += 1
            counts["resume_attempts_total"] += int(task.resume_attempts or 0)
            items.append(
                {
                    "task_id": task.task_id,
                    "agent_id": task.agent_id,
                    "goal": task.goal,
                    "status": status,
                    "error": task.error,
                    "retry_count": task.retry_count,
                    "claim_owner": task.claim_owner,
                    "claimed_at": task.claimed_at,
                    "claim_expires_at": task.claim_expires_at,
                    "resume_attempts": int(task.resume_attempts or 0),
                    "started_at": task.started_at,
                    "finished_at": task.finished_at,
                }
            )
        return {
            "run_id": run_id,
            "max_resume_attempts": max_resume_attempts(),
            "resume_prompt": RESUME_PROMPT,
            "counts": counts,
            "tasks": items,
        }


__all__ = [
    "DEFAULT_CLAIM_LEASE_MS",
    "DEFAULT_MAX_RESUME_ATTEMPTS",
    "ENV_MAX_RESUME_ATTEMPTS",
    "RESUME_PROMPT",
    "TaskBoard",
    "max_resume_attempts",
]
