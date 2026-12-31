"""崩溃恢复扫描（TEC M0.5，G2 止血）。

对标 ZCode ``recoverInterrupted()`` app 单例：
进程启动时扫描 SQLite 中处于 RUNNING 但实际已无对应 ``asyncio.Task``
持有的目标，将其回退到 **PAUSED**（释放 claim），避免目标因进程崩溃
永久卡死在 RUNNING，同时保证重启后**不会自动续跑**（Phase 2：用户需显式
resume，避免崩溃循环自我放大）。

两种恢复条件：
1. **lease 过期**：``lease_expires_at < utc_now()`` — 执行进程已死或长时间无心跳
2. **进程内孤儿**：``claim_running=1`` 但 ``_active_loop_tasks`` 中无对应 task
   — 进程内协程意外取消但未触发 finally 释放

两者都调用 ``GoalRepository.reset_running_to_paused()`` 并推一条暂停通知。

WAITING（G9）目标不持有 claim，lease / 孤儿扫描都找不到，额外做一次
显式扫描：``find_waiting_goals()`` → ``reset_waiting_to_paused()``，
同样回退到 PAUSED 并推送通知，不自动续跑。

定时任务（``scheduled_tasks``）同构处理：它没有 PENDING/RUNNING 状态机，
只有 SQL 认领租约；进程崩溃时 ``SchedulerService._fire`` 的 finally 不会
执行，认领会残留 —— 由 ``recover_interrupted_scheduled_tasks()`` 在租约
过期后释放。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from backend.data.database import get_database
from backend.data.goal_repository import GoalRepository
from backend.services.scheduler_repository import ScheduledTaskRepository
from backend.utils.sage_home import sage_home
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: 当前进程内正在执行的目标 ID → asyncio.Task 映射。
#: ``goal_service._execute_loop`` 在启动/结束时更新此字典。
_active_loop_tasks: Dict[str, asyncio.Task] = {}

#: G11：中断轮结算的活跃时长上界。心跳缺失或异常滞后时，按
#: ``started_at + cap`` 封顶，避免崩溃恢复把停机间隙计入活跃时长。
INTERRUPTED_ROUND_SETTLE_CAP_SECONDS = 3600

#: G21：最近一次启动期恢复报告（收件箱 / 诊断用）。
#: 结构：``{"recovered_at": ISO-8601, "goals": [...], "orphaned_rounds": [...]}``。
_last_recovery_report: Optional[Dict[str, Any]] = None

#: G24：持久化历史最多保留的报告条数。
RECOVERY_HISTORY_MAX = 10


def get_last_recovery_report() -> Optional[Dict[str, Any]]:
    """返回最近一次启动期恢复报告（深拷贝）；尚未恢复过返回 None。"""
    if _last_recovery_report is None:
        return None
    return json.loads(json.dumps(_last_recovery_report, ensure_ascii=False))


# ─── G24：恢复报告持久化（用户目录 JSON，fail-open）───────────────────────


def _default_history_path() -> Path:
    """恢复历史文件路径：``sage_home()/goal_recovery_reports.json``。"""
    return sage_home() / "goal_recovery_reports.json"


def _load_history(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """读历史（缺失 / 损坏 / 非数组 → []，绝不抛错）。"""
    target = path or _default_history_path()
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except FileNotFoundError:
        return []
    except Exception:  # noqa: BLE001 — 读失败按空历史处理
        logger.warning("recovery history read failed: %s", target, exc_info=True)
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _write_history(
    history: List[Dict[str, Any]], path: Optional[Path] = None
) -> None:
    """原子写历史（tmp + os.replace）；失败仅告警。"""
    target = path or _default_history_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(
            json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        tmp.replace(target)
    except Exception:  # noqa: BLE001 — 持久化失败不得阻断恢复主流程
        logger.warning("recovery history write failed: %s", target, exc_info=True)


def persist_last_recovery_report(path: Optional[Path] = None) -> None:
    """G24：把最近一次恢复报告 upsert 进持久化历史（按 recovered_at 去重）。

    ``recover_interrupted_goals()`` 与 ``recover_orphaned_goal_rounds()``
    结束时各调用一次；同一 ``recovered_at`` 的报告替换而不追加，截断到
    最近 ``RECOVERY_HISTORY_MAX`` 条。无报告时静默返回。
    """
    if _last_recovery_report is None:
        return
    report = json.loads(
        json.dumps(_last_recovery_report, ensure_ascii=False)
    )
    history = _load_history(path)
    key = report.get("recovered_at")
    replaced = False
    for index, item in enumerate(history):
        if item.get("recovered_at") == key:
            history[index] = report
            replaced = True
            break
    if not replaced:
        history.append(report)
    _write_history(history[-RECOVERY_HISTORY_MAX:], path)


def get_recovery_history(
    path: Optional[Path] = None, limit: int = 20
) -> List[Dict[str, Any]]:
    """G24：返回持久化的恢复报告历史（按 recovered_at 倒序，深拷贝）。"""
    history = _load_history(path)
    history.sort(key=lambda item: str(item.get("recovered_at") or ""), reverse=True)
    capped = max(int(limit), 1)
    return json.loads(json.dumps(history[:capped], ensure_ascii=False))


def register_loop_task(goal_id: str, task: asyncio.Task) -> None:
    """注册执行循环 task（goal_service 在 asyncio.create_task 后调用）。"""
    _active_loop_tasks[goal_id] = task


def unregister_loop_task(goal_id: str) -> None:
    """注销执行循环 task（_execute_loop finally 块调用）。"""
    _active_loop_tasks.pop(goal_id, None)


def get_active_goal_ids() -> Set[str]:
    """返回当前进程内持有活跃 task 的目标 ID 集合。"""
    for goal_id, task in list(_active_loop_tasks.items()):
        if task.done() is True:
            _active_loop_tasks.pop(goal_id, None)
    return set(_active_loop_tasks.keys())


def _notify_recovered_pause(repo: GoalRepository, goal_id: str) -> None:
    """恢复后推一条 paused 通知（fail-open）。"""
    try:
        from backend.services.notification_outbox import push_goal_notification

        goal = repo.get(goal_id)
        if goal is not None:
            push_goal_notification(goal)
    except Exception:  # noqa: BLE001 — 通知失败不影响恢复
        logger.debug("goal recovery notification failed", exc_info=True)


def _settle_interrupted_rounds(repo: GoalRepository, goal_id: str) -> int:
    """G11：结算被打断轮次的活跃时长（fail-open）。

    ``reset_running_to_paused()`` 会按重启时刻收口开放轮账本行——把
    进程崩溃后的停机间隙也算进活跃时长。这里先行按最后心跳
    （``min(heartbeat_at or started_at, started_at + cap)``）结算，
    让 ``_active_seconds`` 拿到真实量级的时长。

    Returns:
        本次补进 JSON 轮次的结算数（异常时返回 0）。
    """
    try:
        settled = repo.settle_interrupted_rounds(
            goal_id, INTERRUPTED_ROUND_SETTLE_CAP_SECONDS
        )
        if settled:
            logger.info(
                "goal %s: settled %d interrupted round(s) by heartbeat",
                goal_id,
                settled,
            )
        return int(settled or 0)
    except Exception:  # noqa: BLE001 — 结算失败退回 reset 的保守收口
        logger.warning(
            "goal %s: interrupted round settle failed (ignored)",
            goal_id,
            exc_info=True,
        )
        return 0


def recover_interrupted_goals(
    goal_repo: Optional[GoalRepository] = None,
) -> int:
    """扫描并恢复卡死的 RUNNING 目标。

    Phase 2：回退到 PAUSED（不是 PENDING），重启后需用户显式 resume。
    返回本次恢复的目标数量。应在后端启动时调用一次（main.py startup hook）。

    G21：同时把本次恢复明细记录到模块级报告（``get_last_recovery_report()``
    可取），供收件箱 / 诊断展示"上次崩溃后系统替我做了什么"。
    """
    global _last_recovery_report
    repo = goal_repo or GoalRepository()
    recovered = 0
    recovered_ids: Set[str] = set()
    recovered_entries: List[Dict[str, Any]] = []

    # 1. lease 过期扫描
    expired = repo.find_expired_claims()
    for goal in expired:
        # G11：reset 之前按最后心跳结算中断轮（reset 会按 now 收口过记时长）
        settled = _settle_interrupted_rounds(repo, goal.id)
        if repo.reset_running_to_paused(goal.id):
            logger.warning(
                "Recovered lease-expired goal %s → PAUSED (lease_expires_at passed)",
                goal.id,
            )
            _notify_recovered_pause(repo, goal.id)
            recovered += 1
            recovered_ids.add(goal.id)
            recovered_entries.append(
                {
                    "goal_id": goal.id,
                    "reason": "lease_expired",
                    "settled_rounds": settled,
                }
            )

    # 2. 进程内孤儿扫描（当前进程刚启动，_active_loop_tasks 为空，
    #    所有 claim_running=1 的都是孤儿）
    active_ids = get_active_goal_ids()
    orphans = repo.find_orphaned_running(active_ids)
    for goal in orphans:
        if goal.id in recovered_ids:
            continue  # 已被上一步处理
        settled = _settle_interrupted_rounds(repo, goal.id)
        if repo.reset_running_to_paused(goal.id):
            logger.warning(
                "Recovered orphaned goal %s → PAUSED (no active asyncio.Task)",
                goal.id,
            )
            _notify_recovered_pause(repo, goal.id)
            recovered += 1
            recovered_ids.add(goal.id)
            recovered_entries.append(
                {
                    "goal_id": goal.id,
                    "reason": "orphan",
                    "settled_rounds": settled,
                }
            )

    # 3. WAITING 扫描（G9）：等待中的目标不持有 claim，lease/孤儿扫描
    #    都找不到它们，需显式回退。与 RUNNING 恢复一致：不自动续跑。
    waiting_goals = repo.find_waiting_goals()
    waiting_changed = repo.reset_waiting_to_paused()
    for goal in waiting_goals:
        logger.warning(
            "Recovered waiting goal %s → PAUSED (process restarted)",
            goal.id,
        )
        _notify_recovered_pause(repo, goal.id)
        recovered += 1
        recovered_ids.add(goal.id)
        recovered_entries.append(
            {
                "goal_id": goal.id,
                "reason": "waiting",
                "settled_rounds": 0,
            }
        )
    if waiting_changed != len(waiting_goals):  # pragma: no cover — 并发写边界
        logger.info(
            "Task recovery: waiting reset changed %d row(s) for %d scanned goal(s)",
            waiting_changed,
            len(waiting_goals),
        )

    _last_recovery_report = {
        "recovered_at": utc_now().isoformat(),
        "goals": recovered_entries,
        "orphaned_rounds": [],
    }
    persist_last_recovery_report()  # G24：持久化（fail-open）
    if recovered > 0:
        logger.info("Task recovery: restored %d goal(s) to PAUSED", recovered)
    return recovered


def recover_orphaned_goal_rounds(
    goal_repo: Optional[GoalRepository] = None,
) -> int:
    """G21：崩溃对账 —— 结算非 RUNNING 目标的开放轮账本行（不改目标状态）。

    RUNNING 目标在 ``recover_interrupted_goals()`` 里随 reset 一起结算；
    但 PAUSED / BLOCKED / CANCELLED 等非 RUNNING 状态目标遗留的开放轮
    账本行（崩溃前最后一段）不会被任何扫描覆盖。这里按最后心跳统一
    结算，让活跃时长统计闭环。fail-safe：任何异常仅告警，返回 0。

    Returns:
        本次结算的开放轮总数。
    """
    global _last_recovery_report
    try:
        repo = goal_repo or GoalRepository()
        settled_total = 0
        orphaned: List[Dict[str, Any]] = []
        for goal_id in repo.find_goals_with_orphaned_open_rounds():
            settled = _settle_interrupted_rounds(repo, goal_id)
            if settled:
                orphaned.append(
                    {"goal_id": goal_id, "settled_rounds": settled}
                )
                settled_total += settled
        if _last_recovery_report is None:
            _last_recovery_report = {
                "recovered_at": utc_now().isoformat(),
                "goals": [],
                "orphaned_rounds": [],
            }
        _last_recovery_report["orphaned_rounds"] = orphaned
        persist_last_recovery_report()  # G24：持久化（同 recovered_at upsert）
        if settled_total:
            logger.info(
                "Task recovery: settled %d orphaned goal round(s) across %d goal(s)",
                settled_total,
                len(orphaned),
            )
        return settled_total
    except Exception:  # noqa: BLE001 — 对账失败不得阻断启动
        logger.exception("orphaned goal round recovery failed (ignored)")
        return 0


def recover_interrupted_scheduled_tasks(
    scheduler_repo: Optional[ScheduledTaskRepository] = None,
) -> int:
    """回收租约过期的定时任务认领（TEC M0.4）+ 滞留 ``last_status='running'`` 恢复（B2）。

    定时任务没有状态机，只有 claim 租约：进程崩溃时 ``_fire`` 的 finally
    不会执行，认领会一直残留 —— 该任务将永远无法被再次触发。租约过期后
    在此释放认领。

    同时处理 B2 advance-before-execute 滞留（TEC v2 B2）：进程崩溃时
    ``last_status='running'`` 行无法进入终态，启动期统一收口为 ``'failed'``。

    返回本次释放的认领数量 + 恢复的滞留 running 数量。
    """
    repo = scheduler_repo or ScheduledTaskRepository(get_database())
    claims_released = 0
    for task_id in repo.find_expired_claims():
        if repo.reset_claim(task_id):
            logger.warning(
                "Recovered lease-expired scheduled task %s (lease_expires_at passed)",
                task_id,
            )
            claims_released += 1
    # B2 advance-before-execute 滞留恢复：把 last_status='running' 行
    # 批量回退到 'failed'。进程崩溃时 _fire() 的 finally 未执行。
    interrupted = 0
    try:
        interrupted = repo.set_last_status_failed_for_running("进程中断")
        if interrupted:
            logger.warning(
                "Task recovery: marked %d scheduled task(s) with "
                "last_status='running' as failed",
                interrupted,
            )
    except Exception:  # noqa: BLE001 — 滞留恢复失败不得阻断启动
        logger.exception("scheduled task last_status recovery failed (ignored)")
    total = claims_released + interrupted
    if total > 0:
        logger.info(
            "Task recovery: released %d scheduled task claim(s), "
            "recovered %d last_status='running'",
            claims_released,
            interrupted,
        )
    return total


def recover_interrupted_occurrences(
    occurrence_repo: Optional[Any] = None,
    cutoff_seconds: int = 900,
) -> int:
    """启动期把滞留 ``running`` 的槽位标记 ``unknown``（Phase 1）。

    进程崩溃时 ``SchedulerService._fire`` 的 finally 未执行，occurrence 会
    滞留在 running。槽位账本的 at-most-once 语义要求它们不再被重跑 ——
    标记 unknown 后可被诊断，但 ``begin()`` 会拒绝再次认领。
    """
    from backend.data.scheduled_occurrence_repository import (
        ScheduledOccurrenceRepository,
    )

    try:
        repo = occurrence_repo or ScheduledOccurrenceRepository(get_database())
        cutoff = (utc_now() - timedelta(seconds=cutoff_seconds)).isoformat()
        count = repo.fail_stale_running(cutoff)
    except Exception:  # noqa: BLE001 — 恢复失败不阻断启动
        logger.exception("occurrence recovery failed (ignored)")
        return 0
    if count:
        logger.warning(
            "Occurrence recovery: marked %d stale running slot(s) as unknown",
            count,
        )
    return count


def recover_lost_background_jobs(
    stale_seconds: int = 120,
    registry: Optional[Any] = None,
) -> int:
    """启动期对账后台作业：处理"上一世代"遗留的活跃作业。

    v36：JobRegistry 运行态落库后，进程崩溃/重启时不会再有作业静默消失。
    为避免多实例误伤（另一个存活实例仍在更新行），只处理 ``updated_at``
    早于 ``stale_seconds`` 的活跃行；正常存活实例的进度节流写会让行保持
    新鲜。

    J10（v44）三态分流——陈旧活跃行若带 ``pid``：

    - 双因子判定 ``running``：进程仍活着 → 交给 registry ``adopt_from_row``
      重挂（不启动新执行体、不推丢失通知）；adopt 失败保守跳过。
    - ``reused`` / ``gone``：PID 已被复用或进程消失 → 已 adopt 的记录由
      ``reconcile_adopted`` 结算终态；无内存记录的行 ``mark_lost`` 兜底。
      两者都推一条 background_task 丢失通知。
    - 无 ``pid`` 的行维持 v36 行为：``mark_lost`` + 通知。

    fail-safe：任何异常仅告警，不阻断启动。返回标记 lost 的行数。
    """
    from backend.data.background_job_repository import BackgroundJobRepository

    try:
        if registry is None:
            try:
                from backend.services.job_registry import get_job_registry

                registry = get_job_registry()
            except Exception:  # noqa: BLE001 — 注册表不可用则退化行级对账
                logger.debug("job registry unavailable for recovery", exc_info=True)
                registry = None
        from backend.tools.subprocess_util import classify_process_fate

        repo = BackgroundJobRepository(get_database())
        cutoff = (utc_now() - timedelta(seconds=stale_seconds)).isoformat()
        lost = 0

        def _notify_lost(job_id: str, row: Dict[str, Any]) -> None:
            try:
                from backend.services.notification_outbox import (
                    push_job_lost_notification,
                )

                push_job_lost_notification(
                    job_id,
                    str(row.get("label") or job_id),
                    str(row.get("owner_session_id") or "") or None,
                )
                repo.mark_notified(job_id)
            except Exception:  # noqa: BLE001 — 通知失败不影响对账
                logger.debug("job lost notification failed id=%s", job_id)

        for row in repo.list_active():
            updated_at = str(row.get("updated_at") or "")
            if updated_at and updated_at >= cutoff:
                continue  # 另一个存活实例仍在推进
            job_id = str(row["job_id"])
            pid = row.get("pid")
            if pid:
                fate = classify_process_fate(int(pid), row.get("proc_start_token"))
                if fate == "running":
                    if registry is not None and not registry.has_job(job_id):
                        try:
                            registry.adopt_from_row(row)
                        except Exception:  # noqa: BLE001 — adopt 失败保守跳过
                            logger.warning(
                                "job adopt failed id=%s", job_id, exc_info=True
                            )
                    continue
                if registry is not None and registry.has_job(job_id):
                    if not registry.reconcile_adopted(job_id, fate):
                        # 本进程正常持有的作业：交给它自己的状态机收尾。
                        continue
                else:
                    reason = (
                        "process pid was reused by another program"
                        if fate == "reused"
                        else "process exited after backend restart (result unknown)"
                    )
                    repo.mark_lost(job_id, reason, utc_now().isoformat())
                _notify_lost(job_id, row)
                lost += 1
                continue
            repo.mark_lost(
                job_id,
                "process restarted before job finished",
                utc_now().isoformat(),
            )
            _notify_lost(job_id, row)
            lost += 1
        if lost:
            logger.warning(
                "Job recovery: marked %d stale background job(s) as lost", lost
            )
        return lost
    except Exception:  # noqa: BLE001 — 对账失败不阻断启动
        logger.exception("background job lost recovery failed (ignored)")
        return 0


def recover_orphaned_ledger_runs() -> int:
    """启动期把 ``task_run_ledger`` 中滞留的 ``state='running'`` 行标记为 ``failed``。

    进程崩溃时 ``begin()`` 已写入但 ``finish()/fail()`` 未来得及执行，
    行会滞留在 ``'running'``。fail-safe：任何失败仅告警，不阻断启动。

    Returns:
        本次恢复的行数。
    """
    from backend.services.task_core.run_ledger import get_task_run_ledger

    ledger = get_task_run_ledger()
    if ledger is None:
        return 0
    try:
        count = ledger.fail_all_running("进程中断/未正常终结")
        if count:
            logger.warning(
                "Ledger recovery: marked %d orphaned run(s) as failed", count
            )
        return count
    except Exception:  # noqa: BLE001 — 滞留恢复失败不得阻断启动
        logger.exception("ledger orphan recovery failed (ignored)")
        return 0
