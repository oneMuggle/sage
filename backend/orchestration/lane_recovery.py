"""启动期 lane 状态对账（2026-12-04，智能体能力优化 M7）。

进程崩溃后，内存中的 lane 状态丢失，但 SQLite 里的 ``orch_lanes`` 仍停留在
``running`` 状态且心跳超时。本模块在启动期扫描这些孤儿 lane：

1. 查 ``orch_lanes`` 中 ``status='running'`` 且心跳超时的 lane（经
   ``LaneRegistry.get_stalled_lanes``）。
2. 判为 **orphaned** → 置 ``failed``，``error="orphaned_after_restart"``。
3. 若其所属 run 的 ``orch_runs.status`` 仍为 ``running`` → 置 ``interrupted``，
   交由用户显式 ``rerunFailed`` 恢复（**不自动续跑**，避免重启后重复副作用）。

> **历史说明**：``heartbeat.check_heartbeats()`` 曾在 2026-12-05 修复秒/毫秒
> 单位混用；2026-12-06 起 ``LaneHeartbeatPinger`` 在 lane 执行期间持续刷新
> 心跳，monitor 的 STALLED 判定恢复有效。启动期对账仍**只用**
> ``LaneRegistry.get_stalled_lanes`` / ``LaneFreshness``（不依赖 monitor 的
> 内存状态），这一边界保持不变。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional

from backend.data.database import get_database
from backend.data.orch_run_repo import OrchRunRepository
from backend.data.orch_task_repo import OrchTaskRepository
from backend.orchestration.lane_registry import LaneRegistry
from backend.orchestration.models import LaneStatus

logger = logging.getLogger(__name__)

__all__ = ["reconcile_orphaned_lanes", "ReconciliationResult"]


@dataclass
class ReconciliationResult:
    """对账结果摘要。"""

    orphaned_lane_ids: List[str]
    interrupted_run_ids: List[str]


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
) -> ReconciliationResult:
    """启动期对账：把孤儿 RUNNING lane 置 failed，其所属 run 置 interrupted。

    :param registry: 可选注入的 LaneRegistry（测试用）；缺省走全局单例。
    :param stalled_after_ms: 心跳超时阈值（毫秒）。默认 300_000（5 分钟），与
        ``LaneRegistry.get_stalled_lanes`` 默认一致。
    :return: 对账结果（被置 failed 的 lane id 列表 + 被置 interrupted 的 run id 列表）。

    **不自动续跑**：run 置 interrupted 后交由用户显式 rerunFailed 恢复，避免
    重启后重复副作用（例如已发出的 API 调用、已写入的文件）。
    """
    registry = registry or LaneRegistry()
    stalled = registry.get_stalled_lanes(stalled_after_ms=stalled_after_ms)
    if not stalled:
        return ReconciliationResult(orphaned_lane_ids=[], interrupted_run_ids=[])

    orphaned_lane_ids: List[str] = []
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
            # C3（2026-12-05）：同步任务行失败 —— interrupted run 的未完成
            # 任务经 rerun-failed 续跑依赖任务状态可见。对账增强，fail-open。
            try:
                OrchTaskRepository().mark_failed(
                    run_id, lane.task_id, "orphaned_after_restart"
                )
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
    run_repo = OrchRunRepository()
    for run_id in affected_run_ids:
        run = run_repo.get(run_id)
        if run and run.status == "running":
            run_repo.update_status(run_id, "interrupted")
            interrupted_run_ids.append(run_id)
            logger.warning(
                "孤儿 lane 所属 run 对账：run_id=%s → interrupted（需用户显式 rerunFailed）",
                run_id,
            )

    return ReconciliationResult(
        orphaned_lane_ids=orphaned_lane_ids,
        interrupted_run_ids=interrupted_run_ids,
    )
