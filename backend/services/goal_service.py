"""
闲时自主目标执行系统 — 目标服务

GoalService: 目标生命周期管理、多轮执行、完成度审查、智能降级
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import socket
import uuid
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from backend.core.errors import LLMError, LLMErrorType
from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    BlockReason,
    Checkpoint,
    DegradationLevel,
    ExecutionBudget,
    ExecutionRound,
    Goal,
    GoalContract,
    GoalReasonCode,
    GoalStatus,
    TimeWindow,
)
from backend.domain.execution_conditions import (
    ConditionType,
    ExecutionCondition,
    TriggerMode,
)
from backend.services.checkpoint_manager import CheckpointManager, CheckpointReport
from backend.services.condition_evaluator import ConditionEvaluator
from backend.services.goal_budget_infer import infer_explicit_budget
from backend.services.goal_digest import compute_approved_digest
from backend.services.goal_evidence import (
    evaluate_evidence,
    failed_evidence_fingerprint,
    hard_failures,
)
from backend.services.goal_gates import (
    gate_fingerprint,
    gate_max_attempts_for,
    normalize_quality_gates,
    run_quality_gates,
)
from backend.services.goal_verifier import GoalVerifier, VerifierVerdict, heuristic_complete
from backend.services.goal_wrapup import GoalWrapup, append_wrapup
from backend.services.notification_outbox import push_goal_notification
from backend.services.task_recovery import (
    get_active_goal_ids,
    register_loop_task,
    unregister_loop_task,
)
from backend.services.time_window_manager import TimeWindowManager
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)


def _round_made_no_progress(
    previous_percentage: float,
    checkpoint_report: CheckpointReport,
    round_result: ExecutionRound,
) -> bool:
    """本轮是否毫无推进 —— 检查点完成度没涨，且一个子任务都没成功。

    这是 M2.2 "连续多轮无推进即阻塞"的机械判据：不用 LLM 判断，
    只看客观计数，避免模型把"卡住"说成"还在努力"。
    """
    if checkpoint_report.progress_percentage > previous_percentage:
        return False
    return round_result.tasks_succeeded <= 0


#: 长轮执行期间的 lease 续约间隔（秒）。GoalRepository 默认 lease 120s，
#: 单轮超过 lease 会被 task_recovery 误判为僵尸进程而回收。
LOOP_HEARTBEAT_INTERVAL_SECONDS = 30.0

#: Phase 2：连续 N 轮"无成功子任务且完成度未提升"→ 自动 BLOCKED（熔断）。
NO_PROGRESS_BLOCK_THRESHOLD = 3

#: Phase 2：连续 N 轮同一错误原因 → 自动 BLOCKED（同因熔断）。
SAME_CAUSE_BLOCK_THRESHOLD = 3

#: G7：verifier 连续 N 轮报告同一缺口 → 自动 BLOCKED（避免无限重审）。
REPEATED_VERIFIER_GAP_THRESHOLD = 3

#: G7：连续 N 次审计 verifier 调用失败（拿不到 next_action）→ fail-closed 停止。
AUDIT_VERIFIER_FAILURE_THRESHOLD = 3

#: Phase 2：每 N 轮注入一次终态审计提示（禁止把轮次/心跳当进展）。
AUDIT_EVERY_ROUNDS = 5

#: v57：verifier 连续「响应解析失败」阈值（与调用失败分开计数/熔断）。
VERIFIER_PARSE_FAILURE_THRESHOLD = 3

#: v57：verifier 连续「判定 not_met」阈值（不论缺口是否相同）。
CONSECUTIVE_NOT_MET_THRESHOLD = 5

#: v57：轮内预算看门狗巡检间隔（秒）。
BUDGET_WATCH_INTERVAL_SECONDS = 15.0

#: v57：单目标检查点总数上限（追加检查点时守卫）。
MAX_CHECKPOINTS_PER_GOAL = 30

#: G9：显式等待的硬过期上限（秒）。屏障目标始终未到达时也必须唤醒，
#: 防止目标无限期挂起（fail-open）。
MAX_BARRIER_WAIT_SECONDS = 1800

#: G9：执行循环停泊等待屏障时的轮询间隔（秒）。
WAIT_POLL_INTERVAL_SECONDS = 15.0

#: G9：允许作为等待屏障的 kind 集合。
WAIT_KINDS = frozenset({"job", "session", "pid", "seconds", "delegation"})

#: G16：自动进入等待时的 status_reason.detail。
AUTO_WAIT_REASON = "自动等待：目标会话仍有活跃后台作业"

#: G16：等待续期的最小间隔（秒）—— 避免轮询期间每次刷新 since 都写库。
WAIT_RENEW_MIN_INTERVAL_SECONDS = 60.0

#: G12：LLM 限流未附带 retry_after 时的默认恢复等待（秒）。
USAGE_RECOVERY_DEFAULT_SECONDS = 3600.0

#: G12：限流恢复时刻的夹紧区间（秒）—— 太短会立刻再撞限流，太长会误报。
USAGE_RECOVERY_MIN_SECONDS = 60.0
USAGE_RECOVERY_MAX_SECONDS = 6 * 3600.0

#: G14：fresh-context handoff 各字段的字符上限（整段 prompt 约 ≤ 2000 字）。
FRESH_CONTEXT_FIELD_LIMIT = 300

#: 同一进程内同时执行的目标上限，避免多个闲时目标同时跑满资源。
MAX_CONCURRENT_GOALS = 2

#: v36：本进程世代。重启后 RUNNING 目标由恢复扫描置 PAUSED(restart)。
GOAL_BOOT_ID = f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"

#: 进程内执行循环句柄（goal_id → asyncio.Task），**模块级共享**：路由每次
#: 请求都 new GoalService，实例级注册表会让 API 的 pause/block/cancel 找不到
#: 真正的执行循环 task（跨实例失效 → 长轮无法中断）。
_LOOP_TASKS: Dict[str, asyncio.Task[Any]] = {}

#: 自动推进循环遇到这些状态即停止（终态 + 人工干预态 + 待验收）。
_STOP_STATUSES = frozenset(
    {
        GoalStatus.PAUSED,
        GoalStatus.BLOCKED,
        GoalStatus.DISARMED,
        GoalStatus.AWAITING_ACCEPTANCE,
        GoalStatus.COMPLETED,
        GoalStatus.FAILED,
        GoalStatus.CANCELLED,
    }
)


class GoalConcurrencyLimitError(ValueError):
    """并发目标数达到上限。"""


class GoalService:
    """目标生命周期管理器"""

    def __init__(
        self,
        goal_repository: Optional[GoalRepository] = None,
        checkpoint_manager: Optional[CheckpointManager] = None,
        time_window_manager: Optional[TimeWindowManager] = None,
        verifier: Optional[GoalVerifier] = None,
        job_registry: Optional[Any] = None,
        idle_detector: Optional[Any] = None,
        condition_evaluator: Optional[ConditionEvaluator] = None,
        goal_wrapup: Optional[GoalWrapup] = None,
    ) -> None:
        self.goal_repo = goal_repository or GoalRepository()
        self.checkpoint_mgr = checkpoint_manager or CheckpointManager()
        self.time_window_mgr = time_window_manager or TimeWindowManager()
        self.verifier = verifier or GoalVerifier()
        # G15：收尾总结（tool-less，fail-open；构造不触 LLM，惰性建客户端）。
        self.wrapup = goal_wrapup if goal_wrapup is not None else GoalWrapup()
        # G9：等待屏障需要观测真实后台作业（JobRegistry）。未注入时，
        # job/session/delegation 类等待一律拒绝进入（fail-closed）。
        self.job_registry = job_registry
        from backend.services.idle_detector import get_idle_detector

        self.condition_evaluator = condition_evaluator or ConditionEvaluator(
            idle_detector=idle_detector or get_idle_detector(),
            time_window_manager=self.time_window_mgr,
            goal_service=self,
        )
        # 执行循环句柄是模块级 `_LOOP_TASKS`（见模块顶部注释）：pause/block/
        # disarm/cancel 需要能主动停止正在跑的长循环，而 API 处理器每次请求
        # 都会 new 一个 GoalService —— 实例级注册表跨实例不可见。
        self._loop_tasks = _LOOP_TASKS

    # ─── CRUD ───────────────────────────────────────────────────────

    async def create_goal(
        self,
        name: str,
        description: str,
        time_window: Optional[TimeWindow] = None,
        budget: Optional[ExecutionBudget] = None,
        session_id: Optional[str] = None,
        trigger_mode: TriggerMode = TriggerMode.IMMEDIATE,
        execution_conditions: Optional[List[ExecutionCondition]] = None,
        quality_gates: Optional[List[Dict[str, Any]]] = None,
        fresh_context: bool = False,
        checkpoints: Optional[List[Checkpoint]] = None,
        contract: Optional[GoalContract] = None,
        require_acceptance: bool = False,
    ) -> Goal:
        """创建新目标

        Args:
            name: 目标名称
            description: 目标描述
            time_window: 时间窗口配置
            budget: 执行预算
            session_id: 关联会话 ID
            trigger_mode: 触发模式（立即 / 条件）
            execution_conditions: 执行条件列表（CONDITIONAL 模式使用）
            quality_gates: 确定性质量门禁（G8）：每轮 LLM 审计前执行的
                命令列表，如 ``[{"command": "pytest -q", "max_attempts": 3}]``
            fresh_context: G14：每轮 prompt 只用不可变目标 + 上一轮结构化
                交接，不累积历史
            checkpoints: v56：创建时即确定的检查点（提案/两步化创建）
            contract: v56：完成契约五字段（outcome/verification/constraints/
                boundaries/stop_when）
            require_acceptance: v56：完成后进入 AWAITING_ACCEPTANCE 等用户
                验收（False 保留自动完成行为）
        """
        if trigger_mode is TriggerMode.CONDITIONAL and not execution_conditions:
            raise ValueError(
                "conditional goals require at least one execution condition"
            )
        normalized_contract = (
            contract
            if contract is not None and not contract.is_empty()
            else None
        )
        # v57 G4：显式预算识别 —— 目标文本/契约里写明的数值上限（最多 N 轮 /
        # N 小时内 / N 万 tokens 等）只按「收紧」语义落到预算上。
        effective_budget = self._tighten_budget_with_inference(
            budget or ExecutionBudget(), description, normalized_contract
        )
        goal = Goal(
            id=f"goal_{uuid.uuid4().hex[:12]}",
            name=name,
            description=description,
            status=GoalStatus.PENDING,
            session_id=session_id,
            time_window=time_window or TimeWindow(),
            budget=effective_budget,
            checkpoints=list(checkpoints or []),
            trigger_mode=trigger_mode,
            execution_conditions=execution_conditions or [],
            quality_gates=normalize_quality_gates(quality_gates),
            fresh_context=bool(fresh_context),
            contract=normalized_contract,
            require_acceptance=bool(require_acceptance),
        )
        goal.approved_digest = compute_approved_digest(goal)

        created = self.goal_repo.create(goal)
        logger.info(f"Created goal: {created.id} ({created.name})")
        return created

    async def get_goal(self, goal_id: str) -> Optional[Goal]:
        """获取目标详情"""
        return self.goal_repo.get(goal_id)

    async def list_goals(
        self,
        status: Optional[GoalStatus] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Goal]:
        """获取目标列表"""
        return self.goal_repo.list_all(status=status, limit=limit, offset=offset)

    async def count_goals(self, status: Optional[GoalStatus] = None) -> int:
        """v56：目标总数（分页 total 用真实 COUNT；旧测试桩无 count 时退化）。"""
        fn = getattr(self.goal_repo, "count", None)
        if callable(fn):
            try:
                return int(fn(status=status))
            except Exception:  # noqa: BLE001 — 降级为列表长度
                logger.debug("goal count failed, falling back", exc_info=True)
        rows = await self.list_goals(status=status, limit=1000)
        return len(rows)

    async def update_goal(self, goal: Goal) -> Goal:
        """更新目标（v56：编辑后刷新已确认定义指纹）。"""
        goal.approved_digest = compute_approved_digest(goal)
        return self.goal_repo.update(goal)

    async def delete_goal(self, goal_id: str) -> bool:
        """删除目标"""
        return self.goal_repo.delete(goal_id)

    # ─── 执行控制 ──────────────────────────────────────────────────

    async def start_execution(self, goal_id: str) -> Goal:
        """
        启动目标执行（TEC L1 单飞认领）

        1. 原子 SQL：status → running + claim_running 0→1 + 设置 lease
        2. 并发第二次调用 rowcount=0 → raise ConflictError
        3. 启动 asyncio.Task 执行循环（同时注册到 task_recovery 跟踪表）
        """
        running = self.goal_repo.list_all(
            status=GoalStatus.RUNNING,
            limit=MAX_CONCURRENT_GOALS + 1,
        )
        active_goal_ids = set(get_active_goal_ids()) - {goal_id}
        active_goal_ids.update(
            goal.id for goal in running if goal.id != goal_id
        )
        if len(active_goal_ids) >= MAX_CONCURRENT_GOALS:
            raise GoalConcurrencyLimitError(
                "已达到并发目标上限 (%d)，请等待运行中的目标结束"
                % MAX_CONCURRENT_GOALS
            )

        now = utc_now()
        goal = self.goal_repo.claim_and_start(
            goal_id,
            new_status="running",
            started_at=now.isoformat(),
        )
        if goal is not None:
            goal.boot_id = GOAL_BOOT_ID
            # G13：开始执行即刷新进度基线时间（提醒扫描的起点）。
            goal.progress_updated_at = now
            self.goal_repo.update(goal)
        if goal is None:
            existing = self.goal_repo.get(goal_id)
            if existing is None:
                raise ValueError(f"Goal not found: {goal_id}")
            raise ValueError(
                f"Cannot start goal in status {existing.status.value}. "
                f"Expected PENDING or PAUSED (not already claimed)."
            )

        loop_task = asyncio.create_task(self._execute_loop(goal_id))
        self._loop_tasks[goal_id] = loop_task

        def _on_loop_done(task: asyncio.Task[Any], gid: str = goal_id) -> None:
            """任务结束时清理句柄；仅当仍指向同一 task 时移除。"""
            if self._loop_tasks.get(gid) is task:
                self._loop_tasks.pop(gid, None)

        loop_task.add_done_callback(_on_loop_done)
        register_loop_task(goal_id, loop_task)
        logger.info(f"Started execution for goal: {goal_id} (single-flight claim)")
        return goal

    async def pause_execution(self, goal_id: str) -> Goal:
        """暂停目标执行（同时释放 claim）"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")

        if goal.status not in (GoalStatus.RUNNING, GoalStatus.WAITING):
            raise ValueError(f"Cannot pause goal in status {goal.status.value}")

        goal.status = GoalStatus.PAUSED
        goal.wait_on = None
        goal.status_reason = {
            "code": GoalReasonCode.USER_REQUEST,
            "detail": "用户暂停",
        }
        self.goal_repo.release_claim(goal_id)
        self.goal_repo.update(goal)
        self._cancel_loop_task(goal_id)

        logger.info(f"Paused execution for goal: {goal_id}")
        return goal

    async def cancel_execution(self, goal_id: str) -> Goal:
        """取消目标执行（终态不可逆 + 释放 claim）"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")

        self.goal_repo.try_update_terminal_status(
            goal_id, "cancelled", completed_at=utc_now().isoformat(),
        )
        self.goal_repo.release_claim(goal_id)
        self._cancel_loop_task(goal_id)

        logger.info(f"Cancelled execution for goal: {goal_id}")
        return self.goal_repo.get(goal_id) or goal

    # ─── 细粒度生命周期（BLOCKED / DISARMED） ────────────────────────

    async def block_execution(
        self, goal_id: str, reason: BlockReason
    ) -> Goal:
        """阻塞目标执行（附原因码，不自动续轮）。"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")

        if goal.status not in (
            GoalStatus.PENDING,
            GoalStatus.RUNNING,
            GoalStatus.PAUSED,
        ):
            raise ValueError(
                f"Cannot block goal in status {goal.status.value}"
            )

        goal.status = GoalStatus.BLOCKED
        goal.block_reason = reason.to_dict()
        goal.status_reason = reason.to_dict()
        self.goal_repo.release_claim(goal_id)
        self.goal_repo.update(goal)
        self._cancel_loop_task(goal_id)
        push_goal_notification(goal)

        logger.info(
            "Blocked goal %s: [%s] %s", goal_id, reason.code, reason.detail
        )
        return goal

    async def disarm_execution(self, goal_id: str) -> Goal:
        """解除自动续轮（状态保留，不自动执行，用户可手动 resume）。"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")

        if goal.status not in (
            GoalStatus.PENDING,
            GoalStatus.PAUSED,
            GoalStatus.BLOCKED,
        ):
            raise ValueError(
                f"Cannot disarm goal in status {goal.status.value}"
            )

        goal.status = GoalStatus.DISARMED
        goal.block_reason = None
        goal.status_reason = {
            "code": GoalReasonCode.USER_REQUEST,
            "detail": "用户解除自动续轮",
        }
        self.goal_repo.release_claim(goal_id)
        self.goal_repo.update(goal)
        self._cancel_loop_task(goal_id)

        logger.info("Disarmed goal %s", goal_id)
        return goal

    async def resume_execution(self, goal_id: str) -> Goal:
        """恢复被 BLOCKED / DISARMED / PAUSED / USAGE_LIMITED 的目标到 PENDING。"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")

        if goal.status not in (
            GoalStatus.BLOCKED,
            GoalStatus.DISARMED,
            GoalStatus.PAUSED,
            GoalStatus.WAITING,
            # G12：用户可无视 recoverable_at 手动提前重试。
            GoalStatus.USAGE_LIMITED,
        ):
            raise ValueError(
                f"Cannot resume goal in status {goal.status.value}"
            )

        goal.status = GoalStatus.PENDING
        goal.last_error = None
        goal.block_reason = None
        goal.status_reason = None
        goal.wait_on = None
        goal.recoverable_at = None
        self.goal_repo.update(goal)

        logger.info("Resumed goal %s → PENDING", goal_id)
        return goal

    # ─── v56 人工验收（AWAITING_ACCEPTANCE） ─────────────────────────

    async def accept_goal(self, goal_id: str) -> Goal:
        """验收通过：AWAITING_ACCEPTANCE → COMPLETED（终态不可逆）。"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")
        if goal.status is not GoalStatus.AWAITING_ACCEPTANCE:
            raise ValueError(
                f"Cannot accept goal in status {goal.status.value}; "
                "expected awaiting_acceptance"
            )
        committed = self.goal_repo.try_update_terminal_status(
            goal_id, "completed", completed_at=utc_now().isoformat(),
        )
        if not committed:
            current = self.goal_repo.get(goal_id) or goal
            raise ValueError(
                f"Cannot accept goal in status {current.status.value}"
            )
        self.goal_repo.release_claim(goal_id)
        reloaded = self.goal_repo.get(goal_id) or goal
        push_goal_notification(reloaded)
        logger.info("Goal %s accepted → completed", goal_id)
        return reloaded

    async def reject_goal(self, goal_id: str, feedback: str) -> Goal:
        """验收驳回：AWAITING_ACCEPTANCE → PENDING，反馈注入下一轮请求。"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")
        if goal.status is not GoalStatus.AWAITING_ACCEPTANCE:
            raise ValueError(
                f"Cannot reject goal in status {goal.status.value}; "
                "expected awaiting_acceptance"
            )
        text = (feedback or "").strip()
        if not text:
            raise ValueError("reject feedback must not be empty")
        goal.status = GoalStatus.PENDING
        goal.acceptance_feedback = text[:2000]
        goal.delivery_summary = None
        goal.status_reason = None
        goal.completed_at = None
        updated = self.goal_repo.update(goal)
        logger.info("Goal %s rejected with feedback → pending", goal_id)
        return updated

    async def append_checkpoints(
        self, goal_id: str, checkpoints: List[Checkpoint]
    ) -> Goal:
        """v57：追加检查点（验收标准可增补，不重置轮次）。

        非终态目标均可追加（运行中的追加在下一轮 verify_all 生效）；
        id 重复的条目忽略，去重后为空 / 超上限（30）拒绝。
        update_goal 会刷新 approved_digest（追加属用户确认路径）。
        """
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")
        if goal.status in (
            GoalStatus.COMPLETED,
            GoalStatus.FAILED,
            GoalStatus.CANCELLED,
        ):
            raise ValueError(
                f"Cannot append checkpoints to terminal goal {goal.status.value}"
            )
        existing_ids = {c.id for c in goal.checkpoints}
        appended = [
            c for c in (checkpoints or []) if c.id not in existing_ids
        ]
        if not appended:
            raise ValueError(
                "checkpoints to append must be non-empty and ids must be unique"
            )
        total = len(goal.checkpoints) + len(appended)
        if total > MAX_CHECKPOINTS_PER_GOAL:
            raise ValueError(
                f"checkpoint limit exceeded: {total} > "
                f"{MAX_CHECKPOINTS_PER_GOAL}"
            )
        goal.checkpoints = [*goal.checkpoints, *appended]
        updated = await self.update_goal(goal)
        logger.info(
            "Goal %s appended %d checkpoint(s)", goal_id, len(appended)
        )
        return updated

    def resolve_met_waits(self) -> int:
        """v56 A4：调度器周期调用 —— 唤醒屏障已满足的 WAITING 目标。

        WAITING 目标不持有执行循环（如对 PENDING 目标 enter_wait，或进程
        重启后状态残留）时无人负责唤醒；这里统一扫描并 resolve 回 PENDING，
        由本 tick 的 pending 扫描接管。
        """
        finder = getattr(self.goal_repo, "find_waiting_goals", None)
        if finder is None:
            return 0
        try:
            waiting = finder()
        except Exception:  # noqa: BLE001 — 扫描失败不拖垮调度
            logger.debug("find_waiting_goals failed", exc_info=True)
            return 0
        resolved = 0
        for goal in waiting or []:
            try:
                # G16：等待对象仍活跃则续期，硬到期从最后一次活动起算。
                self._renew_wait_if_active(goal)
                if not self._wait_barrier_met(goal):
                    continue
                goal.status = GoalStatus.PENDING
                goal.wait_on = None
                goal.status_reason = None
                self.goal_repo.update(goal)
                resolved += 1
                logger.info(
                    "Goal %s wait resolved by scheduler sweep", goal.id
                )
            except Exception:  # noqa: BLE001 — 单目标失败不影响其余
                logger.debug(
                    "resolve wait failed for %s",
                    getattr(goal, "id", "?"),
                    exc_info=True,
                )
        return resolved

    @staticmethod
    def _build_delivery_summary(
        goal: Goal, checkpoint_report: CheckpointReport
    ) -> str:
        """v56：待验收时的确定性交付摘要（无 LLM，纯证据汇编）。"""
        lines = ["## 交付摘要", ""]
        lines.append(
            f"- 完成度：{checkpoint_report.progress_percentage:.0f}%"
            f"（检查点 {checkpoint_report.passed}/{checkpoint_report.total} 通过）"
            f"，共执行 {goal.current_round} 轮"
        )
        lines.append(
            f"- 子任务：成功 {sum(r.tasks_succeeded for r in goal.rounds)}"
            f" / 执行 {sum(r.tasks_executed for r in goal.rounds)}"
            f"，tokens 消耗 {goal.total_tokens_used}"
        )
        if goal.checkpoints:
            lines.append("")
            lines.append("### 检查点")
            for cp in goal.checkpoints[:20]:
                mark = "✓" if cp.verified else "✗"
                lines.append(f"- [{mark}] {cp.description[:160]}")
        if goal.quality_gates:
            last_failure = next(
                (
                    r.gate_failure
                    for r in reversed(goal.rounds)
                    if r.gate_failure
                ),
                None,
            )
            lines.append("")
            lines.append("### 质量门禁")
            if last_failure:
                lines.append(
                    f"- 最近一次失败：`{last_failure.get('command')}`"
                    f"（退出码 {last_failure.get('exit_code')}）"
                )
            else:
                lines.append("- 全部通过")
        if goal.rounds and goal.rounds[-1].evidence_results:
            evidence_results = goal.rounds[-1].evidence_results
            evidence_failures = hard_failures(evidence_results)
            checks = [i for i in evidence_results if not i.get("advisory")]
            lines.append("")
            lines.append("### 外部证据")
            if evidence_failures:
                for item in evidence_failures[:10]:
                    lines.append(
                        f"- ✗ {item.get('requirement', '')}"
                        f"（{str(item.get('detail') or '')[:160]}）"
                    )
            else:
                lines.append(
                    f"- 全部满足（{len(checks) or len(evidence_results)} 项）"
                )
        if goal.rounds and goal.rounds[-1].llm_review:
            lines.append("")
            lines.append(f"### 复核意见\n{goal.rounds[-1].llm_review}")
        if goal.last_error:
            lines.append("")
            lines.append(f"### 最后错误\n{goal.last_error}")
        return "\n".join(lines)[:4000]

    async def _complete_or_await_acceptance(
        self,
        goal: Goal,
        goal_id: str,
        revision_before: int,
        checkpoint_report: CheckpointReport,
    ) -> str:
        """完成判定满足后的收口：持久化本轮 → 待验收 / COMPLETED 分流。

        此前完成分支只写终态、不落最终轮次与检查点验证结果（goal 行的
        rounds/checkpoints 会缺最后一轮）。这里先 CAS 持久化本轮，再按
        ``require_acceptance`` 决定进 AWAITING_ACCEPTANCE 还是直接终态。

        G15：交付摘要 = 确定性证据汇编 + 可选 LLM 收尾总结（fail-open，
        失败仅保留确定性摘要，绝不影响完成判定与状态迁移）。

        返回 ``"completed"`` | ``"awaiting_acceptance"`` | ``"discarded"``
        （CAS 冲突——用户并发修改，本轮写回丢弃）。
        """
        goal.acceptance_feedback = None  # 驳回反馈已被本轮消费
        base_summary = self._build_delivery_summary(goal, checkpoint_report)
        narrative = await self._summarize_wrapup(
            goal, checkpoint_report, base_summary
        )
        summary = append_wrapup(base_summary, narrative)
        goal.delivery_summary = summary
        if not self._save_goal_cas(goal, revision_before):
            logger.warning(
                "Goal %s: completion save discarded (revision changed)",
                goal_id,
            )
            return "discarded"
        if goal.require_acceptance:
            transition = getattr(
                self.goal_repo, "transition_to_awaiting_acceptance", None
            )
            if callable(transition) and transition(goal_id, summary):
                reloaded = self.goal_repo.get(goal_id) or goal
                push_goal_notification(reloaded)
                logger.info(
                    "Goal %s awaiting acceptance at round %d",
                    goal_id, goal.current_round,
                )
                return "awaiting_acceptance"
        committed = self.goal_repo.try_update_terminal_status(
            goal_id, "completed", completed_at=utc_now().isoformat(),
        )
        if committed:
            # 重新加载 goal 以获取终态快照（通知正文依赖 status）
            reloaded = self.goal_repo.get(goal_id) or goal
            push_goal_notification(reloaded)
            logger.info(
                "Goal %s completed at round %d", goal_id, goal.current_round,
            )
        return "completed"

    async def _summarize_wrapup(
        self,
        goal: Goal,
        checkpoint_report: CheckpointReport,
        base_summary: str,
    ) -> Optional[str]:
        """G15：LLM 收尾总结（fail-open —— 任何异常都返回 None）。"""
        wrapup = getattr(self, "wrapup", None)
        if wrapup is None:
            return None
        try:
            return await wrapup.summarize(goal, checkpoint_report, base_summary)
        except Exception:  # noqa: BLE001 — 收尾总结失败绝不影响收口
            logger.debug("Goal %s wrapup failed", goal.id, exc_info=True)
            return None

    # ─── G9 显式等待（WAITING 相位 / 等待屏障） ──────────────────────

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """进程是否存活（``os.kill(pid, 0)`` 探测，不发送信号）。"""
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            # 进程存在但属于其它用户：可观测即视为存活。
            return True
        except OSError:
            return False
        return True

    def _session_has_live_jobs(self, session_id: str) -> bool:
        """会话是否至少有一个非终态后台作业（等待必须有真实载体）。"""
        if self.job_registry is None:
            return False
        try:
            snapshots = self.job_registry.list_jobs(owner=session_id)
        except Exception:  # noqa: BLE001 — 无法确认 → 视为无活跃作业
            logger.debug(
                "list_jobs failed for session %s", session_id, exc_info=True
            )
            return False
        for snapshot in snapshots or []:
            status = getattr(snapshot, "status", None)
            if status is not None and not getattr(
                status, "is_terminal", False
            ):
                return True
        return False

    def _validate_wait_on(self, wait_on: Any) -> Dict[str, Any]:
        """校验并归一化等待屏障配置；非法配置抛 ``ValueError``。"""
        if not isinstance(wait_on, dict):
            raise ValueError("wait_on 必须是对象")
        kind = str(wait_on.get("kind") or "")
        if kind not in WAIT_KINDS:
            raise ValueError(f"未知的等待类型: {kind or '(空)'}")

        normalized: Dict[str, Any] = {"kind": kind}
        if kind == "job":
            job_id = str(wait_on.get("job_id") or "").strip()
            if not job_id:
                raise ValueError("等待后台作业必须提供 job_id")
            if self.job_registry is None:
                raise ValueError("未配置作业注册表，无法等待后台作业")
            try:
                snapshot = self.job_registry.status_of(job_id)
            except Exception as exc:  # noqa: BLE001 — 查询失败按非法处理
                raise ValueError(f"作业注册表查询失败: {exc}") from exc
            if snapshot is None:
                raise ValueError(f"后台作业不存在: {job_id}")
            status = getattr(snapshot, "status", snapshot)
            if getattr(status, "is_terminal", False):
                raise ValueError(f"后台作业已终态，无需等待: {job_id}")
            normalized["job_id"] = job_id
        elif kind in ("session", "delegation"):
            session_id = str(wait_on.get("session_id") or "").strip()
            if not session_id:
                raise ValueError(f"等待 {kind} 必须提供 session_id")
            if self.job_registry is None:
                raise ValueError("未配置作业注册表，无法等待会话作业")
            if not self._session_has_live_jobs(session_id):
                raise ValueError(
                    f"会话 {session_id} 没有运行中的后台作业，拒绝进入等待"
                )
            normalized["session_id"] = session_id
        elif kind == "pid":
            try:
                pid = int(wait_on.get("pid"))
            except (TypeError, ValueError) as exc:
                raise ValueError("等待进程必须提供有效 pid") from exc
            if pid <= 0 or not self._pid_alive(pid):
                raise ValueError(f"进程不存在或不可观测: {pid}")
            normalized["pid"] = pid
        else:  # seconds
            try:
                seconds = float(wait_on.get("seconds"))
            except (TypeError, ValueError) as exc:
                raise ValueError("等待时长必须提供 seconds") from exc
            if not 0 < seconds <= MAX_BARRIER_WAIT_SECONDS:
                raise ValueError(
                    f"等待时长必须在 (0, {MAX_BARRIER_WAIT_SECONDS}] 秒"
                )
            normalized["seconds"] = seconds
        return normalized

    async def enter_wait(
        self,
        goal_id: str,
        wait_on: Dict[str, Any],
        reason: Optional[str] = None,
    ) -> Goal:
        """G9：让目标进入显式 WAITING 相位并释放认领。

        等待不消耗轮次预算；``_wait_barrier_met`` 判定到期或事件到达后由
        调用方（续跑驱动 / 执行循环）``resolve_wait`` 唤醒。
        """
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")
        if goal.status in (
            GoalStatus.COMPLETED,
            GoalStatus.FAILED,
            GoalStatus.CANCELLED,
        ):
            raise ValueError(
                f"Cannot wait on terminal goal {goal.status.value}"
            )

        normalized = self._validate_wait_on(wait_on)
        normalized["since"] = utc_now().isoformat()
        goal.status = GoalStatus.WAITING
        goal.wait_on = normalized
        goal.status_reason = {
            "code": GoalReasonCode.WAIT,
            "detail": reason or f"等待 {normalized['kind']}",
        }
        self.goal_repo.release_claim(goal_id)
        self.goal_repo.update(goal)

        logger.info(
            "Goal %s entered WAITING (%s)", goal_id, normalized["kind"]
        )
        return goal

    async def resolve_wait(
        self, goal_id: str, reason: Optional[str] = None
    ) -> Optional[Goal]:
        """G9：唤醒等待中的目标（WAITING → PENDING，清空 wait_on）。

        非 WAITING 状态视为幂等 no-op。唤醒不推送通知（避免噪声）。
        """
        goal = self.goal_repo.get(goal_id)
        if not goal:
            return None
        if goal.status is not GoalStatus.WAITING:
            return goal

        goal.status = GoalStatus.PENDING
        goal.wait_on = None
        goal.status_reason = None
        self.goal_repo.update(goal)
        logger.info(
            "Goal %s wait resolved%s", goal_id,
            f"：{reason}" if reason else "",
        )
        return goal

    @staticmethod
    def _parse_wait_since(value: Any) -> Optional[Any]:
        """解析 ``wait_on.since``；缺失或畸形返回 None（调用方 fail-open）。"""
        from datetime import datetime

        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
        return parsed

    def _wait_barrier_met(self, goal: Goal) -> bool:  # noqa: PLR0911 — fail-open 多出口，每种等待类型独立短路
        """G9：等待屏障是否已满足（事件到达 / 计时到期 / 硬过期）。

        任何观测失败一律 fail-open 返回 True：等待屏障只负责"尽快唤醒"，
        不允许因注册表/进程查询异常把目标永久挂起。
        """
        wait_on = goal.wait_on
        if not wait_on:
            return True
        since = self._parse_wait_since(wait_on.get("since"))
        if since is None:
            return True
        elapsed = (utc_now() - since).total_seconds()
        if elapsed >= MAX_BARRIER_WAIT_SECONDS:
            return True

        kind = wait_on.get("kind")
        if kind == "seconds":
            try:
                seconds = float(wait_on.get("seconds", 0))
            except (TypeError, ValueError):
                return True
            return elapsed >= seconds
        if kind == "job":
            job_id = wait_on.get("job_id")
            if not job_id or self.job_registry is None:
                return True
            try:
                snapshot = self.job_registry.status_of(str(job_id))
            except Exception:  # noqa: BLE001 — 注册表异常 fail-open
                return True
            if snapshot is None:
                return True
            status = getattr(snapshot, "status", snapshot)
            return bool(getattr(status, "is_terminal", True))
        if kind in ("session", "delegation"):
            session_id = wait_on.get("session_id")
            if not session_id or self.job_registry is None:
                return True
            try:
                snapshots = self.job_registry.list_jobs(owner=str(session_id))
            except Exception:  # noqa: BLE001 — 注册表异常 fail-open
                return True
            for snapshot in snapshots or []:
                status = getattr(snapshot, "status", None)
                if status is not None and not getattr(
                    status, "is_terminal", False
                ):
                    return False
            return True
        if kind == "pid":
            try:
                pid = int(wait_on.get("pid"))
            except (TypeError, ValueError):
                return True
            return not self._pid_alive(pid)
        return True

    # ─── G16 自动等待 + 等待续期 ─────────────────────────────────────

    def _maybe_auto_wait(
        self, goal: Goal, expected_revision: Optional[int] = None
    ) -> str:
        """G16：无进展轮遇活跃后台作业时自动进入 WAITING(kind=session)。

        直接在调用方持有的 goal 上附加 wait_on（保留本轮 rounds/完成度），
        由 CAS/update 一次落库。返回 ``"waiting"`` | ``"none"`` | ``"discarded"``。
        """
        if self.job_registry is None or not goal.session_id:
            return "none"
        if not self._session_has_live_jobs(str(goal.session_id)):
            return "none"
        try:
            normalized = self._validate_wait_on(
                {"kind": "session", "session_id": goal.session_id}
            )
        except ValueError:
            return "none"
        normalized["since"] = utc_now().isoformat()
        goal.status = GoalStatus.WAITING
        goal.wait_on = normalized
        goal.status_reason = {
            "code": GoalReasonCode.WAIT,
            "detail": AUTO_WAIT_REASON,
        }
        if expected_revision is not None:
            if not self._save_goal_cas(goal, expected_revision):
                logger.warning(
                    "Goal %s: auto-wait discarded (revision changed)", goal.id
                )
                return "discarded"
        else:
            self.goal_repo.update(goal)
        self.goal_repo.release_claim(goal.id)
        logger.info(
            "Goal %s auto-waiting on live session jobs (%s)",
            goal.id,
            goal.session_id,
        )
        return "waiting"

    def _wait_target_active(  # noqa: PLR0911 — fail-open 多出口，按等待类型独立短路
        self, wait_on: Dict[str, Any]
    ) -> bool:
        """G16：等待对象是否仍活跃（不含硬到期判据；异常一律 False）。"""
        kind = wait_on.get("kind")
        if kind == "job":
            job_id = wait_on.get("job_id")
            if not job_id or self.job_registry is None:
                return False
            try:
                snapshot = self.job_registry.status_of(str(job_id))
            except Exception:  # noqa: BLE001 — 观测失败视为不活跃
                return False
            if snapshot is None:
                return False
            status = getattr(snapshot, "status", snapshot)
            return not getattr(status, "is_terminal", True)
        if kind in ("session", "delegation"):
            session_id = wait_on.get("session_id")
            if not session_id:
                return False
            return self._session_has_live_jobs(str(session_id))
        if kind == "pid":
            try:
                pid = int(wait_on.get("pid"))
            except (TypeError, ValueError):
                return False
            return self._pid_alive(pid)
        return False

    def _renew_wait_if_active(self, goal: Goal) -> bool:  # noqa: PLR0911 — 多种早退条件
        """G16：等待对象仍活跃时续期 ``wait_on.since``。

        硬到期 ``MAX_BARRIER_WAIT_SECONDS`` 从最后一次观察到的活动起算，
        避免长作业被误唤醒。``seconds`` 类型不续期（其语义就是固定时长）；
        两次续期至少间隔 ``WAIT_RENEW_MIN_INTERVAL_SECONDS``（避免轮询写库）。
        """
        wait_on = goal.wait_on
        if not isinstance(wait_on, dict):
            return False
        if wait_on.get("kind") not in ("job", "session", "delegation", "pid"):
            return False
        since = self._parse_wait_since(wait_on.get("since"))
        if since is None:
            return False
        now = utc_now()
        if (now - since).total_seconds() < WAIT_RENEW_MIN_INTERVAL_SECONDS:
            return False
        if not self._wait_target_active(wait_on):
            return False
        updated = dict(wait_on)
        updated["since"] = now.isoformat()
        goal.wait_on = updated
        try:
            self.goal_repo.update(goal)
        except Exception:  # noqa: BLE001 — 续期失败不影响等待主流程
            logger.debug("wait renew failed for %s", goal.id, exc_info=True)
            return False
        logger.info(
            "Goal %s wait renewed (%s still active)", goal.id, wait_on.get("kind")
        )
        return True

    # ─── 执行循环 ──────────────────────────────────────────────────

    # ─── v36 兼容垫片（测试替身/旧仓储无新方法时降级）────────────────

    def _begin_round(
        self, goal_id: str, round_number: int, started_at: Any
    ) -> Optional[str]:
        fn = getattr(self.goal_repo, "begin_execution_round", None)
        if callable(fn):
            try:
                return fn(goal_id, round_number, started_at)
            except Exception:  # noqa: BLE001 — 账本失败不阻断执行
                logger.debug("begin_execution_round failed", exc_info=True)
        return None

    def _finish_round(
        self, round_id: Optional[str], round_result: ExecutionRound
    ) -> None:
        if not round_id:
            return
        fn = getattr(self.goal_repo, "finish_execution_round", None)
        if callable(fn):
            try:
                fn(round_id, round_result)
            except Exception:  # noqa: BLE001
                logger.debug("finish_execution_round failed", exc_info=True)

    def _fail_round(self, round_id: Optional[str], error: str) -> None:
        if not round_id:
            return
        fn = getattr(self.goal_repo, "fail_execution_round", None)
        if callable(fn):
            try:
                fn(round_id, error)
            except Exception:  # noqa: BLE001
                logger.debug("fail_execution_round failed", exc_info=True)

    def _save_goal_cas(self, goal: Goal, expected_revision: int) -> bool:
        """CAS 保存；仓储无 ``update_cas``（测试替身）时退化为 update。"""
        fn = getattr(self.goal_repo, "update_cas", None)
        if callable(fn):
            return bool(fn(goal, expected_revision))
        self.goal_repo.update(goal)
        return True

    async def _conditions_allow_continuation(self, goal: Goal) -> bool:
        """轮次边界复核条件目标；手动条件在手动启动后不再重复拦截。"""
        if goal.trigger_mode is not TriggerMode.CONDITIONAL:
            return True
        if not goal.execution_conditions:
            # 老数据/绕过 API 的空条件属于无效条件目标，不自动进入下一轮。
            return False
        if any(
            condition.type is ConditionType.MANUAL
            for condition in goal.execution_conditions
        ):
            return True
        runtime_conditions = [
            condition
            for condition in goal.execution_conditions
            if condition.type is not ConditionType.MANUAL
        ]
        return await self.condition_evaluator.evaluate_all_async(
            runtime_conditions,
            exclude_goal_id=goal.id,
        )

    async def _execute_loop(self, goal_id: str) -> None:
        """
        主执行循环（TEC L1 heartbeat + L2 终态不可逆写入）

        - 每轮开始重新读取目标状态：pause/block/disarm/cancel 会立即终止循环。
        - 心跳由独立 task 按 ``LOOP_HEARTBEAT_INTERVAL_SECONDS`` 续约，覆盖
          单轮执行时间超过 lease（120s）的场景。
        - 时间窗口外释放 claim 等待；睡醒后重新 CAS 认领，避免与其它执行者
          重复运行。
        - 预算耗尽时把 RUNNING 收口为 PAUSED（而非让 lease 过期被 recovery
          回退成 PENDING）。
        """
        goal = self.goal_repo.get(goal_id)
        if not goal:
            logger.error("Goal %s not found in execute_loop", goal_id)
            return

        heartbeat_task = asyncio.create_task(self._heartbeat_loop(goal_id))
        claim_held = True
        exited_due_to_budget = False
        budget_stop_reason: Optional[Dict[str, str]] = None
        # Phase 2：进程内无进展熔断计数（重启由 recovery→PAUSED 消除自动续跑）。
        no_progress_streak = 0

        try:
            while True:
                fresh = self.goal_repo.get(goal_id)
                if fresh is None:
                    break
                if fresh.status in _STOP_STATUSES:
                    logger.info(
                        "Goal %s: status=%s, stopping execution loop",
                        goal_id, fresh.status.value,
                    )
                    break
                goal = fresh

                # G9：显式等待 —— 释放认领、停泊轮询屏障；等待不消耗轮预算。
                if fresh.status is GoalStatus.WAITING:
                    goal, claim_held = await self._park_until_wait_resolved(
                        goal_id, claim_held
                    )
                    if goal is None:
                        break
                    fresh = self.goal_repo.get(goal_id)
                    if fresh is None or fresh.status in _STOP_STATUSES:
                        break
                    claimed = self.goal_repo.try_claim(goal_id)
                    if claimed is None:
                        logger.info(
                            "Goal %s: claim lost while waiting on barrier",
                            goal_id,
                        )
                        break
                    goal = claimed
                    goal.status = GoalStatus.RUNNING
                    goal.status_reason = None
                    self.goal_repo.update(goal)
                    claim_held = True
                    continue

                if not await self._should_continue(goal):
                    budget_stop_reason = self._budget_stop_reason(goal)
                    exited_due_to_budget = True
                    break

                # 1. 时间窗口检查
                if not self.time_window_mgr.should_execute_now(goal):
                    next_time = self.time_window_mgr.get_next_execution_time(goal)
                    wait_seconds = (next_time - utc_now()).total_seconds()

                    logger.info(
                        "Goal %s: outside time window, waiting %.0fs until %s",
                        goal_id, wait_seconds, next_time,
                    )
                    goal.status = GoalStatus.PAUSED
                    goal.status_reason = {
                        "code": GoalReasonCode.OUT_OF_WINDOW,
                        "detail": f"时间窗外，等待至 {next_time.isoformat()} 恢复",
                    }
                    self.goal_repo.release_claim(goal_id)
                    self.goal_repo.update(goal)
                    park_revision = int(goal.revision)
                    claim_held = False

                    await asyncio.sleep(min(wait_seconds, 3600))

                    fresh = self.goal_repo.get(goal_id)
                    if fresh is None or fresh.status in (
                        GoalStatus.CANCELLED,
                        GoalStatus.BLOCKED,
                        GoalStatus.DISARMED,
                        GoalStatus.COMPLETED,
                        GoalStatus.FAILED,
                        GoalStatus.AWAITING_ACCEPTANCE,
                    ):
                        break
                    if int(fresh.revision) != park_revision:
                        # 等待期间被用户修改（暂停/编辑）：不重新认领，
                        # 交由新状态的持有者（或调度器）接手。
                        logger.info(
                            "Goal %s: modified during time-window wait "
                            "(revision %s → %s), leaving loop",
                            goal_id, park_revision, fresh.revision,
                        )
                        break
                    claimed = self.goal_repo.try_claim(goal_id)
                    if claimed is None:
                        logger.info(
                            "Goal %s: claim lost while waiting for time window; "
                            "another executor is running this goal",
                            goal_id,
                        )
                        break
                    goal = claimed
                    goal.status = GoalStatus.RUNNING
                    goal.status_reason = None
                    self.goal_repo.update(goal)
                    claim_held = True
                    continue

                if not await self._conditions_allow_continuation(goal):
                    goal.status = GoalStatus.PENDING
                    goal.status_reason = {
                        "code": GoalReasonCode.CONDITION_UNMET,
                        "detail": "执行条件未满足，等待下一轮调度",
                    }
                    self.goal_repo.release_claim(goal_id)
                    self.goal_repo.update(goal)
                    claim_held = False
                    logger.info(
                        "Goal %s: execution conditions no longer satisfied; "
                        "returning to pending",
                        goal_id,
                    )
                    break

                # v57 G5：定义漂移护栏 —— approved_digest 是最后一次用户确认
                # 的定义指纹；执行期间定义字段被绕过 update 路径改写时阻塞等确认。
                drift_detail = self._definition_drift_detail(goal)
                if drift_detail is not None:
                    applied = self._apply_auto_block(
                        goal,
                        GoalReasonCode.DEFINITION_DRIFT,
                        drift_detail,
                        expected_revision=int(goal.revision),
                    )
                    if not applied:
                        continue
                    claim_held = False
                    logger.warning(
                        "Goal %s auto-blocked: %s", goal_id, drift_detail
                    )
                    break

                # 2. 执行一轮（v36：轮次账本 + revision 快照）
                revision_before = int(goal.revision)
                round_id = self._begin_round(
                    goal_id, goal.current_round + 1, utc_now()
                )
                try:
                    round_result = await self.execute_round(goal_id)
                except BaseException as exc:
                    self._fail_round(round_id, repr(exc))
                    raise

                # 3. heartbeat lease 续约（兜底；后台心跳 task 仍在运行）
                self.goal_repo.heartbeat_lease(goal_id)

                goal = self.goal_repo.get(goal_id)
                if not goal:
                    break

                if int(goal.revision) != revision_before:
                    # 用户在轮次执行期间编辑/暂停/取消：本轮写回丢弃，避免
                    # 旧轮结果覆盖新状态。轮次仍记入账本供审计。
                    self._finish_round(round_id, round_result)
                    logger.warning(
                        "Goal %s: round %d discarded (revision %s → %s)",
                        goal_id,
                        round_result.round_number,
                        revision_before,
                        goal.revision,
                    )
                    continue

                goal.rounds.append(round_result)
                goal.current_round += 1
                goal.total_tokens_used += round_result.tokens_used

                # G12：LLM 配额/限流 —— 本轮直接收口 USAGE_LIMITED，不参与
                # 普通失败判定；recoverable_at 到期后由调度器回 PENDING。
                if round_result.usage_limited:
                    self._finish_round(round_id, round_result)
                    applied = self._apply_usage_limited(
                        goal, round_result, revision_before
                    )
                    if not applied:
                        # 用户并发修改：按新状态继续循环。
                        continue
                    claim_held = False
                    logger.warning(
                        "Goal %s usage limited until %s",
                        goal_id,
                        (round_result.usage_limited or {}).get(
                            "recoverable_at"
                        ),
                    )
                    break

                # stop_on_failure：本轮有失败子任务即熔断（G2）
                if goal.budget.stop_on_failure and round_result.tasks_failed > 0:
                    self._finish_round(round_id, round_result)
                    detail = (
                        f"stop_on_failure：本轮 {round_result.tasks_failed} 个"
                        "子任务失败，已停止"
                    )
                    applied = self._apply_auto_block(
                        goal,
                        GoalReasonCode.STOP_ON_FAILURE,
                        detail,
                        expected_revision=revision_before,
                    )
                    if not applied:
                        # 用户并发修改：本轮熔断写回被丢弃，继续按新状态循环。
                        continue
                    claim_held = False
                    logger.warning("Goal %s auto-blocked: %s", goal_id, detail)
                    break

                # 4. 检查点验证
                previous_percentage = goal.completion_percentage
                checkpoint_report = await self.checkpoint_mgr.verify_all(goal.checkpoints)
                goal.completion_percentage = checkpoint_report.progress_percentage
                # G13：完成度变化即刷新活跃时间（提醒扫描按此判定长期不动）。
                if goal.completion_percentage != previous_percentage:
                    goal.progress_updated_at = utc_now()
                # G7：失败检查点集合的确定性缺口指纹 —— 缺口熔断的唯一来源，
                # 不依赖 LLM verifier 是否被调用。
                round_result.gap_fingerprint = self._checkpoint_gap_fingerprint(
                    checkpoint_report
                )

                # 4.5 G8：确定性质量门禁 —— LLM 审查前执行；失败即跳过本轮
                # 审查/审计，把门禁输出作为下一轮反馈；连续失败达上限熔断。
                gate_failure = await self._evaluate_quality_gates(
                    goal, round_result
                )
                if gate_failure is not None:
                    self._finish_round(round_id, round_result)
                    if (
                        gate_failure["attempt"]
                        >= gate_failure["max_attempts"]
                    ):
                        detail = (
                            f"质量门禁连续 {gate_failure['attempt']} 轮失败："
                            f"{gate_failure['command']}"
                        )
                        applied = self._apply_auto_block(
                            goal,
                            GoalReasonCode.GATE_FAILED,
                            detail,
                            expected_revision=revision_before,
                        )
                        if not applied:
                            continue
                        claim_held = False
                        logger.warning(
                            "Goal %s auto-blocked: %s", goal_id, detail
                        )
                        break
                    if not self._save_goal_cas(goal, revision_before):
                        logger.warning(
                            "Goal %s: gate failure save discarded "
                            "(revision changed)",
                            goal_id,
                        )
                        continue
                    await asyncio.sleep(5)
                    continue

                # 5. 完成度审查（Phase 3: LLM 审查）
                is_complete = await self._review_completion(goal, checkpoint_report)

                if is_complete:
                    self._finish_round(round_id, round_result)
                    # v56：先 CAS 持久化本轮（rounds/检查点/完成度），再按
                    # require_acceptance 分流 AWAITING_ACCEPTANCE / COMPLETED。
                    outcome = await self._complete_or_await_acceptance(
                        goal, goal_id, revision_before, checkpoint_report
                    )
                    if outcome == "discarded":
                        continue
                    # 释放 claim（终态/待验收后不再需要）
                    self.goal_repo.release_claim(goal_id)
                    claim_held = False
                    break

                # 5.0 Phase 2：审计轮独立 verifier 复核（只记录，不改判定）
                await self._audit_round(
                    goal, checkpoint_report, round_result.round_number
                )
                # 审计结果（llm_review）写回轮次账本。
                self._finish_round(round_id, round_result)

                # 5.01 Phase 2：同因熔断（连续 N 轮同一错误原因 → 立即阻塞，
                # 即使期间偶有部分任务成功也不空转到 max_rounds）
                cause_streak = self._repeated_error_streak(goal.rounds)
                if cause_streak >= SAME_CAUSE_BLOCK_THRESHOLD:
                    detail = (
                        f"连续 {cause_streak} 轮同一错误原因："
                        f"{self._error_signature(goal.rounds[-1])[:120]}"
                    )
                    applied = self._apply_auto_block(
                        goal,
                        GoalReasonCode.SAME_ERROR,
                        detail,
                        expected_revision=revision_before,
                    )
                    if not applied:
                        continue
                    claim_held = False
                    logger.warning("Goal %s auto-blocked: %s", goal_id, detail)
                    break

                # G16：无进展轮但目标会话仍有活跃后台作业 → 自动 WAIT，
                # 不计入无进展熔断（空转往往只是在等后台任务）。
                if _round_made_no_progress(
                    previous_percentage, checkpoint_report, round_result
                ):
                    auto_wait = self._maybe_auto_wait(goal, revision_before)
                    if auto_wait == "discarded":
                        continue
                    if auto_wait == "waiting":
                        claim_held = False
                        continue

                # 5.1 Phase 2：无进展熔断（连续 N 轮零成功且完成度未涨）
                no_progress_streak = self._next_no_progress_streak(
                    no_progress_streak,
                    round_result,
                    previous_percentage,
                    goal.completion_percentage,
                )
                if no_progress_streak >= NO_PROGRESS_BLOCK_THRESHOLD:
                    detail = (
                        f"连续 {no_progress_streak} 轮无推进"
                        "（无成功子任务且完成度未提升），已自动阻塞"
                    )
                    applied = self._apply_auto_block(
                        goal,
                        GoalReasonCode.NO_PROGRESS,
                        detail,
                        expected_revision=revision_before,
                    )
                    if not applied:
                        continue
                    claim_held = False
                    logger.warning("Goal %s auto-blocked: %s", goal_id, detail)
                    break

                # 5.2 G6/G7 熔断：重复回复 / 无工具动作 / 同一缺口 / verifier 失效
                breaker = self._round_breaker_reason(goal, checkpoint_report)
                if breaker is not None:
                    code, detail = breaker
                    applied = self._apply_auto_block(
                        goal,
                        code,
                        detail,
                        expected_revision=revision_before,
                    )
                    if not applied:
                        continue
                    claim_held = False
                    logger.warning("Goal %s auto-blocked: %s", goal_id, detail)
                    break

                # 6. 保存进度（CAS：用户并发编辑/暂停时丢弃本轮写回）
                if not self._save_goal_cas(goal, revision_before):
                    logger.warning(
                        "Goal %s: round %d save discarded (revision changed)",
                        goal_id,
                        round_result.round_number,
                    )
                    continue

                # 7. 短暂间隔（避免过快循环）
                await asyncio.sleep(5)

            # 预算耗尽：循环正常退出但目标仍是 RUNNING —— 收口为 PAUSED，
            # 释放 claim，等待用户上调预算后 resume。
            if exited_due_to_budget and claim_held:
                current = self.goal_repo.get(goal_id)
                if current is not None and current.status is GoalStatus.RUNNING:
                    current.status = GoalStatus.PAUSED
                    current.status_reason = budget_stop_reason or {
                        "code": GoalReasonCode.ROUND_LIMIT,
                        "detail": "达到执行预算上限",
                    }
                    current.last_error = current.last_error or (
                        "达到执行预算上限，执行循环已暂停"
                    )
                    self.goal_repo.release_claim(goal_id)
                    self.goal_repo.update(current)
                    push_goal_notification(current)
                    claim_held = False

        except asyncio.CancelledError:
            logger.info("Goal %s execution loop cancelled", goal_id)
            raise

        except Exception as e:
            logger.error("Goal %s execution failed: %s", goal_id, e)
            goal = self.goal_repo.get(goal_id)
            if goal:
                await self._apply_degradation(goal, e)
                # D3 终态不可逆写入（迟到写回 rowcount=0 静默丢弃）
                committed = self.goal_repo.try_update_terminal_status(
                    goal_id, "failed",
                    completed_at=utc_now().isoformat(),
                    last_error=str(e),
                    degradation_level=goal.degradation_level.value,
                )
                if committed:
                    # 重新加载 goal 以获取终态快照（含 last_error / completed_at）
                    goal = self.goal_repo.get(goal_id) or goal
                    push_goal_notification(goal)
                # 释放 claim
                self.goal_repo.release_claim(goal_id)
        finally:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task
            unregister_loop_task(goal_id)

    async def _heartbeat_loop(self, goal_id: str) -> None:
        """执行循环期间按固定间隔续约 lease，防止长轮被 recovery 误回收。

        G11：同一 tick 顺带刷新未收口轮次账本的 ``heartbeat_at`` —— 进程
        崩溃后恢复扫描按最后心跳结算中断轮的活跃时长（而非整段墙钟）。
        """
        while True:
            await asyncio.sleep(LOOP_HEARTBEAT_INTERVAL_SECONDS)
            try:
                self.goal_repo.heartbeat_lease(goal_id)
                heartbeat_rounds = getattr(
                    self.goal_repo, "heartbeat_open_rounds", None
                )
                if heartbeat_rounds is not None:
                    heartbeat_rounds(goal_id)
            except Exception:  # noqa: BLE001 — 心跳失败不拖垮执行循环
                logger.debug(
                    "Goal %s: heartbeat failed", goal_id, exc_info=True
                )

    def _cancel_loop_task(self, goal_id: str) -> None:
        """停止在飞的执行循环（线程安全）。

        pause/block/disarm/cancel 都可能从非事件循环线程（如 API 线程池）
        调用；与 JobRegistry 同款：跨线程时用 ``call_soon_threadsafe``。
        """
        task = self._loop_tasks.pop(goal_id, None)
        if task is None or task.done():
            return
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
            logger.debug("Goal %s: loop closed, skip task cancel", goal_id)

    async def _should_continue(self, goal: Goal) -> bool:
        """判断是否应该继续执行"""
        # 状态检查
        if goal.status in (GoalStatus.COMPLETED, GoalStatus.FAILED, GoalStatus.CANCELLED):
            return False
        return self._budget_stop_reason(goal) is None

    def _budget_stop_reason(self, goal: Goal) -> Optional[Dict[str, str]]:
        """返回预算耗尽的具体原因码（v36：PAUSED 不再只有笼统文案）。"""
        if goal.current_round >= goal.budget.max_rounds:
            logger.info(f"Goal {goal.id}: max rounds reached ({goal.budget.max_rounds})")
            return {
                "code": GoalReasonCode.ROUND_LIMIT,
                "detail": f"达到最大轮次 {goal.budget.max_rounds}",
            }

        # 时长预算按"累计活跃执行时长"计（Phase 2 wait barrier）：
        # 时间窗等待、PAUSED 间隙、轮间 sleep 都不消耗 max_hours。
        active_hours = self._active_seconds(goal) / 3600
        if active_hours >= goal.budget.max_hours:
            logger.info(
                f"Goal {goal.id}: active-hours budget reached "
                f"({active_hours:.2f} >= {goal.budget.max_hours})"
            )
            return {
                "code": GoalReasonCode.TIME_BUDGET,
                "detail": f"达到活跃时长预算 {goal.budget.max_hours}h",
            }

        if goal.total_tokens_used >= goal.budget.max_tokens:
            logger.info(
                f"Goal {goal.id}: max tokens reached "
                f"({goal.total_tokens_used} >= {goal.budget.max_tokens})"
            )
            return {
                "code": GoalReasonCode.TOKEN_BUDGET,
                "detail": f"达到 token 预算 {goal.budget.max_tokens}",
            }
        return None

    @staticmethod
    def _tighten_budget_with_inference(
        budget: ExecutionBudget,
        description: str,
        contract: Optional[GoalContract],
    ) -> ExecutionBudget:
        """v57 G4：显式预算识别 —— 只收紧不放宽（推断值 < 当前值才覆盖）。"""
        text = description or ""
        if contract is not None:
            text += "\n" + "\n".join(
                value
                for value in (
                    contract.outcome,
                    contract.verification,
                    contract.constraints,
                    contract.boundaries,
                    contract.stop_when,
                )
                if value
            )
        inferred = infer_explicit_budget(text)
        if not inferred:
            return budget
        max_rounds = budget.max_rounds
        if "max_rounds" in inferred and inferred["max_rounds"] < max_rounds:
            max_rounds = int(inferred["max_rounds"])
        max_hours = budget.max_hours
        if "max_hours" in inferred and inferred["max_hours"] < max_hours:
            max_hours = float(inferred["max_hours"])
        max_tokens = budget.max_tokens
        if "max_tokens" in inferred and inferred["max_tokens"] < max_tokens:
            max_tokens = int(inferred["max_tokens"])
        if (
            max_rounds == budget.max_rounds
            and max_hours == budget.max_hours
            and max_tokens == budget.max_tokens
        ):
            return budget
        logger.info(
            "goal budget tightened from explicit text: rounds=%s hours=%s tokens=%s",
            max_rounds, max_hours, max_tokens,
        )
        return ExecutionBudget(
            max_rounds=max_rounds,
            max_hours=max_hours,
            max_tokens=max_tokens,
            stop_on_failure=budget.stop_on_failure,
        )

    def _round_budget_exceeded(
        self,
        goal: Goal,
        tokens_used: int,
        elapsed_seconds: float,
    ) -> Optional[Tuple[str, str]]:
        """v57 G2：轮内预算硬栅栏判据 —— 返回 (原因码, 说明) 或 None。

        token：goal.total_tokens_used + 本轮已用 ≥ max_tokens；
        时长：已完成轮活跃秒数 + 本轮已耗时 ≥ max_hours。
        """
        if goal.total_tokens_used + tokens_used >= goal.budget.max_tokens:
            return (
                GoalReasonCode.TOKEN_BUDGET,
                f"轮内 token 预算触顶（{goal.total_tokens_used + tokens_used}"
                f" ≥ {goal.budget.max_tokens}）",
            )
        active_hours = (
            self._active_seconds(goal) + max(0.0, elapsed_seconds)
        ) / 3600
        if active_hours >= goal.budget.max_hours:
            return (
                GoalReasonCode.TIME_BUDGET,
                f"轮内活跃时长预算触顶（{active_hours:.2f}h ≥ "
                f"{goal.budget.max_hours}h）",
            )
        return None

    @staticmethod
    def _derived_no_progress_streak(rounds: List[ExecutionRound]) -> int:
        """v57 G3：从轮次记录推导尾部「连续无进展」轮数（两阶段 nudge 用）。

        无进展 = 无成功子任务且检查点完成数未超前轮（checkpoints_verified
        是各轮结算时的累计值）；usage_limited 轮为配额断点，不计数也不延续。
        """
        streak = 0
        for idx in range(len(rounds) - 1, -1, -1):
            record = rounds[idx]
            if record.usage_limited:
                break
            prev_verified = (
                rounds[idx - 1].checkpoints_verified if idx > 0 else 0
            )
            if (
                record.tasks_succeeded > 0
                or record.checkpoints_verified > prev_verified
            ):
                break
            streak += 1
        return streak

    @staticmethod
    def _definition_drift_detail(goal: Goal) -> Optional[str]:
        """v57 G5：定义漂移检测 —— 当前定义指纹与已批准指纹不一致时返回说明。

        ``approved_digest`` 由 create/update（用户编辑路径）维护；执行期间
        定义字段（契约/检查点/门禁/预算/时窗…）不应被其他路径改写。
        空 digest（v56 前的旧目标）跳过。
        """
        if not goal.approved_digest:
            return None
        current = compute_approved_digest(goal)
        if current == goal.approved_digest:
            return None
        return (
            "目标定义在执行期间被修改（approved_digest 不符："
            f"{goal.approved_digest} → {current}）；已停止等待用户确认，"
            "请检查目标定义后 resume"
        )

    @staticmethod
    def _next_no_progress_streak(
        streak: int,
        round_result: ExecutionRound,
        previous_percentage: float,
        current_percentage: float,
    ) -> int:
        """更新"连续无推进"计数：有成功子任务或完成度上涨即清零。"""
        made_progress = (
            round_result.tasks_succeeded > 0
            or current_percentage > previous_percentage
        )
        return 0 if made_progress else streak + 1

    @staticmethod
    def _active_seconds(goal: Goal) -> float:
        """累计活跃执行时长（Phase 2 wait barrier 的计量口径）。

        只统计已完成轮次的 ``completed_at - started_at``；时间窗等待、
        PAUSED 间隙、轮间 sleep 都不计入，等待不消耗时长预算。
        """
        total = 0.0
        for record in goal.rounds:
            if record.completed_at is None:
                continue
            total += max(
                0.0, (record.completed_at - record.started_at).total_seconds()
            )
        return total

    @staticmethod
    def _gate_attempt_streak(
        rounds: List[ExecutionRound], command: str
    ) -> int:
        """统计轮次尾部"连续同一门禁失败"的轮数（断链即停）。"""
        target = gate_fingerprint(command)
        streak = 0
        for record in reversed(rounds):
            failure = record.gate_failure
            if not failure:
                break
            fingerprint = failure.get("fingerprint") or gate_fingerprint(
                str(failure.get("command", ""))
            )
            if fingerprint != target:
                break
            streak += 1
        return streak

    def _default_gate_cwd(self, goal: Goal) -> Optional[str]:
        """v56：质量门禁默认 cwd —— 目标绑定会话的工作区；无绑定返回 None。"""
        if not goal.session_id:
            return None
        try:
            from backend.data.database import get_database
            from backend.office.session_workspace import get_workspace_binding

            binding = get_workspace_binding(
                get_database().get_connection(), goal.session_id
            )
            workspace_path = getattr(binding, "workspace_path", None)
            if workspace_path and os.path.isdir(str(workspace_path)):
                return str(workspace_path)
        except Exception:  # noqa: BLE001 — 工作区解析失败不阻断门禁
            logger.debug("gate cwd resolution failed", exc_info=True)
        return None

    async def _evaluate_quality_gates(
        self, goal: Goal, round_result: ExecutionRound
    ) -> Optional[Dict[str, Any]]:
        """G8：检查点后、LLM 审查前执行确定性门禁。

        失败时把明细（命令 / 退出码 / 输出尾部 / 连续尝试次数）写进
        ``round_result.gate_failure`` 并返回；全部门禁通过返回 None。
        门禁执行器自身永不抛错，此处无需额外异常处理。

        v56：默认在目标会话绑定的工作区目录执行（此前落在服务进程 cwd，
        pytest 一类命令必然跑错地方）；单条门禁的 ``cwd`` 字段可覆盖。
        """
        result = await run_quality_gates(goal, cwd=self._default_gate_cwd(goal))
        if result is None:
            return None
        gates = normalize_quality_gates(goal.quality_gates)
        failure: Dict[str, Any] = {
            "command": result.command,
            "exit_code": result.exit_code,
            "output_tail": result.output_tail,
            "timed_out": result.timed_out,
            "duration_s": result.duration_s,
            "fingerprint": gate_fingerprint(result.command),
            "max_attempts": gate_max_attempts_for(gates, result.command),
        }
        round_result.gate_failure = failure
        # 当前轮已追加进 goal.rounds —— 尾部连续失败计数即"第几次尝试"。
        failure["attempt"] = self._gate_attempt_streak(
            goal.rounds, result.command
        )
        logger.warning(
            "Goal %s: quality gate failed (attempt %d/%d): %s",
            goal.id,
            failure["attempt"],
            failure["max_attempts"],
            result.command,
        )
        return failure

    async def _park_until_wait_resolved(
        self, goal_id: str, claim_held: bool
    ) -> Tuple[Optional[Goal], bool]:
        """G9：执行循环停泊等待屏障，返回最新目标与认领状态。

        等待期间释放认领、按 ``WAIT_POLL_INTERVAL_SECONDS`` 轮询；屏障
        满足或状态被用户改变（pause/cancel 等）即返回。返回的 goal 为
        None 表示目标已消失。
        """
        if claim_held:
            self.goal_repo.release_claim(goal_id)
        claim_held = False
        parked = self.goal_repo.get(goal_id)
        while parked is not None and parked.status is GoalStatus.WAITING:
            # G16：等待对象仍活跃则续期，硬到期从最后一次活动起算。
            self._renew_wait_if_active(parked)
            if self._wait_barrier_met(parked):
                resolved = await self.resolve_wait(
                    goal_id, reason="等待屏障满足"
                )
                return resolved or parked, claim_held
            await asyncio.sleep(WAIT_POLL_INTERVAL_SECONDS)
            parked = self.goal_repo.get(goal_id)
        return parked, claim_held

    @staticmethod
    def _error_signature(record: ExecutionRound) -> str:
        """把轮次错误归一化为可比较的签名（小写、限长 200 字符）。"""
        return (record.error_message or "").strip().lower()[:200]

    @staticmethod
    def _first_task_error(
        execution_results: List[Dict[str, Any]],
    ) -> Optional[str]:
        """取本轮首个失败任务的错误文本（截断 200 字符），无失败返回 None。"""
        for item in execution_results:
            if item.get("status") == "failed" and item.get("error"):
                return str(item["error"])[:200]
        return None

    @classmethod
    def _repeated_error_streak(cls, rounds: List[ExecutionRound]) -> int:
        """统计轮次尾部"连续同一错误原因"的轮数；空错误不参与计数。"""
        streak = 0
        tail = ""
        for record in reversed(rounds):
            # G12：配额受限轮不是任务本身的失败原因，视为链断点，
            # 不计入同因熔断（否则 resume 后尾部污染会误熔断）。
            if record.usage_limited:
                break
            signature = cls._error_signature(record)
            if not signature:
                break
            if not tail:
                tail = signature
                streak = 1
            elif signature == tail:
                streak += 1
            else:
                break
        return streak

    @staticmethod
    def _block_repeat_count(goal: Goal, code: str) -> int:
        """G18：同因重复阻塞计数 —— 上次阻塞 code 相同则续计，否则从 1 起。"""
        prev = goal.block_reason
        if isinstance(prev, dict) and prev.get("code") == code:
            try:
                return max(1, int(prev.get("repeat", "1"))) + 1
            except (TypeError, ValueError):
                return 2
        return 1

    def _apply_auto_block(
        self,
        goal: Goal,
        code: str,
        detail: str,
        expected_revision: Optional[int] = None,
    ) -> bool:
        """熔断共用收口：落 BLOCKED、释放 claim、持久化并推通知。

        ``expected_revision`` 非空时走 CAS；若用户在此期间编辑/暂停/取消，
        本轮熔断写回被丢弃（返回 False），不覆盖用户操作。
        """
        # G18：同因重复阻塞归并 —— repeat 写入 JSON，resume 清空后从 1 重计。
        repeat = self._block_repeat_count(goal, code)
        block = BlockReason(code=code, detail=detail).to_dict()
        block["repeat"] = str(repeat)
        goal.status = GoalStatus.BLOCKED
        goal.block_reason = block
        goal.status_reason = dict(block)
        goal.last_error = detail
        if expected_revision is not None:
            if not self._save_goal_cas(goal, expected_revision):
                logger.warning(
                    "Goal %s: auto-block discarded (revision changed by user)",
                    goal.id,
                )
                return False
            self.goal_repo.release_claim(goal.id)
        else:
            self.goal_repo.release_claim(goal.id)
            self.goal_repo.update(goal)
        push_goal_notification(goal)
        return True

    @staticmethod
    def _usage_recovery_seconds(error: LLMError) -> float:
        """G12：从限流错误推出恢复等待秒数（夹紧到安全区间）。"""
        raw = getattr(error, "retry_after", None)
        try:
            seconds = (
                float(raw)
                if raw is not None
                else USAGE_RECOVERY_DEFAULT_SECONDS
            )
        except (TypeError, ValueError):
            seconds = USAGE_RECOVERY_DEFAULT_SECONDS
        return min(
            max(seconds, USAGE_RECOVERY_MIN_SECONDS),
            USAGE_RECOVERY_MAX_SECONDS,
        )

    def _apply_usage_limited(
        self,
        goal: Goal,
        round_result: ExecutionRound,
        expected_revision: Optional[int] = None,
    ) -> bool:
        """G12 收口：落 USAGE_LIMITED、释放 claim、持久化并推通知。

        与 ``_apply_auto_block`` 同一 CAS 语义：用户期间编辑/暂停/取消时
        本次写回被丢弃（返回 False），不覆盖用户操作。
        """
        from backend.domain.time_utils import ensure_utc

        recoverable_at: Optional[datetime] = None
        raw_recoverable = (round_result.usage_limited or {}).get(
            "recoverable_at"
        )
        if raw_recoverable:
            try:
                recoverable_at = ensure_utc(
                    datetime.fromisoformat(raw_recoverable)
                )
            except (TypeError, ValueError):
                recoverable_at = None
        if recoverable_at is None:
            recoverable_at = utc_now() + timedelta(
                seconds=USAGE_RECOVERY_DEFAULT_SECONDS
            )

        detail = (
            "LLM 配额/限流，可恢复时刻 "
            f"{recoverable_at.isoformat()} 后自动恢复"
        )
        goal.status = GoalStatus.USAGE_LIMITED
        goal.recoverable_at = recoverable_at
        goal.status_reason = {
            "code": GoalReasonCode.USAGE_LIMITED,
            "detail": detail,
        }
        goal.last_error = round_result.error_message or detail
        if expected_revision is not None:
            if not self._save_goal_cas(goal, expected_revision):
                logger.warning(
                    "Goal %s: usage-limited write discarded "
                    "(revision changed by user)",
                    goal.id,
                )
                return False
            self.goal_repo.release_claim(goal.id)
        else:
            self.goal_repo.release_claim(goal.id)
            self.goal_repo.update(goal)
        push_goal_notification(goal)
        return True

    def restore_due_usage_limited(self, now: Optional[datetime] = None) -> int:
        """G12：把恢复时刻已到的 USAGE_LIMITED 目标回 PENDING（调度器周期调用）。

        旧测试桩可能未实现新仓库方法 —— getattr 探测后静默跳过（fail-open）。
        """
        finder = getattr(self.goal_repo, "find_due_usage_limited", None)
        restorer = getattr(
            self.goal_repo, "restore_usage_limited_to_pending", None
        )
        if finder is None or restorer is None:
            return 0
        now_iso = (now or utc_now()).isoformat()
        restored = 0
        for goal in finder(now_iso):
            if restorer(goal.id):
                restored += 1
                logger.info(
                    "Goal %s: usage limit recovered, back to PENDING",
                    goal.id,
                )
        return restored

    async def _audit_round(
        self,
        goal: Goal,
        checkpoint_report: CheckpointReport,
        round_number: int,
    ) -> None:
        """Phase 2：审计轮调用独立 verifier 复核，只记录、不改判定。

        verifier 是 tool-less 的否决式闸门（见 ``GoalVerifier``），这里
        不把它当完成判据，只把审计理由写进本轮 ``llm_review`` 供事后追责。
        审计失败一律 fail-open，不得拖垮执行循环。
        """
        if round_number % AUDIT_EVERY_ROUNDS != 0:
            return
        try:
            verdict = await self.verifier.verify(goal, checkpoint_report)
        except Exception:  # noqa: BLE001 — 审计失败不影响执行
            logger.debug(
                "Goal %s: audit round verifier failed", goal.id, exc_info=True
            )
            self._mark_verifier_failed(goal)
            return
        self._record_verdict(goal, verdict)
        logger.info(
            "Goal %s: audit round %d verdict source=%s complete=%s confidence=%.2f",
            goal.id,
            round_number,
            verdict.source,
            verdict.is_complete,
            verdict.confidence,
        )

    @staticmethod
    def _truncate_handoff_field(
        text: Optional[str], limit: int = FRESH_CONTEXT_FIELD_LIMIT
    ) -> str:
        """G14：handoff 字段限长（空值给占位，防止模板断裂）。"""
        value = (text or "").strip()
        if not value:
            return "（无）"
        if len(value) <= limit:
            return value
        return value[:limit] + "…"

    @staticmethod
    def _fresh_context_text(goal: Goal) -> str:
        """G14：不可变 objective + 上一轮结构化交接（Ralph fresh-context）。

        prompt 只含两块确定性内容：目标本身不随轮次变化；handoff 从上轮
        ``ExecutionRound`` 与检查点派生（status / summary / evidence /
        nextSteps / blocker），各字段限长防止上下文膨胀。

        G22：增补预算行、检查点验证 hint、budget_cut 提示、复核意见、
        近 3 轮轨迹与外部证据缺口（既有行格式不动，只插新行）。
        """
        verified = sum(1 for c in goal.checkpoints if c.verified)
        lines = [
            "# 不可变目标",
            f"名称：{goal.name}",
            f"描述：{goal.description}",
        ]
        contract_text = GoalService._contract_text(goal)
        if contract_text:
            lines.append(contract_text)
        lines.extend([
            "",
            "## 当前进度",
            (
                f"已完成 {goal.current_round} 轮，完成度 "
                f"{goal.completion_percentage:.1f}%，检查点 "
                f"{verified}/{len(goal.checkpoints)} 通过。"
            ),
            (
                f"预算：轮次 {goal.current_round}/{goal.budget.max_rounds}，"
                f"tokens {goal.total_tokens_used}/{goal.budget.max_tokens}，"
                f"时限 {goal.budget.max_hours}h"
            ),
        ])
        pending_checkpoints = [c for c in goal.checkpoints if not c.verified]
        if pending_checkpoints:
            lines.append("待达成检查点：")
            for checkpoint in pending_checkpoints[:7]:
                hint = (
                    checkpoint.verification_command
                    or checkpoint.file_path
                    or ""
                )
                suffix = f"（验证：{hint[:80]}）" if hint else ""
                lines.append(
                    "- "
                    + GoalService._truncate_handoff_field(
                        checkpoint.description, 120
                    )
                    + suffix
                )
        lines.extend(["", "## 上一轮交接"])
        if not goal.rounds:
            lines.append("状态：首轮执行，无历史交接。")
        else:
            last_round = goal.rounds[-1]
            if last_round.usage_limited:
                status = "usage_limited"
            elif last_round.tasks_succeeded > 0:
                status = "progressed"
            else:
                status = "failed"
            lines.append(f"状态：{status}")
            lines.append(
                "摘要："
                + GoalService._truncate_handoff_field(
                    last_round.error_message or last_round.llm_review
                )
            )
            lines.append(
                f"证据：上一轮执行 {last_round.tasks_executed} 个子任务，"
                f"成功 {last_round.tasks_succeeded}，失败 "
                f"{last_round.tasks_failed}。"
            )
            if last_round.verifier_verdict:
                lines.append(
                    f"复核：verifier 判定 {last_round.verifier_verdict}"
                    f"（置信度 {last_round.verifier_confidence or 0:.2f}）。"
                )
            if last_round.next_action:
                lines.append(
                    "下一步："
                    + GoalService._truncate_handoff_field(
                        last_round.next_action
                    )
                )
            if last_round.gate_failure:
                lines.append(
                    "阻塞：上一轮质量门禁失败"
                    f"（{last_round.gate_failure.get('command', '?')}）。"
                )
            if last_round.budget_cut:
                lines.append(
                    f"截断：上一轮因 {last_round.budget_cut} 预算触顶提前终止"
                    "（部分进展已保留）。"
                )
            review_text = (last_round.llm_review or "").strip()
            summary_source = (
                last_round.error_message or last_round.llm_review or ""
            ).strip()
            if review_text and review_text != summary_source:
                lines.append(
                    "复核意见："
                    + GoalService._truncate_handoff_field(review_text)
                )
            recent_parts = []
            for record in goal.rounds[-3:]:
                part = (
                    f"第 {record.round_number} 轮 成功 "
                    f"{record.tasks_succeeded}/{record.tasks_executed}"
                )
                if record.verifier_verdict:
                    part += f"｜verdict {record.verifier_verdict}"
                if record.budget_cut:
                    part += f"｜截断 {record.budget_cut}"
                recent_parts.append(part)
            lines.append("最近轮次：" + "；".join(recent_parts))
            evidence_gaps = hard_failures(last_round.evidence_results)
            if evidence_gaps:
                missing = "、".join(
                    str(item.get("requirement") or "")
                    for item in evidence_gaps[:5]
                )
                lines.append(
                    "证据缺口："
                    + GoalService._truncate_handoff_field(missing)
                )
        lines.extend([
            "",
            "请只依据以上目标与交接继续推进；不要假设任何更早会话的上下文。",
        ])
        return "\n".join(lines)

    @staticmethod
    def _contract_text(goal: Goal) -> str:
        """v56：完成契约块（非空项，注入 Planner 请求与 fresh prompt）。

        G20：增 ``evidence`` 字段（外部证据要求，限长 1000 —— 多行条目
        语法需要比单段 400 字更宽的空间）。
        """
        contract = goal.contract
        if contract is None or contract.is_empty():
            return ""
        labels = (
            ("outcome", "成果（要达成什么）"),
            ("verification", "验收依据（怎么验）"),
            ("constraints", "约束（必须遵守）"),
            ("boundaries", "边界（明确不可做）"),
            ("stop_when", "停损条件（何时停止）"),
            ("evidence", "外部证据（完成前必须验证）"),
        )
        lines = ["[完成契约]"]
        for field_name, label in labels:
            value = (getattr(contract, field_name) or "").strip()
            if value:
                limit = 1000 if field_name == "evidence" else 400
                lines.append(f"- {label}：{value[:limit]}")
        return "\n".join(lines)

    @staticmethod
    def _pending_checkpoints_text(goal: Goal) -> str:
        """v56：待达成检查点清单（注入非 fresh 模式的本轮请求）。"""
        pending = [c for c in goal.checkpoints if not c.verified]
        if not pending:
            return ""
        lines = ["[检查点清单] 完成判定以这些检查点为准（尚未通过）："]
        for cp in pending[:10]:
            hint = cp.verification_command or cp.file_path or ""
            suffix = f"（验证：{hint[:80]}）" if hint else ""
            lines.append(f"- {cp.description[:120]}{suffix}")
        return "\n".join(lines)

    @staticmethod
    def _round_request_text(goal: Goal, round_number: int) -> tuple:
        """本轮送给 Planner 的目标文本 + 是否审计轮（Phase 2 / G8 / G14）。

        G8：上一轮确定性门禁失败时，把命令、退出码与输出尾部直接注入
        本轮请求，让下一轮先修门禁而不是靠 LLM 猜进展。
        G14：fresh_context 模式下改用「不可变目标 + 上一轮结构化交接」组
        prompt —— 每轮只携带确定性派生的 handoff，不延续会话上下文。
        v56：非 fresh 模式补契约块 + 待达成检查点清单；上一轮验收驳回的
        反馈（acceptance_feedback）注入本轮请求。
        """
        audit_required = round_number % AUDIT_EVERY_ROUNDS == 0
        if goal.fresh_context:
            text = GoalService._fresh_context_text(goal)
        else:
            parts = [goal.description]
            contract_text = GoalService._contract_text(goal)
            if contract_text:
                parts.append(contract_text)
            checkpoints_text = GoalService._pending_checkpoints_text(goal)
            if checkpoints_text:
                parts.append(checkpoints_text)
            text = "\n\n".join(parts)
        failure = goal.rounds[-1].gate_failure if goal.rounds else None
        if failure:
            text += (
                "\n\n[质量门禁] 上一轮确定性门禁失败"
                f"（第 {failure.get('attempt', '?')}/"
                f"{failure.get('max_attempts', '?')} 次尝试）："
                f"`{failure.get('command', '')}`\n"
                f"退出码：{failure.get('exit_code')}\n"
                "输出尾部：\n"
                f"{failure.get('output_tail', '')}\n"
                "请先修复门禁失败（测试 / lint / 构建）再推进；"
                "门禁未通过前不得声明完成。"
            )
        feedback = (goal.acceptance_feedback or "").strip()
        if feedback:
            text += (
                "\n\n[验收驳回] 用户验收未通过，反馈如下：\n"
                f"{feedback[:1500]}\n"
                "请针对反馈修正后再次完成目标；不要重复已被驳回的做法。"
            )
        # v57 G3：无进展两阶段 —— 连续无进展 ≥1 轮注入 nudge（要求改变
        # 策略）；≥3 轮仍由外层自动阻塞（阈值不变）。
        no_progress_streak = GoalService._derived_no_progress_streak(goal.rounds)
        if no_progress_streak >= 1:
            text += (
                f"\n\n[无进展提醒] 最近 {no_progress_streak} 轮没有产生可验证"
                "进展（无成功子任务且检查点完成度未提升）。请改变策略：重读"
                "检查点与证据、缩小任务粒度、先解决阻塞点，不要重复上一轮"
                "的做法；连续 3 轮无进展将自动阻塞。"
            )
        # G20：上一轮外部证据评估存在硬失败项时，把缺口注入本轮请求。
        evidence_failures = (
            hard_failures(goal.rounds[-1].evidence_results)
            if goal.rounds
            else []
        )
        if evidence_failures:
            gap_lines = ["\n\n[外部证据] 上一轮完成前的外部证据未满足："]
            for item in evidence_failures[:5]:
                gap_lines.append(
                    f"- {item.get('requirement', '')}"
                    f"（{str(item.get('detail') or '')[:200]}）"
                )
            gap_lines.append(
                "请先生成缺失的文件 / 修复命令使其通过，再声明完成；"
                "外部证据未通过前不会判定完成。"
            )
            text += "\n".join(gap_lines)
        if not audit_required:
            return text, False
        return (
            text
            + "\n\n[终态审计] 本轮为周期审计轮：请对照目标与检查点证据"
            "核验是否真正达成；不要把轮次推进、心跳或工具调用次数当作进展。",
            True,
        )

    async def execute_round(self, goal_id: str) -> ExecutionRound:
        """
        执行一轮迭代

        1. 使用 Planner 分解目标为任务
        2. 执行任务（复用编排系统）
        3. 记录执行结果
        """
        from pathlib import Path

        from backend.data.database import get_database

        # TEC M3: 续跑派发收窄 —— 禁用子 agent 自派生 + 后台派发。
        from backend.domain.tool_names import CONTINUATION_DENIED_TOOLS
        from backend.domain.tool_policy import BACKGROUND_DENY
        from backend.orchestration.llm_factory import load_llm_config_from_settings
        from backend.orchestration.models import RecoveryPolicy, TaskPacket
        from backend.orchestration.planner import Planner
        from backend.orchestration.subagent_runner import SubagentRunner
        from backend.orchestration.task_registry import TaskRegistry
        from backend.orchestration.team_registry import TeamRegistry

        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")

        round_number = goal.current_round + 1
        started_at = utc_now()

        # B3: per-round ledger — 本轮执行在 task_run_ledger 留一行记录
        from backend.services.goal_ledger_bridge import bridge_begin_round
        ledger_run_id = bridge_begin_round(goal_id, goal.name, goal.session_id)

        logger.info(f"Goal {goal_id}: starting round {round_number}")

        tasks_executed = 0
        tasks_succeeded = 0
        tasks_failed = 0
        tokens_used = 0
        error_message = None
        #: G12：本轮因 LLM 配额/限流提前终止的标记（非 None 时收口 USAGE_LIMITED）
        usage_limited: Optional[Dict[str, Any]] = None
        #: v57 G2：本轮被轮内预算硬栅栏截断的维度（token-budget/time-budget）
        budget_cut: Optional[str] = None

        try:
            # 1. 初始化编排系统注册表
            task_registry = TaskRegistry()
            team_registry = TeamRegistry()

            # 2. 使用 Planner 分解目标
            planner = Planner(
                task_registry=task_registry,
                team_registry=team_registry,
                auto_configure=True,
            )

            # 构建上下文（包含前一轮的反馈信息）
            request_text, audit_required = self._round_request_text(
                goal, round_number
            )
            context = {
                "source": "autonomous_goal",
                "goal_id": goal.id,
                "round_number": round_number,
                "previous_rounds": len(goal.rounds),
                "completion_percentage": goal.completion_percentage,
                "audit_required": audit_required,
            }

            plan = await planner.decompose_request(request_text, context=context)
            try:
                self.goal_repo.record_plan_revision(
                    goal.id,
                    [
                        {
                            "task_id": task.task_id,
                            "description": task.description,
                        }
                        for task in plan.tasks
                    ],
                    reason=f"round {round_number}",
                )
            except Exception:  # noqa: BLE001 — 计划版本失败不阻断执行
                logger.debug("record plan revision failed", exc_info=True)

            logger.info(
                f"Goal {goal_id} round {round_number}: "
                f"decomposed into {len(plan.tasks)} tasks"
            )

            # 3. 执行任务（复用编排系统的 LaneExecutor 模式）
            llm_config = load_llm_config_from_settings()
            data_dir = Path(get_database().db_path).parent
            scratch_root = data_dir / "scratch" / f"goal-{goal.id}"
            scratch_root.mkdir(parents=True, exist_ok=True)

            # 记录真实 token 用量起点（UsageTracker 注入 session_id 后记录）
            from backend.services.usage_tracker import UsageTracker

            # v56 A5：无绑定会话时用合成归因键（usage_events.session_id 无
            # 外键约束）。此前 session_id 为空 → 用量恒 0 → max_tokens 预算
            # 永不触发（UI 创建的目标全部如此）。
            usage_session_id = goal.session_id or f"goal-{goal.id}"
            since_ms = int(started_at.timestamp() * 1000)
            tracker = UsageTracker()
            tokens_before = tracker.session_usage_since(
                usage_session_id, since_ms
            )

            # 为每个 task 创建 lane 并执行
            execution_results = []

            for task in plan.tasks:
                # v57 G2：任务间预算硬栅栏 —— token/活跃时长触顶即停止派发
                # 剩余子任务（已完成进展保留；本轮按正常轮返回，外层
                # _budget_stop_reason 在轮边界收口 PAUSED）。
                round_tokens = max(
                    0,
                    tracker.session_usage_since(usage_session_id, since_ms)
                    - tokens_before,
                )
                exceeded = self._round_budget_exceeded(
                    goal,
                    round_tokens,
                    (utc_now() - started_at).total_seconds(),
                )
                if exceeded is not None:
                    budget_cut = exceeded[0]
                    logger.warning(
                        "Goal %s round %d budget fence before task %s: %s",
                        goal_id, round_number, task.task_id, exceeded[1],
                    )
                    break
                tasks_executed += 1

                # 设置 task packet
                task_dir = scratch_root / task.task_id
                task_dir.mkdir(parents=True, exist_ok=True)
                task.packet = TaskPacket(
                    objective=task.description,
                    recovery_policy=RecoveryPolicy(on_failure="retry", max_retries=2),
                )
                task.parameters["goal"] = task.description
                task.parameters["scratch_dir"] = str(task_dir)
                task_registry.repo.update(task)

                # 创建 SubagentRunner 并执行
                interrupt_event = asyncio.Event()
                # TEC M3: 续跑派发收窄 —— 禁用自派生工具 + 禁止后台派发。
                # idle/continuation 调度的子 agent 不应再 fork 子代理或开后台任务。
                agent_runner = SubagentRunner(
                    llm_config,
                    interrupt_event=interrupt_event,
                    session_id=usage_session_id,
                    denied_tools=CONTINUATION_DENIED_TOOLS,
                    background_mode=BACKGROUND_DENY,
                )

                # v57 G2：任务执行期间的预算看门狗 —— 每 BUDGET_WATCH_INTERVAL_SECONDS
                # 巡检；触顶置位 interrupt_event（子代理收到优雅中断，完成
                # 当前步骤后收尾返回），并记录截断维度。
                watchdog_state: Dict[str, Any] = {}

                async def _budget_watchdog(
                    _state: Dict[str, Any] = watchdog_state,
                    _evt: asyncio.Event = interrupt_event,
                ) -> None:
                    while True:
                        await asyncio.sleep(BUDGET_WATCH_INTERVAL_SECONDS)
                        watch_tokens = max(
                            0,
                            tracker.session_usage_since(
                                usage_session_id, since_ms
                            )
                            - tokens_before,
                        )
                        watch_exceeded = self._round_budget_exceeded(
                            goal,
                            watch_tokens,
                            (utc_now() - started_at).total_seconds(),
                        )
                        if watch_exceeded is not None:
                            _state["cut"] = watch_exceeded[0]
                            logger.warning(
                                "Goal %s round %d budget watchdog (%s): %s",
                                goal_id, round_number,
                                watch_exceeded[0], watch_exceeded[1],
                            )
                            _evt.set()
                            return

                watchdog_task = asyncio.create_task(_budget_watchdog())
                try:
                    task_registry.mark_running(task.task_id)
                    result = await agent_runner(task, agent_id="default")

                    if result.get("status") == "succeeded":
                        tasks_succeeded += 1
                        execution_results.append({
                            "task_id": task.task_id,
                            "status": "succeeded",
                            "output": result.get("output", "")[:500],
                        })
                    else:
                        tasks_failed += 1
                        execution_results.append({
                            "task_id": task.task_id,
                            "status": "failed",
                            "error": result.get("error", "unknown"),
                        })

                except Exception as task_error:
                    tasks_failed += 1
                    task_registry.mark_failed(task.task_id, error=str(task_error))
                    execution_results.append({
                        "task_id": task.task_id,
                        "status": "failed",
                        "error": str(task_error),
                    })
                    # G12：配额/限流不是普通失败 —— 后续子任务只会同样撞墙，
                    # 立即停止本轮并按可恢复时刻收口 USAGE_LIMITED。
                    if (
                        isinstance(task_error, LLMError)
                        and task_error.type is LLMErrorType.RATE_LIMITED
                    ):
                        recoverable_at = utc_now() + timedelta(
                            seconds=self._usage_recovery_seconds(task_error)
                        )
                        usage_limited = {
                            "recoverable_at": recoverable_at.isoformat(),
                        }
                        error_message = str(task_error)
                        logger.warning(
                            "Goal %s round %d hit LLM rate limit; "
                            "recoverable at %s",
                            goal_id,
                            round_number,
                            recoverable_at.isoformat(),
                        )
                        break
                finally:
                    watchdog_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await watchdog_task

                # v57 G2：看门狗已触发 → 停止派发剩余任务（部分进展保留）。
                if watchdog_state.get("cut"):
                    budget_cut = str(watchdog_state["cut"])
                    break

            # Phase 2：部分失败也保留首个任务错误 —— 同因熔断/审计需要证据。
            if error_message is None:
                error_message = self._first_task_error(execution_results)

            # M0.7 真实 token 消耗：UsageTracker delta（替代 tasks_executed * 1000 启发式）
            tokens_after = tracker.session_usage_since(
                usage_session_id, since_ms
            )
            tokens_used = max(0, tokens_after - tokens_before)

            checkpoints_verified = sum(1 for c in goal.checkpoints if c.verified)

            logger.info(
                f"Goal {goal_id} round {round_number} complete: "
                f"{tasks_succeeded}/{tasks_executed} tasks succeeded"
            )

            # B3: ledger finish — 记录本轮成功终态
            from backend.services.goal_ledger_bridge import bridge_finish_round
            _seconds = (utc_now() - started_at).total_seconds()
            bridge_finish_round(
                ledger_run_id, error=None,
                tokens_used=tokens_used, seconds_used=_seconds,
            )

            # G6 指纹只取"状态 + 输出"并排序：剔除每轮唯一的 task_id，
            # 否则指纹必然每轮都变，"重复相同输出"永远测不出来。
            reply_fingerprint = self._reply_fingerprint(execution_results)
            tool_activity = any(
                item.get("status") == "succeeded"
                and str(item.get("output") or "").strip()
                for item in execution_results
            )

            return ExecutionRound(
                round_number=round_number,
                started_at=started_at,
                completed_at=utc_now(),
                tasks_executed=tasks_executed,
                tasks_succeeded=tasks_succeeded,
                tasks_failed=tasks_failed,
                tokens_used=tokens_used,
                checkpoints_verified=checkpoints_verified,
                degradation_level=goal.degradation_level,
                error_message=error_message,
                llm_review=plan.reasoning[:500] if plan.reasoning else None,
                reply_fingerprint=reply_fingerprint,
                tool_activity=tool_activity,
                usage_limited=usage_limited,
                budget_cut=budget_cut,
            )

        except asyncio.CancelledError:
            # 被 pause/block/disarm/cancel 主动取消：给本轮 ledger 收口后
            # 继续向上传播（由 _execute_loop / task 取消链处理）。
            from backend.services.goal_ledger_bridge import bridge_finish_round
            _seconds = (utc_now() - started_at).total_seconds()
            bridge_finish_round(
                ledger_run_id, error="cancelled",
                tokens_used=tokens_used, seconds_used=_seconds,
            )
            raise

        except Exception as e:
            logger.error(f"Goal {goal_id} round {round_number} failed: {e}")
            # G12：Planner/整轮级限流同样按可恢复收口（不落入普通失败熔断）。
            if isinstance(e, LLMError) and e.type is LLMErrorType.RATE_LIMITED:
                usage_limited = {
                    "recoverable_at": (
                        utc_now()
                        + timedelta(seconds=self._usage_recovery_seconds(e))
                    ).isoformat(),
                }
            # B3: ledger fail — 记录本轮失败终态
            from backend.services.goal_ledger_bridge import bridge_finish_round
            _seconds = (utc_now() - started_at).total_seconds()
            bridge_finish_round(
                ledger_run_id, error=str(e),
                tokens_used=tokens_used, seconds_used=_seconds,
            )
            return ExecutionRound(
                round_number=round_number,
                started_at=started_at,
                completed_at=utc_now(),
                tasks_executed=tasks_executed,
                tasks_succeeded=tasks_succeeded,
                tasks_failed=tasks_failed + 1,
                tokens_used=tokens_used,
                degradation_level=goal.degradation_level,
                error_message=str(e),
                tool_activity=False,
                usage_limited=usage_limited,
            )

    async def run_single_round(self, goal_id: str) -> str:  # noqa: PLR0911
        """续跑驱动调用的单轮执行（TEC M1）。

        与 ``_execute_loop`` 的区别：只跑一轮即返回，由 ``GoalContinuationDriver``
        在每次会话空闲结算时驱动下一轮。轮与轮之间目标 status 回落 PAUSED，
        避免 ``task_recovery`` 把长驻 RUNNING 误判为僵尸进程而回收。

        返回：
          completed —— 本轮后判定完成（已写终态 + 通知）
          continued —— 本轮有进展但未完成（状态回落 paused，可继续）
          blocked   —— 本轮毫无推进（完成度未涨且无任务成功），或连续同因
                       失败 / 连续质量门禁失败达阈值（已写 BLOCKED），
                       交由驱动结束本会话连跑
          paused    —— 预算耗尽，需人工上调预算后 resume
          deferred  —— 当前不在时间窗内（本轮未执行）
          waiting   —— G9 等待屏障未满足（本轮未执行；等待不消耗轮预算）
          skipped   —— 不可续跑（不存在 / 终态 / 已被其它执行者认领）
          failed    —— 执行异常（已写终态 + 通知）
        """
        goal = self.goal_repo.get(goal_id)
        if goal is None:
            return "skipped"
        if goal.status in (
            GoalStatus.COMPLETED,
            GoalStatus.FAILED,
            GoalStatus.CANCELLED,
            GoalStatus.BLOCKED,
            GoalStatus.DISARMED,
            GoalStatus.AWAITING_ACCEPTANCE,
        ):
            return "skipped"

        # v57 G5：定义漂移护栏 —— 与长轮同一口径（阻塞等用户确认）。
        drift_detail = self._definition_drift_detail(goal)
        if drift_detail is not None:
            self._apply_auto_block(
                goal, GoalReasonCode.DEFINITION_DRIFT, drift_detail
            )
            logger.warning(
                "Goal %s auto-blocked: %s", goal_id, drift_detail
            )
            return "blocked"

        # G9：等待相位 —— 屏障未满足直接返回 "waiting"（不认领、不耗轮）；
        # 满足后唤醒为 PENDING 再走正常单轮流程。
        if goal.status is GoalStatus.WAITING:
            # G16：等待对象仍活跃则续期，硬到期从最后一次活动起算。
            self._renew_wait_if_active(goal)
            if not self._wait_barrier_met(goal):
                logger.info(
                    "Goal %s: continuation parked (waiting on barrier)",
                    goal_id,
                )
                return "waiting"
            goal = await self.resolve_wait(
                goal_id, reason="等待屏障满足"
            ) or goal

        if not self.time_window_mgr.should_execute_now(goal):
            logger.info("Goal %s: continuation deferred (outside time window)", goal_id)
            return "deferred"

        # v56 A1：续跑路径同样在轮次边界复核动态条件（此前只有长轮路径
        # 复核，续跑驱动的 conditional 目标会绕过 idle/resource 检查）。
        if not await self._conditions_allow_continuation(goal):
            goal.status = GoalStatus.PENDING
            goal.status_reason = {
                "code": GoalReasonCode.CONDITION_UNMET,
                "detail": "执行条件未满足，等待下一轮调度",
            }
            self.goal_repo.update(goal)
            logger.info(
                "Goal %s: continuation deferred (conditions not satisfied)",
                goal_id,
            )
            return "deferred"

        if not await self._should_continue(goal):
            reason = self._budget_stop_reason(goal) or {
                "code": GoalReasonCode.ROUND_LIMIT,
                "detail": "达到执行预算上限",
            }
            goal.status = GoalStatus.PAUSED
            goal.status_reason = reason
            goal.last_error = "达到执行预算上限，续跑已暂停"
            self.goal_repo.update(goal)
            push_goal_notification(goal)
            return "paused"

        # goal 级单飞认领：与手动 _execute_loop 互斥
        claimed = self.goal_repo.try_claim(goal_id)
        if claimed is None:
            logger.info("Goal %s: continuation skipped (already claimed)", goal_id)
            return "skipped"

        try:
            goal = claimed
            goal.status = GoalStatus.RUNNING
            goal.boot_id = GOAL_BOOT_ID
            self.goal_repo.update(goal)
            revision_before = int(goal.revision)

            round_id = self._begin_round(
                goal_id, goal.current_round + 1, utc_now()
            )
            try:
                round_result = await self.execute_round(goal_id)
            except BaseException as exc:
                self._fail_round(round_id, repr(exc))
                raise
            self.goal_repo.heartbeat_lease(goal_id)

            goal = self.goal_repo.get(goal_id) or goal
            if int(goal.revision) != revision_before:
                self._finish_round(round_id, round_result)
                logger.warning(
                    "Goal %s: continuation round discarded (revision changed)",
                    goal_id,
                )
                return "continued"

            goal.rounds.append(round_result)
            goal.current_round += 1
            goal.total_tokens_used += round_result.tokens_used

            # G12：LLM 配额/限流 —— 本轮收口 USAGE_LIMITED，到期后由调度器
            # 回 PENDING；驱动据此结束本会话连跑（不按普通失败处理）。
            if round_result.usage_limited:
                self._finish_round(round_id, round_result)
                applied = self._apply_usage_limited(
                    goal, round_result, revision_before
                )
                return "usage_limited" if applied else "continued"

            if goal.budget.stop_on_failure and round_result.tasks_failed > 0:
                self._finish_round(round_id, round_result)
                applied = self._apply_auto_block(
                    goal,
                    GoalReasonCode.STOP_ON_FAILURE,
                    f"stop_on_failure：本轮 {round_result.tasks_failed} 个子任务失败",
                    expected_revision=revision_before,
                )
                return "blocked" if applied else "continued"

            previous_percentage = goal.completion_percentage
            checkpoint_report = await self.checkpoint_mgr.verify_all(goal.checkpoints)
            goal.completion_percentage = checkpoint_report.progress_percentage
            # G13：完成度变化即刷新活跃时间（提醒扫描按此判定长期不动）。
            if goal.completion_percentage != previous_percentage:
                goal.progress_updated_at = utc_now()
            # G7：失败检查点集合的确定性缺口指纹（与长轮同一口径）。
            round_result.gap_fingerprint = self._checkpoint_gap_fingerprint(
                checkpoint_report
            )

            # G8：确定性质量门禁 —— LLM 审查 / 审计之前；失败跳过审查，
            # 输出作为下一轮反馈；连续失败达 max_attempts 自动 BLOCKED。
            gate_failure = await self._evaluate_quality_gates(
                goal, round_result
            )
            if gate_failure is not None:
                self._finish_round(round_id, round_result)
                if gate_failure["attempt"] >= gate_failure["max_attempts"]:
                    detail = (
                        f"质量门禁连续 {gate_failure['attempt']} 轮失败："
                        f"{gate_failure['command']}"
                    )
                    applied = self._apply_auto_block(
                        goal,
                        GoalReasonCode.GATE_FAILED,
                        detail,
                        expected_revision=revision_before,
                    )
                    logger.warning("Goal %s auto-blocked: %s", goal_id, detail)
                    return "blocked" if applied else "continued"
                goal.status = GoalStatus.PAUSED
                if not self._save_goal_cas(goal, revision_before):
                    logger.warning(
                        "Goal %s: gate failure save discarded "
                        "(revision changed)",
                        goal_id,
                    )
                return "continued"

            if await self._review_completion(goal, checkpoint_report):
                self._finish_round(round_id, round_result)
                outcome = await self._complete_or_await_acceptance(
                    goal, goal_id, revision_before, checkpoint_report
                )
                if outcome == "discarded":
                    return "continued"
                logger.info(
                    "Goal %s %s (continuation) at round %d",
                    goal_id, outcome, goal.current_round,
                )
                return "completed"

            # Phase 2：审计轮独立复核（只记录，不改判定）
            await self._audit_round(
                goal, checkpoint_report, goal.current_round
            )
            self._finish_round(round_id, round_result)

            # Phase 2：同因熔断 —— 连续 N 轮同一错误原因，提前收口为 BLOCKED，
            # 不再等续跑驱动累计 no-progress 轮次。
            cause_streak = self._repeated_error_streak(goal.rounds)
            if cause_streak >= SAME_CAUSE_BLOCK_THRESHOLD:
                detail = (
                    f"连续 {cause_streak} 轮同一错误原因："
                    f"{self._error_signature(goal.rounds[-1])[:120]}"
                )
                applied = self._apply_auto_block(
                    goal,
                    GoalReasonCode.SAME_ERROR,
                    detail,
                    expected_revision=revision_before,
                )
                logger.warning("Goal %s auto-blocked: %s", goal_id, detail)
                return "blocked" if applied else "continued"

            # G6/G7 熔断：重复回复 / 无工具动作 / 同一缺口 / verifier 失效。
            # 与长轮 _execute_loop 共用同一判据，避免两条路径口径漂移。
            breaker = self._round_breaker_reason(goal, checkpoint_report)
            if breaker is not None:
                code, detail = breaker
                applied = self._apply_auto_block(
                    goal,
                    code,
                    detail,
                    expected_revision=revision_before,
                )
                logger.warning("Goal %s auto-blocked: %s", goal_id, detail)
                return "blocked" if applied else "continued"

            goal.status = GoalStatus.PAUSED
            if not self._save_goal_cas(goal, revision_before):
                logger.warning(
                    "Goal %s: continuation round save discarded (revision changed)",
                    goal_id,
                )
                return "continued"

            if _round_made_no_progress(previous_percentage, checkpoint_report, round_result):
                # G16：会话仍有活跃后台作业 → 自动 WAIT（不计无进展熔断）。
                auto_wait = self._maybe_auto_wait(goal, int(goal.revision))
                if auto_wait == "waiting":
                    return "waiting"
                if auto_wait == "discarded":
                    return "continued"
                logger.info(
                    "Goal %s: round %d made no progress (%.1f%%, %d tasks succeeded)",
                    goal_id, goal.current_round,
                    checkpoint_report.progress_percentage, round_result.tasks_succeeded,
                )
                return "blocked"

            return "continued"
        except Exception as e:  # noqa: BLE001 — 单轮异常收口为 failed 终态
            logger.error("Goal %s continuation round failed: %s", goal_id, e)
            goal = self.goal_repo.get(goal_id) or goal
            committed = self.goal_repo.try_update_terminal_status(
                goal_id,
                "failed",
                completed_at=utc_now().isoformat(),
                last_error=str(e),
                degradation_level=goal.degradation_level.value,
            )
            if committed:
                goal = self.goal_repo.get(goal_id) or goal
                push_goal_notification(goal)
            return "failed"
        finally:
            self.goal_repo.release_claim(goal_id)

    async def _review_completion(
        self,
        goal: Goal,
        checkpoint_report: CheckpointReport,
    ) -> bool:
        """完成判定 + M2 Verifier 闸门。

        基础逻辑：
        - 检查点全部通过 → 完成
        - 完成度 >= 95% → 完成
        - 否则 → 未完成

        启发式判为完成后，再交给 tool-less verifier 独立审计一次：
        verifier 只能**否决**，不能把未达成的目标抬成完成（防 LLM 幻觉造成提前完成）。
        无可用 LLM 端点或调用失败时 verifier 降级为启发式判定，不阻断流程。
        """
        if checkpoint_report.total == 0:
            # v56 A3：无检查点目标 —— heuristic_complete 0/0 恒 False，此前
            # 这类目标永远无法完成（只能烧到预算/熔断）。改由 verifier 依
            # 目标描述/契约与轮次证据直接判定；拿不到 LLM 判定时保守不完成。
            verdict = await self.verifier.verify(goal, checkpoint_report)
            self._record_verdict(goal, verdict)
            approved = verdict.source == "llm" and verdict.is_complete
            if approved and await self._evidence_allows_completion(goal):
                logger.info(
                    "Goal %s: no checkpoints, verifier approved completion",
                    goal.id,
                )
                return True
            return False

        if not heuristic_complete(checkpoint_report):
            return False

        verdict = await self.verifier.verify(goal, checkpoint_report)
        self._record_verdict(goal, verdict)

        if verdict.vetoes():
            logger.info(
                "Goal %s: verifier vetoed completion (confidence %.2f): %s",
                goal.id, verdict.confidence, verdict.reasoning,
            )
            return False

        if not await self._evidence_allows_completion(goal):
            return False

        logger.info("Goal %s: checkpoints satisfied, marking as complete", goal.id)
        return True

    async def _evidence_allows_completion(self, goal: Goal) -> bool:
        """G20：完成前外部证据闸门 —— 契约 evidence 硬失败则不判完成。

        评估结果写入本轮 ``evidence_results``；硬失败时本轮 ``next_action``
        指向缺失证据并把失败项指纹写进 ``gap_fingerprint``（缺失时补位，
        复用 P1 的重复缺口熔断通道）。无 evidence 声明 / 全过 / 仅
        advisory → True。评估器自身永不抛错（fail-closed 在结果里体现）。
        """
        contract = goal.contract
        evidence_text = (
            (contract.evidence or "").strip() if contract is not None else ""
        )
        if not evidence_text:
            return True
        results = await evaluate_evidence(
            evidence_text, cwd=self._default_gate_cwd(goal)
        )
        result_dicts = [result_.to_dict() for result_ in results]
        failures = hard_failures(result_dicts)
        if goal.rounds:
            last_round = goal.rounds[-1]
            last_round.evidence_results = result_dicts
            if failures:
                missing = ", ".join(
                    str(item.get("requirement") or "") for item in failures
                )
                last_round.next_action = f"补齐外部证据：{missing[:300]}"
                fingerprint = failed_evidence_fingerprint(result_dicts)
                if fingerprint and not last_round.gap_fingerprint:
                    last_round.gap_fingerprint = fingerprint
        if failures:
            logger.info(
                "Goal %s: evidence gate not satisfied (%d failed): %s",
                goal.id,
                len(failures),
                "; ".join(
                    str(item.get("requirement") or "") for item in failures
                )[:200],
            )
            return False
        return True

    def _record_verdict(self, goal: Goal, verdict: VerifierVerdict) -> None:
        """把 verifier 的审计理由与生命周期写进本轮记录（G7）。"""
        if not goal.rounds:
            return
        last_round = goal.rounds[-1]
        last_round.verifier_source = verdict.source
        last_round.verifier_confidence = verdict.confidence
        last_round.verifier_verdict = (
            "complete" if verdict.is_complete else "not_met"
        )
        last_round.next_action = self._verifier_next_action(verdict)
        gap_fingerprint = self._verifier_gap_fingerprint(verdict)
        if gap_fingerprint and not last_round.gap_fingerprint:
            # 检查点缺口指纹优先（确定性来源）；verifier 缺口只在"检查点全过
            # 但 verifier 否决"时补位，不覆盖更确定的检查点指纹。
            last_round.gap_fingerprint = gap_fingerprint
        detail = verdict.reasoning or "（无理由）"
        if verdict.blocked_checks:
            detail = f"{detail}｜受阻检查点：{', '.join(verdict.blocked_checks)}"
        if gap_fingerprint:
            detail = f"{detail}｜[verifier-gap:{gap_fingerprint}]"
        last_round.llm_review = (
            f"[verifier/{verdict.source}] {detail}"
        )

    @staticmethod
    def _mark_verifier_failed(goal: Goal) -> None:
        """审计 verifier 调用失败：本轮留下 failed 标记，供 fail-closed 计数。"""
        if not goal.rounds:
            return
        last_round = goal.rounds[-1]
        last_round.verifier_source = "failed"
        last_round.verifier_verdict = "failed"
        last_round.next_action = None

    @staticmethod
    def _verifier_next_action(verdict: VerifierVerdict) -> Optional[str]:
        """verifier 给出的下一步动作；调用失败时为空（= 无指引，fail-closed 依据）。"""
        if verdict.source == "failed":
            return None
        if verdict.is_complete:
            return "确认完成"
        if verdict.blocked_checks:
            return "补充证据：" + ", ".join(sorted(verdict.blocked_checks))
        return "调整计划后重试"

    @staticmethod
    def _failing_checkpoint_ids(report: CheckpointReport) -> List[str]:
        """本轮未通过的检查点 id（升序）。"""
        return sorted(
            str(result.checkpoint_id)
            for result in report.results
            if not result.passed
        )

    @classmethod
    def _checkpoint_gap_fingerprint(cls, report: CheckpointReport) -> Optional[str]:
        """失败检查点集合的确定性指纹（G7 缺口来源，不依赖 LLM）。"""
        ids = cls._failing_checkpoint_ids(report)
        if not ids:
            return None
        return hashlib.sha1("|".join(ids).encode("utf-8")).hexdigest()[:12]

    @staticmethod
    def _verifier_gap_fingerprint(
        verdict: VerifierVerdict,
    ) -> Optional[str]:
        if verdict.is_complete or not verdict.blocked_checks:
            return None
        key = "|".join(sorted(verdict.blocked_checks))
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]

    @staticmethod
    def _repeated_verifier_gap_streak(rounds: List[ExecutionRound]) -> int:
        streak = 0
        tail: Optional[str] = None
        for record in reversed(rounds):
            fingerprint = record.gap_fingerprint
            if not fingerprint:
                break
            if tail is None:
                tail = fingerprint
                streak = 1
            elif fingerprint == tail:
                streak += 1
            else:
                break
        return streak

    @staticmethod
    def _verifier_failure_streak(rounds: List[ExecutionRound]) -> int:
        """尾部连续"审计 verifier 调用失败"的轮数。

        没跑 verifier 的轮次（source 为空）不打断连续性；一旦出现一次
        非 failed 的判定（llm/heuristic/parse-failed）即中断。
        """
        streak = 0
        for record in reversed(rounds):
            source = record.verifier_source
            if not source:
                continue
            if source != "failed":
                break
            streak += 1
        return streak

    @staticmethod
    def _verifier_parse_failure_streak(rounds: List[ExecutionRound]) -> int:
        """v57：尾部连续「verifier 响应解析失败（parse-failed）」的轮数。

        与调用失败（``failed``）分开计数：没跑 verifier 的轮次跳过，
        其它来源（llm/heuristic/failed）打断连续性。
        """
        streak = 0
        for record in reversed(rounds):
            source = record.verifier_source
            if not source:
                continue
            if source != "parse-failed":
                break
            streak += 1
        return streak

    @staticmethod
    def _consecutive_not_met_streak(rounds: List[ExecutionRound]) -> int:
        """v57：尾部连续「复核判定 not_met」的轮数（不论缺口是否相同）。

        没跑 verifier 的轮次（verdict 为空）不打断；调用失败 / 解析失败轮
        有各自的独立熔断计数，不参与也不打断本计数。
        """
        streak = 0
        for record in reversed(rounds):
            verdict = record.verifier_verdict
            if not verdict:
                continue
            if record.verifier_source in ("failed", "parse-failed"):
                continue
            if verdict != "not_met":
                break
            streak += 1
        return streak

    def _round_breaker_reason(
        self,
        goal: Goal,
        checkpoint_report: CheckpointReport,
    ) -> Optional[Tuple[str, str]]:
        """G6/G7 熔断判据（长轮与续跑共用）。

        返回 ``(reason_code, detail)``；无需阻塞时返回 None。判定顺序按
        "信号强度"排列：先判重复输出/无工具动作，再判同一缺口，最后判
        verifier 连续失效（fail-closed）。
        """
        reply_streak = self._reply_fingerprint_streak(goal.rounds)
        tool_streak = self._no_tool_streak(goal.rounds)
        if (
            reply_streak >= NO_PROGRESS_BLOCK_THRESHOLD
            or tool_streak >= NO_PROGRESS_BLOCK_THRESHOLD
        ):
            if reply_streak >= tool_streak:
                detail = f"连续 {reply_streak} 轮重复相同输出，已自动阻塞"
            else:
                detail = f"连续 {tool_streak} 轮没有任何工具动作，已自动阻塞"
            return GoalReasonCode.NO_PROGRESS, detail

        gap_streak = self._repeated_verifier_gap_streak(goal.rounds)
        if gap_streak >= REPEATED_VERIFIER_GAP_THRESHOLD:
            failed_ids = self._failing_checkpoint_ids(checkpoint_report)
            scope = ", ".join(failed_ids) if failed_ids else "verifier 判定的受阻检查点"
            detail = (
                f"连续 {gap_streak} 轮出现同一缺口（{scope}），"
                "已自动阻塞（请调整目标或补充证据）"
            )
            return GoalReasonCode.VERIFIER_IMPOSSIBLE, detail

        # v57：连续 not_met 熔断（不论缺口是否相同；5 轮）。
        not_met_streak = self._consecutive_not_met_streak(goal.rounds)
        if not_met_streak >= CONSECUTIVE_NOT_MET_THRESHOLD:
            detail = (
                f"连续 {not_met_streak} 轮复核判定未达成（not_met），"
                "已自动阻塞（请调整目标或补充证据）"
            )
            return GoalReasonCode.VERIFIER_IMPOSSIBLE, detail

        # v57：verifier 响应解析失败熔断（与调用失败分开计数；3 轮）。
        parse_streak = self._verifier_parse_failure_streak(goal.rounds)
        if parse_streak >= VERIFIER_PARSE_FAILURE_THRESHOLD:
            detail = (
                f"连续 {parse_streak} 次 verifier 响应解析失败，"
                "已自动阻塞（请检查模型端点/响应格式）"
            )
            return GoalReasonCode.VERIFIER_IMPOSSIBLE, detail

        fail_streak = self._verifier_failure_streak(goal.rounds)
        if fail_streak >= AUDIT_VERIFIER_FAILURE_THRESHOLD:
            detail = (
                f"连续 {fail_streak} 次审计 verifier 调用失败且无 next_action，"
                "已按 fail-closed 停止（请检查模型端点配置）"
            )
            return GoalReasonCode.VERIFIER_IMPOSSIBLE, detail
        return None

    @staticmethod
    def _reply_fingerprint(
        execution_results: List[Dict[str, Any]],
    ) -> Optional[str]:
        """G6：本轮结果指纹（只看状态 + 输出，剔除每轮唯一的 task_id）。

        task_id 每轮都变，若参与指纹则指纹必然每轮不同，"重复相同输出"
        这一信号就永远测不出来。空结果返回 None（不参与连续计数）。
        """
        if not execution_results:
            return None
        source = "|".join(
            sorted(
                f"{item.get('status')}:"
                f"{item.get('output') or item.get('error') or ''}"
                for item in execution_results
            )
        )
        return hashlib.sha1(source.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _reply_fingerprint_streak(rounds: List[ExecutionRound]) -> int:
        streak = 0
        tail: Optional[str] = None
        for record in reversed(rounds):
            if not record.reply_fingerprint:
                break
            if tail is None:
                tail = record.reply_fingerprint
                streak = 1
            elif record.reply_fingerprint == tail:
                streak += 1
            else:
                break
        return streak

    @staticmethod
    def _no_tool_streak(rounds: List[ExecutionRound]) -> int:
        streak = 0
        for record in reversed(rounds):
            if record.tool_activity:
                break
            streak += 1
        return streak

    async def review_completion_with_llm(
        self,
        goal: Goal,
        checkpoint_report: CheckpointReport,
        llm_config: Optional[object] = None,
    ) -> dict:
        """
        使用 LLM 审查目标完成度

        返回:
            {
                "is_complete": bool,
                "confidence": float (0-1),
                "reasoning": str,
                "suggestions": List[str],
            }
        """
        if llm_config is None:
            # 回退到基础版
            is_complete = await self._review_completion(goal, checkpoint_report)
            return {
                "is_complete": is_complete,
                "confidence": checkpoint_report.progress_percentage / 100.0,
                "reasoning": f"基础判断：{checkpoint_report.passed}/{checkpoint_report.total} 检查点通过",
                "suggestions": [],
            }

        # 构建审查 prompt
        failed_checkpoints = [
            r for r in checkpoint_report.results if not r.passed
        ]

        prompt = f"""## 目标审查

### 目标信息
- 名称: {goal.name}
- 描述: {goal.description}
- 当前轮次: {goal.current_round}
- 完成度: {checkpoint_report.progress_percentage:.1f}%

### 检查点验证结果
- 总计: {checkpoint_report.total}
- 通过: {checkpoint_report.passed}
- 失败: {checkpoint_report.failed}

### 失败检查点详情
"""
        for r in failed_checkpoints[:10]:  # 最多列出 10 个
            prompt += f"- {r.checkpoint_id}: {r.actual_value} (期望: {r.expected_value})\n"
            if r.error_message:
                prompt += f"  错误: {r.error_message}\n"

        prompt += """
### 历史轮次摘要
"""
        for r in goal.rounds[-3:]:  # 最近 3 轮
            prompt += (
                f"- 轮次 {r.round_number}: {r.tasks_succeeded}/{r.tasks_executed} 任务成功"
            )
            if r.error_message:
                prompt += f" (错误: {r.error_message})"
            prompt += "\n"

        prompt += """
请判断目标是否已完成，并给出建议。返回 JSON 格式:
```json
{
  "is_complete": true/false,
  "confidence": 0.0-1.0,
  "reasoning": "判断理由",
  "suggestions": ["建议1", "建议2"]
}
```
"""

        try:
            llm_client = llm_config.create_client()
            response = await llm_client.chat_completion(
                model=llm_config.model,
                messages=[
                    {
                        "role": "system",
                        "content": "你是一个任务完成度审查专家。根据检查点验证结果和历史执行情况判断目标是否已完成。只返回 JSON。",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
                max_tokens=1000,
            )

            content = response.choices[0].message.content
            if not content:
                return {
                    "is_complete": await self._review_completion(goal, checkpoint_report),
                    "confidence": 0.5,
                    "reasoning": "LLM 返回空内容，回退到基础判断",
                    "suggestions": [],
                }

            # 解析 JSON
            import json
            import re

            json_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?\s*```", content, re.DOTALL)
            if json_match:
                content = json_match.group(1)

            array_match = re.search(r"\{.*\}", content, re.DOTALL)
            if array_match:
                content = array_match.group(0)

            result = json.loads(content)

            return {
                "is_complete": result.get("is_complete", False),
                "confidence": result.get("confidence", 0.5),
                "reasoning": result.get("reasoning", ""),
                "suggestions": result.get("suggestions", []),
            }

        except Exception as e:
            logger.error(f"review_completion_with_llm failed: {e}")
            is_complete = await self._review_completion(goal, checkpoint_report)
            return {
                "is_complete": is_complete,
                "confidence": checkpoint_report.progress_percentage / 100.0,
                "reasoning": f"LLM 审查失败 ({e})，回退到基础判断",
                "suggestions": [],
            }

    async def _apply_degradation(self, goal: Goal, error: Exception) -> None:
        """
        智能降级处理

        策略：
        1. 第一次失败 -> 降级模型（Phase 3 实现）
        2. 第二次失败 -> 简化任务（Phase 3 实现）
        3. 第三次失败 -> 停止
        """
        # 统计连续失败次数
        consecutive_failures = 0
        for round_result in reversed(goal.rounds):
            if round_result.error_message:
                consecutive_failures += 1
            else:
                break

        logger.info(
            f"Goal {goal.id}: {consecutive_failures} consecutive failures, "
            "applying degradation"
        )

        if consecutive_failures == 1:
            # 第一次失败：降级模型（预留）
            goal.degradation_level = DegradationLevel.MODEL_DOWNGRADE
            logger.info("Degradation: model downgrade")

        elif consecutive_failures == 2:
            # 第二次失败：简化任务（预留）
            goal.degradation_level = DegradationLevel.TASK_SIMPLIFY
            logger.info("Degradation: task simplify")

        else:
            # 第三次失败：停止。设置终态（内存态），通知由 _execute_loop
            # 的终态不可逆写入统一发出，避免重复推送。
            goal.degradation_level = DegradationLevel.STOPPED
            goal.status = GoalStatus.FAILED
            goal.completed_at = utc_now()
            logger.warning(
                "Goal %s: %d consecutive failures, stopping",
                goal.id, consecutive_failures,
            )

    # ─── 辅助方法 ──────────────────────────────────────────────────

    async def get_execution_report(self, goal_id: str) -> Dict[str, Any]:
        """生成执行报告"""
        goal = self.goal_repo.get(goal_id)
        if not goal:
            raise ValueError(f"Goal not found: {goal_id}")

        total_rounds = len(goal.rounds)
        total_tasks = sum(r.tasks_executed for r in goal.rounds)
        total_succeeded = sum(r.tasks_succeeded for r in goal.rounds)
        total_failed = sum(r.tasks_failed for r in goal.rounds)
        total_tokens = goal.total_tokens_used

        # v56：与预算口径对齐 —— 活跃执行时长（已完成轮次耗时之和），
        # 不再用 started_at→completed_at 的墙钟（跨夜等待会被算进去）。
        duration_hours = self._active_seconds(goal) / 3600

        return {
            "goal_id": goal.id,
            "goal_name": goal.name,
            "status": goal.status.value,
            "total_rounds": total_rounds,
            "total_tasks": total_tasks,
            "tasks_succeeded": total_succeeded,
            "tasks_failed": total_failed,
            "total_tokens_used": total_tokens,
            "completion_percentage": goal.completion_percentage,
            "duration_hours": duration_hours,
            "degradation_level": goal.degradation_level.value,
            "last_error": goal.last_error,
            "rounds": [r.to_dict() for r in goal.rounds],
        }
