"""启动期 lane 状态对账（2026-12-04，智能体能力优化 M7；2026-12-16 P2-T 有界自动续跑）。

进程崩溃后，内存中的 lane 状态丢失，但 SQLite 里的 ``orch_lanes`` 仍停留在
``running`` 状态且心跳超时。本模块在启动期扫描这些孤儿 lane：

1. 查 ``orch_lanes`` 中 ``status='running'`` 且心跳超时的 lane（经
   ``LaneRegistry.get_stalled_lanes``）。
2. 判为 **orphaned** → lane 置 ``failed``，``error="orphaned_after_restart"``。
3. 对所属 run 仍为 ``running`` 的孤儿 lane，按持久化任务板做**有界自动续跑**
   （P2-T，对标 opencode claim+resume_attempts / hermes claim_auto_resume）：
   - ``resume_attempts < max_resume_attempts``（默认 2，env
     ``SAGE_ORCH_MAX_RESUME_ATTEMPTS``，0 = 关闭）→ write-ahead 递增
     ``resume_attempts``（先记账再续跑）、任务行回到 ``pending``、释放 claim，
     记入 ``resumed_task_ids``；
   - 超限/未授予 → 任务行置 ``failed``
     （``orphaned_after_restart: resume_attempts_exhausted``），记入
     ``exhausted_task_ids``，等人工 rerun。
4. 其所属 run 的 ``orch_runs.status`` 仍为 ``running`` → 置 ``interrupted``
   （可经 rerunFailed / auto-resume 继续）。

> **历史说明**：``heartbeat.check_heartbeats()`` 曾在 2026-12-05 修复秒/毫秒
> 单位混用；2026-12-06 起 ``LaneHeartbeatPinger`` 在 lane 执行期间持续刷新
> 心跳，monitor 的 STALLED 判定恢复有效。启动期对账仍**只用**
> ``LaneRegistry.get_stalled_lanes`` / ``LaneFreshness``（不依赖 monitor 的
> 内存状态），这一边界保持不变。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Optional

from backend.data.database import get_database
from backend.data.orch_run_repo import OrchRunRepository
from backend.data.orch_task_repo import OrchTaskRepository
from backend.orchestration.lane_registry import LaneRegistry
from backend.orchestration.models import LaneStatus
from backend.orchestration.task_board import (
    RESUME_PROMPT,
    TaskBoard,
    max_resume_attempts as read_max_resume_attempts,
)

logger = logging.getLogger(__name__)

__all__ = ["reconcile_orphaned_lanes", "ReconciliationResult"]

#: 启动期对账使用的 claim owner（force 抢占已死执行者 claim）。
RECOVERY_OWNER = "lane_recovery"


@dataclass
class ReconciliationResult:
    """对账结果摘要。"""

    orphaned_lane_ids: List[str]
    interrupted_run_ids: List[str]
    #: P2-T：有界自动续跑授予（任务已回到 pending 且 resume_attempts+1）。
    resumed_task_ids: List[str] = field(default_factory=list)
    #: P2-T：续跑次数耗尽（任务已置 failed attempts_exhausted，等人工处理）。
    exhausted_task_ids: List[str] = field(default_factory=list)
    #: 重启恢复提示（中断时工具结果视为未知，先验证再重试副作用）。
    resume_prompt: str = RESUME_PROMPT


def _get_run_id_by_task_id(task_id: str) -> Optional[str]:
    """从 ``orch_tasks`` 按 task_id 反查 run_id。

    Lane 只持 task_id，不直接绑 run_id；需经 orch_tasks 桥接。返回 None 表示
    该 task 未持久化（可能从未进入 dispatcher 派发阶段）。
    """
    conn = get_database().get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT run_id FROM orch_tasks WHERE task_id = ? LIMIT 1",
        (task_id,),
    )
    row = cursor.fetchone()
    return row["run_id"] if row else None


def reconcile_orphaned_lanes(
    registry: Optional[LaneRegistry] = None,
    stalled_after_ms: int = 300_000,
    max_resume_attempts: Optional[int] = None,
) -> ReconciliationResult:
    """启动期对账：孤儿 lane 置 failed；可续跑任务有界自动续跑。

    :param registry: 可选注入的 LaneRegistry（测试用）；缺省走全局单例。
    :param stalled_after_ms: 心跳超时阈值（毫秒）。默认 300_000（5 分钟）。
    :param max_resume_attempts: 单任务续跑上限；缺省读 env
        ``SAGE_ORCH_MAX_RESUME_ATTEMPTS``（默认 2，0 = 关闭自动续跑）。
    :return: 对账结果（孤儿 lane、interrupted run、已续跑/耗尽的 task id）。
    """
    registry = registry or LaneRegistry()
    stalled = registry.get_stalled_lanes(stalled_after_ms=stalled_after_ms)
    if not stalled:
        return ReconciliationResult(orphaned_lane_ids=[], interrupted_run_ids=[])

    attempt_limit = (
        read_max_resume_attempts()
        if max_resume_attempts is None
        else int(max_resume_attempts)
    )
    task_repo = OrchTaskRepository()
    board = TaskBoard(repo=task_repo)
    run_repo = OrchRunRepository()

    orphaned_lane_ids: List[str] = []
    resumed_task_ids: List[str] = []
    exhausted_task_ids: List[str] = []
<<<<<<< HEAD
    affected_run_ids = set()
=======
    affected_run_ids: set[str] = set()
>>>>>>> origin/main
    for lane in stalled:
        if lane.status != LaneStatus.RUNNING:
            # get_stalled_lanes 已过滤，但防御性再判一次
            continue
        registry.mark_failed(lane.lane_id, error="orphaned_after_restart")
        orphaned_lane_ids.append(lane.lane_id)
        # v30（2026-12-05）：lane 自带 run_id 时直接使用，避免 task_id 反查在
        # 并发 run 同名任务下归属不定；旧行（run_id 为 NULL）回退反查。
        run_id = lane.run_id or _get_run_id_by_task_id(lane.task_id)
        if run_id:
            affected_run_ids.add(run_id)
            resumed = False
            try:
                run = run_repo.get(run_id)
                run_running = bool(run and run.status == "running")
                task_row = task_repo.get(run_id, lane.task_id)
                if run_running and attempt_limit > 0 and task_row is not None:
                    attempts = board.try_claim_auto_resume(
                        run_id,
                        lane.task_id,
                        owner=RECOVERY_OWNER,
                        max_attempts=attempt_limit,
                        force=True,
                    )
                    if isinstance(attempts, int):
                        # write-ahead 记账已完成；释放 claim 让 dispatcher/rerun 接管
                        try:
                            board.release(run_id, lane.task_id, owner=RECOVERY_OWNER)
                        except Exception:  # noqa: BLE001 — 释放失败不阻塞对账
                            logger.debug("孤儿任务 claim 释放失败", exc_info=True)
                        resumed = True
                        resumed_task_ids.append(lane.task_id)
                        logger.warning(
                            "孤儿任务有界自动续跑：run=%s task=%s "
                            "attempts=%d/%d → pending",
                            run_id,
                            lane.task_id,
                            attempts,
                            attempt_limit,
                        )
                if not resumed:
                    # 已耗尽（或关闭自动续跑）→ 任务行置 failed，等人工 rerun
                    if run_running and attempt_limit > 0 and task_row is not None:
                        exhausted_task_ids.append(lane.task_id)
                        error_text = (
                            "orphaned_after_restart: resume_attempts_exhausted"
                        )
                        logger.warning(
                            "孤儿任务续跑次数耗尽：run=%s task=%s → failed",
                            run_id,
                            lane.task_id,
                        )
                    else:
                        error_text = "orphaned_after_restart"
                    task_repo.mark_failed(run_id, lane.task_id, error_text)
            except Exception as task_exc:  # noqa: BLE001 — 任务行对账不阻塞 run 对账
                logger.debug(
                    "孤儿任务行对账失败 run=%s task=%s: %s",
                    run_id,
                    lane.task_id,
                    task_exc,
                )
        logger.warning(
            "孤儿 lane 对账：lane_id=%s task_id=%s → failed (orphaned_after_restart)",
            lane.lane_id,
            lane.task_id,
        )

    interrupted_run_ids: List[str] = []
    for run_id in affected_run_ids:
        run = run_repo.get(run_id)
        if run and run.status == "running":
            run_repo.update_status(run_id, "interrupted")
            interrupted_run_ids.append(run_id)
            logger.warning(
                "孤儿 lane 所属 run 对账：run_id=%s → interrupted",
                run_id,
            )

    return ReconciliationResult(
        orphaned_lane_ids=orphaned_lane_ids,
        interrupted_run_ids=interrupted_run_ids,
        resumed_task_ids=resumed_task_ids,
        exhausted_task_ids=exhausted_task_ids,
    )
