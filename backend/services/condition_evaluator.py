"""
闲时延迟执行系统 — 条件评估引擎

ConditionEvaluator 评估 ExecutionCondition 是否满足。
支持多条件 AND 语义：所有条件都满足才返回 True。

条件类型处理：
- IDLE: 查询 IdleDetector 空闲时长
- TIME_WINDOW: 委托 TimeWindowManager
- RESOURCE: 系统资源检查（当前乐观默认，无 psutil）
- NO_ACTIVE_TASKS: 检查是否有 RUNNING 状态的 Goal
- MANUAL: 永不自动满足（需用户手动触发）
- FILE: G19 文件事件（存在 / 最近 N 分钟被修改）
- TASK: G19 定时任务事件（最近 N 分钟成功执行）
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Callable, List, Optional

from backend.domain.execution_conditions import (
    ConditionType,
    ExecutionCondition,
)

if TYPE_CHECKING:
    from backend.services.goal_service import GoalService
    from backend.services.idle_detector import IdleDetector
    from backend.services.time_window_manager import TimeWindowManager

logger = logging.getLogger(__name__)


class ConditionEvaluator:
    """条件评估引擎

    评估 ExecutionCondition 是否满足，支持多条件 AND 语义。
    """

    def __init__(
        self,
        idle_detector: IdleDetector,
        time_window_manager: TimeWindowManager,
        goal_service: Optional[GoalService] = None,
        foreground_activity_probe: Optional[Callable[[], bool]] = None,
        task_repository: Optional[object] = None,
    ) -> None:
        self._idle_detector = idle_detector
        self._time_window_manager = time_window_manager
        self._goal_service = goal_service
        self._foreground_activity_probe = foreground_activity_probe
        # G19：TASK 条件读取定时任务仓储；None 时惰性构建
        self._task_repository = task_repository

    def evaluate(  # noqa: PLR0911 — 每条件分支独立 return + 异常兜底
        self,
        condition: ExecutionCondition,
        now: Optional[datetime] = None,
    ) -> bool:
        """评估单个条件是否满足

        Args:
            condition: 要评估的执行条件
            now: 当前时间（测试用）

        Returns:
            True = 条件满足，False = 条件不满足
        """
        ct = condition.type
        params = condition.params

        # v56：单个条件评估异常（非法 params 等）按"未满足"处理 —— 此前异常
        # 会一路冒泡到执行循环外层 except 把目标置 FAILED。
        try:
            if ct == ConditionType.IDLE:
                return self._evaluate_idle(params)
            elif ct == ConditionType.TIME_WINDOW:
                return self._evaluate_time_window(params, now)
            elif ct == ConditionType.RESOURCE:
                return self._evaluate_resource(params)
            elif ct == ConditionType.NO_ACTIVE_TASKS:
                return self._evaluate_no_active_tasks()
            elif ct == ConditionType.MANUAL:
                return False  # 手动触发永不自动满足
            elif ct == ConditionType.FILE:
                return self._evaluate_file(params, now)
            elif ct == ConditionType.TASK:
                return self._evaluate_task(params, now)
            else:
                logger.warning(f"Unknown condition type: {ct}, treating as unsatisfied")
                return False
        except Exception:  # noqa: BLE001 — 条件评估失败保守按未满足处理
            logger.warning(
                "Condition %s evaluation failed; treating as unsatisfied",
                getattr(ct, "value", ct),
                exc_info=True,
            )
            return False

    def evaluate_all(
        self,
        conditions: List[ExecutionCondition],
        now: Optional[datetime] = None,
    ) -> bool:
        """评估所有条件（AND 语义）

        空条件列表 → True（无约束 = 可执行）

        Args:
            conditions: 条件列表
            now: 当前时间（测试用）

        Returns:
            True = 所有条件都满足
        """
        if not conditions:
            return True

        for condition in conditions:
            if not self.evaluate(condition, now):
                logger.debug(
                    f"Condition {condition.type.value} not satisfied, "
                    f"blocking execution"
                )
                return False

        logger.debug(f"All {len(conditions)} conditions satisfied")
        return True

    async def evaluate_async(
        self,
        condition: ExecutionCondition,
        now: Optional[datetime] = None,
        *,
        exclude_goal_id: Optional[str] = None,
    ) -> bool:
        """异步评估单条件。

        NO_ACTIVE_TASKS 需要查询 GoalService（异步 API），必须走这里；
        其余条件复用同步实现。
        """
        if condition.type == ConditionType.NO_ACTIVE_TASKS:
            return await self._evaluate_no_active_tasks_async(exclude_goal_id)
        return self.evaluate(condition, now)

    async def evaluate_all_async(
        self,
        conditions: List[ExecutionCondition],
        now: Optional[datetime] = None,
        *,
        exclude_goal_id: Optional[str] = None,
    ) -> bool:
        """异步评估所有条件（AND 语义）。调度器应使用本方法。"""
        if not conditions:
            return True
        for condition in conditions:
            if not await self.evaluate_async(
                condition, now, exclude_goal_id=exclude_goal_id
            ):
                logger.debug(
                    "Condition %s not satisfied, blocking execution",
                    condition.type.value,
                )
                return False
        logger.debug("All %d conditions satisfied", len(conditions))
        return True

    def evaluate_with_details(
        self,
        conditions: List[ExecutionCondition],
        now: Optional[datetime] = None,
    ) -> dict:
        """评估所有条件并返回详细信息（用于 API 响应）

        Returns:
            {
                "all_satisfied": bool,
                "conditions": [
                    {"type": "idle", "satisfied": True, "detail": "..."},
                    ...
                ]
            }
        """
        if not conditions:
            return {"all_satisfied": True, "conditions": []}

        results = []
        all_ok = True

        for condition in conditions:
            satisfied = self.evaluate(condition, now)
            if not satisfied:
                all_ok = False

            try:
                detail = self._get_condition_detail(condition)
            except Exception:  # noqa: BLE001 — 诊断文本失败不影响评估结果
                detail = "详情不可用"

            results.append({
                "type": condition.type.value,
                "params": condition.params,
                "satisfied": satisfied,
                "detail": detail,
            })

        return {"all_satisfied": all_ok, "conditions": results}

    # ─── 私有评估方法 ──────────────────────────────────────────────

    def _evaluate_idle(self, params: dict) -> bool:
        """评估空闲条件"""
        if self._has_active_foreground_activity():
            return False
        min_idle_minutes = params.get("min_idle_minutes", 15)
        current_idle = self._idle_detector.get_idle_minutes()
        return current_idle >= min_idle_minutes

    def _has_active_foreground_activity(self) -> bool:
        """前台对话仍在生成时，窗口无输入不等于 Agent 空闲。"""
        if self._foreground_activity_probe is not None:
            return bool(self._foreground_activity_probe())
        from backend.services.foreground_activity import (
            has_active_foreground_activity,
        )

        return has_active_foreground_activity()

    def _evaluate_time_window(
        self,
        params: dict,
        now: Optional[datetime] = None,
    ) -> bool:
        """评估时间窗口条件

        复用 TimeWindowManager.is_off_peak()。
        构造一个临时 TimeWindow 对象。
        """
        from backend.domain.autonomous_goals import TimeWindow

        start = params.get("start", "22:00")
        end = params.get("end", "06:00")

        tw = TimeWindow(
            off_peak_start=start,
            off_peak_end=end,
            weekends_off_peak=params.get("weekends_off_peak", True),
            holidays=params.get("holidays", []),
        )

        return self._time_window_manager.is_off_peak(tw, now)

    def _evaluate_resource(self, params: dict) -> bool:
        """评估资源条件（v36：接入可选 psutil 真实水位）。

        psutil 缺失时放行（可用性优先）。阈值参数沿用既有契约：
        ``max_cpu_pct`` / ``max_memory_pct``，另支持 ``max_disk_pct``。
        """
        from backend.services.resource_monitor import is_resource_available

        return is_resource_available(
            cpu_percent_max=float(params.get("max_cpu_pct", 90)),
            memory_percent_max=float(params.get("max_memory_pct", 90)),
            disk_percent_max=float(params.get("max_disk_pct", 95)),
        )

    def _evaluate_no_active_tasks(self) -> bool:
        """评估无活动任务条件（同步路径）。

        ``GoalService.list_goals`` 是异步 API，同步路径无法等待——此处保守
        返回 False（不能证明"没有活动任务"就不自动启动），调度器请改用
        ``evaluate_all_async``（真正的异步实现见
        ``_evaluate_no_active_tasks_async``）。

        未注入 goal_service 时保持旧的乐观默认 True（单元测试/轻量场景）。
        """
        if self._goal_service is None:
            return True  # 未注入时乐观默认
        logger.warning(
            "NO_ACTIVE_TASKS evaluated synchronously; use evaluate_all_async "
            "to query running goals"
        )
        return False

    async def _evaluate_no_active_tasks_async(
        self, exclude_goal_id: Optional[str] = None
    ) -> bool:
        """异步评估无活动任务条件：查询 RUNNING 状态的目标。

        查询失败时保守返回 False —— "无法确认没有活动任务"不应触发新的
        自动执行。
        """
        if self._goal_service is None:
            return True

        from backend.domain.autonomous_goals import GoalStatus

        try:
            running_goals = await self._goal_service.list_goals(
                status=GoalStatus.RUNNING,
            )
            return not any(
                goal.id != exclude_goal_id for goal in running_goals
            )
        except Exception:  # noqa: BLE001 — 查询失败保守阻塞
            logger.warning(
                "Failed to check running goals; treating NO_ACTIVE_TASKS "
                "as unsatisfied",
                exc_info=True,
            )
            return False

    # ─── G19：事件触发条件 ──────────────────────────────────────────

    def _evaluate_file(self, params: dict, now: Optional[datetime] = None) -> bool:
        """G19：文件事件条件。

        ``mode="exists"``（默认）判文件存在；``mode="modified_within"``
        判文件存在且最近 ``within_minutes`` 分钟内被修改。
        """
        import time
        from pathlib import Path

        raw_path = str(params.get("path") or "").strip()
        if not raw_path:
            return False
        path = Path(raw_path).expanduser()
        if not path.exists():
            return False
        mode = str(params.get("mode") or "exists")
        if mode != "modified_within":
            return True
        try:
            within = float(params.get("within_minutes", 60))
            mtime = path.stat().st_mtime
            now_ts = now.timestamp() if now is not None else time.time()
            return (now_ts - mtime) <= within * 60.0
        except OSError:
            return False

    def _evaluate_task(self, params: dict, now: Optional[datetime] = None) -> bool:
        """G19：定时任务事件条件 —— 任务最近成功执行且成功时刻在窗口内。"""
        import time

        task_id = str(params.get("task_id") or "").strip()
        if not task_id:
            return False
        row = self._load_task_row(task_id)
        if not row or row.get("last_status") != "succeeded":
            return False
        last_run = row.get("last_run")
        if not isinstance(last_run, (int, float)):  # noqa: UP038 — py38 兼容
            return False
        try:
            within = float(params.get("within_minutes", 120))
        except (TypeError, ValueError):
            return False
        now_ms = (now.timestamp() if now is not None else time.time()) * 1000.0
        delta_ms = now_ms - float(last_run)
        return 0 <= delta_ms <= within * 60_000.0

    def _load_task_row(self, task_id: str) -> Optional[dict]:
        """读取定时任务行（惰性构建仓储；失败返回 None）。"""
        try:
            repo = self._task_repository
            if repo is None:
                from backend.data.database import get_database
                from backend.services.scheduler_repository import (
                    ScheduledTaskRepository,
                )

                repo = ScheduledTaskRepository(get_database())
                self._task_repository = repo
            getter = getattr(repo, "get", None)
            if getter is None:
                return None
            return getter(task_id)
        except Exception:  # noqa: BLE001 — 读取失败保守按未满足
            logger.warning(
                "task condition lookup failed task_id=%s", task_id, exc_info=True
            )
            return None

    def _get_condition_detail(  # noqa: PLR0911 — 每个条件分支返回独立诊断
        self, condition: ExecutionCondition
    ) -> str:
        """获取条件当前的详细状态描述"""
        ct = condition.type

        if ct == ConditionType.IDLE:
            min_idle = condition.params.get("min_idle_minutes", 15)
            if self._has_active_foreground_activity():
                return "前台对话运行中"
            current = self._idle_detector.get_idle_minutes()
            return f"空闲 {current:.1f} 分钟 / 需要 {min_idle} 分钟"

        elif ct == ConditionType.TIME_WINDOW:
            start = condition.params.get("start", "22:00")
            end = condition.params.get("end", "06:00")
            return f"时间窗口 {start}-{end}"

        elif ct == ConditionType.RESOURCE:
            return "资源检查（当前乐观默认）"

        elif ct == ConditionType.NO_ACTIVE_TASKS:
            return self._describe_active_tasks()

        elif ct == ConditionType.MANUAL:
            return "需用户手动触发"

        elif ct == ConditionType.FILE:
            path = condition.params.get("path", "")
            mode = condition.params.get("mode", "exists")
            return f"文件 {path}（模式 {mode}）"

        elif ct == ConditionType.TASK:
            task_id = condition.params.get("task_id", "")
            within = condition.params.get("within_minutes", 120)
            return f"定时任务 {task_id} 最近 {within} 分钟内成功执行"

        return "未知条件"

    def _describe_active_tasks(self) -> str:
        """描述当前运行中目标数量（同步路径，无法等待异步查询）。"""
        if self._goal_service is None:
            return "未配置 goal_service（乐观默认）"
        return "检查失败（同步路径不能等待异步查询，请用异步评估）"
