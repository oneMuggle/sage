"""
闲时自主目标执行系统 — 数据持久化层

GoalRepository: 目标的 CRUD 操作
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import List, Optional

from backend.data.database import get_database
from backend.domain.autonomous_goals import (
    Checkpoint,
    DegradationLevel,
    ExecutionBudget,
    ExecutionRound,
    Goal,
    GoalContract,
    GoalStatus,
    TimeWindow,
)
from backend.domain.execution_conditions import ExecutionCondition, TriggerMode
from backend.utils.timezones import ensure_utc, utc_now

logger = logging.getLogger(__name__)


class GoalRepository:
    """SQLite-backed autonomous_goals CRUD"""

    def __init__(self) -> None:
        self.db = get_database()

    def create(self, goal: Goal) -> Goal:
        """创建新目标"""
        conn = self.db.get_connection()
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                INSERT INTO autonomous_goals (
                    id, name, description, status, session_id,
                    time_window, budget, checkpoints, rounds,
                    current_round, created_at, started_at, completed_at,
                    total_tokens_used, completion_percentage,
                    degradation_level, last_error,
                    trigger_mode, execution_conditions, block_reason,
                    revision, boot_id, status_reason,
                    quality_gates, wait_on,
                    recoverable_at, progress_updated_at, progress_reminded_at,
                    fresh_context,
                    contract, require_acceptance, delivery_summary,
                    acceptance_feedback, approved_digest
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    goal.id,
                    goal.name,
                    goal.description,
                    goal.status.value,
                    goal.session_id,
                    json.dumps(goal.time_window.to_dict()),
                    json.dumps(goal.budget.to_dict()),
                    json.dumps([c.to_dict() for c in goal.checkpoints]),
                    json.dumps([r.to_dict() for r in goal.rounds]),
                    goal.current_round,
                    goal.created_at.isoformat(),
                    goal.started_at.isoformat() if goal.started_at else None,
                    goal.completed_at.isoformat() if goal.completed_at else None,
                    goal.total_tokens_used,
                    goal.completion_percentage,
                    goal.degradation_level.value,
                    goal.last_error,
                    goal.trigger_mode.value,
                    json.dumps(
                        [c.to_dict() for c in goal.execution_conditions],
                        ensure_ascii=False,
                    ),
                    (
                        json.dumps(goal.block_reason, ensure_ascii=False)
                        if goal.block_reason is not None
                        else None
                    ),
                    int(goal.revision),
                    goal.boot_id,
                    (
                        json.dumps(goal.status_reason, ensure_ascii=False)
                        if goal.status_reason is not None
                        else None
                    ),
                    json.dumps(goal.quality_gates, ensure_ascii=False),
                    (
                        json.dumps(goal.wait_on, ensure_ascii=False)
                        if goal.wait_on is not None
                        else None
                    ),
                    goal.recoverable_at.isoformat() if goal.recoverable_at else None,
                    (
                        goal.progress_updated_at.isoformat()
                        if goal.progress_updated_at
                        else None
                    ),
                    (
                        goal.progress_reminded_at.isoformat()
                        if goal.progress_reminded_at
                        else None
                    ),
                    1 if goal.fresh_context else 0,
                    (
                        json.dumps(goal.contract.to_dict(), ensure_ascii=False)
                        if goal.contract is not None
                        else None
                    ),
                    1 if goal.require_acceptance else 0,
                    goal.delivery_summary,
                    goal.acceptance_feedback,
                    goal.approved_digest,
                ),
            )
            conn.commit()
            logger.info(f"Created goal: {goal.id}")
            return goal
        except sqlite3.IntegrityError as e:
            logger.error(f"Failed to create goal {goal.id}: {e}")
            raise

    def get(self, goal_id: str) -> Optional[Goal]:
        """获取目标详情"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM autonomous_goals WHERE id = ?", (goal_id,))
        row = cursor.fetchone()
        return self._row_to_goal(row) if row else None

    def list_all(
        self,
        status: Optional[GoalStatus] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Goal]:
        """获取目标列表"""
        conn = self.db.get_connection()
        cursor = conn.cursor()

        if status:
            cursor.execute(
                """
                SELECT * FROM autonomous_goals
                WHERE status = ?
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (status.value, limit, offset),
            )
        else:
            cursor.execute(
                """
                SELECT * FROM autonomous_goals
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            )

        return [self._row_to_goal(row) for row in cursor.fetchall()]

    def count(self, status: Optional[GoalStatus] = None) -> int:
        """v56：目标总数（分页 total 用真实 COUNT，不再拿 limit 截断的列表长度）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        if status:
            cursor.execute(
                "SELECT COUNT(*) AS n FROM autonomous_goals WHERE status = ?",
                (status.value,),
            )
        else:
            cursor.execute("SELECT COUNT(*) AS n FROM autonomous_goals")
        row = cursor.fetchone()
        return int(row["n"]) if row is not None else 0

    def update(self, goal: Goal) -> Goal:
        """更新目标"""
        conn = self.db.get_connection()
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                UPDATE autonomous_goals
                SET
                    name = ?,
                    description = ?,
                    status = ?,
                    session_id = ?,
                    time_window = ?,
                    budget = ?,
                    checkpoints = ?,
                    rounds = ?,
                    current_round = ?,
                    started_at = ?,
                    completed_at = ?,
                    total_tokens_used = ?,
                    completion_percentage = ?,
                    degradation_level = ?,
                    last_error = ?,
                    trigger_mode = ?,
                    execution_conditions = ?,
                    block_reason = ?,
                    boot_id = ?,
                    status_reason = ?,
                    quality_gates = ?,
                    wait_on = ?,
                    recoverable_at = ?,
                    progress_updated_at = ?,
                    progress_reminded_at = ?,
                    fresh_context = ?,
                    contract = ?,
                    require_acceptance = ?,
                    delivery_summary = ?,
                    acceptance_feedback = ?,
                    approved_digest = ?,
                    revision = revision + 1
                WHERE id = ?
                """,
                (
                    goal.name,
                    goal.description,
                    goal.status.value,
                    goal.session_id,
                    json.dumps(goal.time_window.to_dict()),
                    json.dumps(goal.budget.to_dict()),
                    json.dumps([c.to_dict() for c in goal.checkpoints]),
                    json.dumps([r.to_dict() for r in goal.rounds]),
                    goal.current_round,
                    goal.started_at.isoformat() if goal.started_at else None,
                    goal.completed_at.isoformat() if goal.completed_at else None,
                    goal.total_tokens_used,
                    goal.completion_percentage,
                    goal.degradation_level.value,
                    goal.last_error,
                    goal.trigger_mode.value,
                    json.dumps(
                        [c.to_dict() for c in goal.execution_conditions],
                        ensure_ascii=False,
                    ),
                    (
                        json.dumps(goal.block_reason, ensure_ascii=False)
                        if goal.block_reason is not None
                        else None
                    ),
                    goal.boot_id,
                    (
                        json.dumps(goal.status_reason, ensure_ascii=False)
                        if goal.status_reason is not None
                        else None
                    ),
                    json.dumps(goal.quality_gates, ensure_ascii=False),
                    (
                        json.dumps(goal.wait_on, ensure_ascii=False)
                        if goal.wait_on is not None
                        else None
                    ),
                    goal.recoverable_at.isoformat() if goal.recoverable_at else None,
                    (
                        goal.progress_updated_at.isoformat()
                        if goal.progress_updated_at
                        else None
                    ),
                    (
                        goal.progress_reminded_at.isoformat()
                        if goal.progress_reminded_at
                        else None
                    ),
                    1 if goal.fresh_context else 0,
                    (
                        json.dumps(goal.contract.to_dict(), ensure_ascii=False)
                        if goal.contract is not None
                        else None
                    ),
                    1 if goal.require_acceptance else 0,
                    goal.delivery_summary,
                    goal.acceptance_feedback,
                    goal.approved_digest,
                    goal.id,
                ),
            )
            conn.commit()
            goal.revision = int(goal.revision) + 1
            logger.info(f"Updated goal: {goal.id}")
            return goal
        except Exception as e:
            logger.error(f"Failed to update goal {goal.id}: {e}")
            raise

    def update_cas(self, goal: Goal, expected_revision: int) -> bool:
        """写回 CAS：仅当 DB revision 仍为 ``expected_revision`` 时更新。

        每次成功写入 revision + 1（与 ``update`` 一致）。返回是否写入。
        轮次结算用本方法，防止用户编辑/暂停后旧轮结果覆盖新状态。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET
                name = ?, description = ?, status = ?, session_id = ?,
                time_window = ?, budget = ?, checkpoints = ?, rounds = ?,
                current_round = ?, started_at = ?, completed_at = ?,
                total_tokens_used = ?, completion_percentage = ?,
                degradation_level = ?, last_error = ?, trigger_mode = ?,
                execution_conditions = ?, block_reason = ?, boot_id = ?,
                status_reason = ?, quality_gates = ?, wait_on = ?,
                recoverable_at = ?, progress_updated_at = ?,
                progress_reminded_at = ?, fresh_context = ?,
                contract = ?, require_acceptance = ?, delivery_summary = ?,
                acceptance_feedback = ?, approved_digest = ?,
                revision = revision + 1
            WHERE id = ? AND revision = ?
            """,
            (
                goal.name,
                goal.description,
                goal.status.value,
                goal.session_id,
                json.dumps(goal.time_window.to_dict()),
                json.dumps(goal.budget.to_dict()),
                json.dumps([c.to_dict() for c in goal.checkpoints]),
                json.dumps([r.to_dict() for r in goal.rounds]),
                goal.current_round,
                goal.started_at.isoformat() if goal.started_at else None,
                goal.completed_at.isoformat() if goal.completed_at else None,
                goal.total_tokens_used,
                goal.completion_percentage,
                goal.degradation_level.value,
                goal.last_error,
                goal.trigger_mode.value,
                json.dumps(
                    [c.to_dict() for c in goal.execution_conditions],
                    ensure_ascii=False,
                ),
                (
                    json.dumps(goal.block_reason, ensure_ascii=False)
                    if goal.block_reason is not None
                    else None
                ),
                goal.boot_id,
                (
                    json.dumps(goal.status_reason, ensure_ascii=False)
                    if goal.status_reason is not None
                    else None
                ),
                json.dumps(goal.quality_gates, ensure_ascii=False),
                (
                    json.dumps(goal.wait_on, ensure_ascii=False)
                    if goal.wait_on is not None
                    else None
                ),
                goal.recoverable_at.isoformat() if goal.recoverable_at else None,
                (
                    goal.progress_updated_at.isoformat()
                    if goal.progress_updated_at
                    else None
                ),
                (
                    goal.progress_reminded_at.isoformat()
                    if goal.progress_reminded_at
                    else None
                ),
                1 if goal.fresh_context else 0,
                (
                    json.dumps(goal.contract.to_dict(), ensure_ascii=False)
                    if goal.contract is not None
                    else None
                ),
                1 if goal.require_acceptance else 0,
                goal.delivery_summary,
                goal.acceptance_feedback,
                goal.approved_digest,
                goal.id,
                int(expected_revision),
            ),
        )
        conn.commit()
        if cursor.rowcount > 0:
            goal.revision = int(goal.revision) + 1
            return True
        return False

    def delete(self, goal_id: str) -> bool:
        """删除目标"""
        conn = self.db.get_connection()
        cursor = conn.cursor()

        try:
            cursor.execute("DELETE FROM autonomous_goals WHERE id = ?", (goal_id,))
            conn.commit()
            deleted = cursor.rowcount > 0
            if deleted:
                logger.info(f"Deleted goal: {goal_id}")
            return deleted
        except Exception as e:
            logger.error(f"Failed to delete goal {goal_id}: {e}")
            raise

    # ─── 认领层（TEC L1）───────────────────────────────────────────────
    # 对标 ZCode `BEGIN IMMEDIATE` + `claim_running 0→1` 单飞认领。
    # 同一 goal 只允许一个进程持有 claim_running=1；并发 start_execution
    # 第二次调用 rowcount=0 → 返回 None。

    def try_claim(
        self,
        goal_id: str,
        lease_seconds: int = 120,
        boot_id: Optional[str] = None,
    ) -> Optional[Goal]:
        """SQL 级单飞认领（CAS: claim_running 0→1）。

        成功返回 Goal（已刷新）；已被其他进程认领或目标不存在则返回 None。
        lease_seconds：lease 有效期，到期后可被 task_recovery 回收。
        """
        from datetime import timedelta

        from backend.utils.timezones import utc_now

        conn = self.db.get_connection()
        now = utc_now()
        expires = now + timedelta(seconds=lease_seconds)
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET claim_running = 1,
                claimed_at = ?,
                lease_expires_at = ?,
                boot_id = COALESCE(?, boot_id)
            WHERE id = ? AND claim_running = 0
            """,
            (now.isoformat(), expires.isoformat(), boot_id, goal_id),
        )
        conn.commit()
        if cursor.rowcount == 0:
            return None
        return self.get(goal_id)

    def claim_and_start(
        self,
        goal_id: str,
        new_status: str = "running",
        started_at: Optional[str] = None,
        lease_seconds: int = 120,
        boot_id: Optional[str] = None,
    ) -> Optional[Goal]:
        """原子性：状态变更 + claim_running 0→1 + 设置 lease（start_execution 专用）。

        WHERE 条件要求 claim_running=0 **且** status IN ('pending','paused')，
        防止并发 start 和已完成目标的竞态。成功返回刷新后的 Goal；失败返回 None。
        """
        from datetime import timedelta

        from backend.utils.timezones import utc_now

        conn = self.db.get_connection()
        now = utc_now()
        expires = now + timedelta(seconds=lease_seconds)
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = ?,
                started_at = COALESCE(?, started_at),
                claim_running = 1,
                claimed_at = ?,
                lease_expires_at = ?,
                boot_id = COALESCE(?, boot_id),
                status_reason = NULL
            WHERE id = ?
              AND claim_running = 0
              AND status IN ('pending', 'paused')
            """,
            (
                new_status,
                started_at,
                now.isoformat(),
                expires.isoformat(),
                boot_id,
                goal_id,
            ),
        )
        conn.commit()
        if cursor.rowcount == 0:
            return None
        return self.get(goal_id)

    def release_claim(self, goal_id: str) -> None:
        """释放认领（执行结束或暂停时调用）。"""
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE autonomous_goals
            SET claim_running = 0, claimed_at = NULL, lease_expires_at = NULL
            WHERE id = ?
            """,
            (goal_id,),
        )
        conn.commit()

    def heartbeat_lease(self, goal_id: str, lease_seconds: int = 120) -> None:
        """续约 lease（执行循环每轮调用）。"""
        from datetime import timedelta

        from backend.utils.timezones import utc_now

        expires = utc_now() + timedelta(seconds=lease_seconds)
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE autonomous_goals
            SET lease_expires_at = ?
            WHERE id = ? AND claim_running = 1
            """,
            (expires.isoformat(), goal_id),
        )
        conn.commit()

    def try_update_terminal_status(
        self,
        goal_id: str,
        new_status: str,
        completed_at: Optional[str] = None,
        last_error: Optional[str] = None,
        degradation_level: Optional[str] = None,
    ) -> bool:
        """终态不可逆写入（D3）。

        仅当当前状态非终态（completed/failed/cancelled）时才写入。
        迟到写回 rowcount=0 → 返回 False，静默丢弃（不抛错）。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = ?,
                completed_at = ?,
                last_error = COALESCE(?, last_error),
                degradation_level = COALESCE(?, degradation_level)
            WHERE id = ?
              AND status NOT IN ('completed', 'failed', 'cancelled')
            """,
            (
                new_status,
                completed_at,
                last_error,
                degradation_level,
                goal_id,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0

    def transition_to_awaiting_acceptance(
        self, goal_id: str, delivery_summary: Optional[str]
    ) -> bool:
        """v56：完成判定满足且 require_acceptance=true 时迁入待验收（非终态）。

        条件写入：仅当仍在执行态且目标要求人工验收。rowcount=0（并发修改/
        不需要验收）返回 False，由调用方按原路径收口。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = 'awaiting_acceptance',
                delivery_summary = ?,
                completed_at = NULL,
                acceptance_feedback = NULL,
                status_reason = NULL,
                revision = revision + 1
            WHERE id = ?
              AND status IN ('running', 'pending', 'paused')
              AND require_acceptance = 1
            """,
            (delivery_summary, goal_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def reset_running_to_paused(
        self,
        goal_id: str,
        error: str = "进程中断，目标已暂停；请检查后手动恢复",
    ) -> bool:
        """崩溃恢复：将 RUNNING 目标回退到 PAUSED（释放 claim）。

        Phase 2：重启后**不自动 arm**——恢复出的目标等待用户显式 resume，
        避免崩溃循环（自动续跑 → 再次崩溃）自我放大。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = 'paused',
                claim_running = 0,
                claimed_at = NULL,
                lease_expires_at = NULL,
                last_error = ?,
                status_reason = ?,
                revision = revision + 1
            WHERE id = ? AND status = 'running'
            """,
            (
                error,
                json.dumps(
                    {"code": "restart", "detail": error}, ensure_ascii=False
                ),
                goal_id,
            ),
        )
        if cursor.rowcount > 0:
            # 本轮被中断：把未完成的轮次账本行收口（G5 恢复粒度）。
            conn.execute(
                """
                UPDATE goal_execution_rounds
                SET completed_at = ?,
                    error_message = COALESCE(error_message, 'process interrupted'),
                    llm_review = COALESCE(llm_review, '')
                WHERE goal_id = ? AND completed_at IS NULL
                """,
                (utc_now().isoformat(), goal_id),
            )
        conn.commit()
        return cursor.rowcount > 0

    def find_waiting_goals(self) -> List[Goal]:
        """返回全部 WAITING 目标（重启恢复扫描用）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            "SELECT * FROM autonomous_goals WHERE status = 'waiting'"
        )
        return [self._row_to_goal(row) for row in cursor.fetchall()]

    def reset_waiting_to_paused(
        self,
        error: str = "进程中断，等待中的目标已暂停；请检查后手动恢复",
    ) -> int:
        """崩溃恢复：将 WAITING 目标回退到 PAUSED（清除等待屏障）。

        WAITING 目标不持有 claim，重启后无法凭 lease 找回，需显式扫描。
        与 RUNNING 恢复一致：**不自动续跑**，等用户显式 resume。
        返回受影响行数。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = 'paused',
                claim_running = 0,
                claimed_at = NULL,
                lease_expires_at = NULL,
                wait_on = NULL,
                last_error = ?,
                status_reason = ?,
                revision = revision + 1
            WHERE status = 'waiting'
            """,
            (
                error,
                json.dumps(
                    {"code": "restart", "detail": error}, ensure_ascii=False
                ),
            ),
        )
        conn.commit()
        return cursor.rowcount

    def mark_blocked(
        self,
        goal_id: str,
        code: str,
        detail: str,
    ) -> bool:
        """把非终态目标标记为 BLOCKED（自动熔断路径，同步接口）。

        与 ``GoalService.block_execution`` 的语义一致，但供同步上下文
        （续跑驱动）调用。终态目标不会被覆盖；已是 BLOCKED 的目标也不会
        被二次覆盖——保留首次熔断的 block_reason（如 same-error），避免
        续跑驱动把更精确的原因降级成 no-progress。
        """
        conn = self.db.get_connection()
        block_reason = json.dumps(
            {"code": code, "detail": detail}, ensure_ascii=False
        )
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = 'blocked',
                claim_running = 0,
                claimed_at = NULL,
                lease_expires_at = NULL,
                block_reason = ?,
                status_reason = ?,
                last_error = ?,
                revision = revision + 1
            WHERE id = ?
              AND status NOT IN ('completed', 'failed', 'cancelled')
              AND status != 'blocked'
            """,
            (block_reason, block_reason, detail, goal_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def reset_running_to_pending(self, goal_id: str) -> bool:
        """崩溃恢复：将 RUNNING 目标回退到 PENDING（释放 claim）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = 'pending',
                claim_running = 0,
                claimed_at = NULL,
                lease_expires_at = NULL
            WHERE id = ? AND status = 'running'
            """,
            (goal_id,),
        )
        conn.commit()
        return cursor.rowcount > 0

    def find_expired_claims(self) -> List[Goal]:
        """返回 lease 过期的 RUNNING 目标（task_recovery 扫描用）。"""
        from backend.utils.timezones import utc_now

        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            SELECT * FROM autonomous_goals
            WHERE status = 'running'
              AND claim_running = 1
              AND lease_expires_at IS NOT NULL
              AND lease_expires_at < ?
            """,
            (utc_now().isoformat(),),
        )
        return [self._row_to_goal(row) for row in cursor.fetchall()]

    def find_orphaned_running(self, active_goal_ids: set) -> List[Goal]:
        """返回 RUNNING 但不在 active_goal_ids 中的目标（进程内无对应 task）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            "SELECT * FROM autonomous_goals WHERE status = 'running' AND claim_running = 1",
        )
        all_running = [self._row_to_goal(row) for row in cursor.fetchall()]
        return [g for g in all_running if g.id not in active_goal_ids]

    # ─── 轮次账本（v36 G5：启用 goal_execution_rounds）─────────────────

    def begin_execution_round(
        self, goal_id: str, round_number: int, started_at: datetime
    ) -> str:
        """开一轮账本行，返回 round_id（轮次结束/异常时收口）。"""
        round_id = f"round_{goal_id}_{round_number}_{uuid.uuid4().hex[:6]}"
        conn = self.db.get_connection()
        conn.execute(
            """
            INSERT INTO goal_execution_rounds (
                id, goal_id, round_number, started_at
            ) VALUES (?, ?, ?, ?)
            """,
            (
                round_id,
                goal_id,
                int(round_number),
                ensure_utc(started_at).isoformat(),
            ),
        )
        conn.commit()
        return round_id

    def finish_execution_round(
        self,
        round_id: str,
        round_result: ExecutionRound,
        *,
        checkpoints_verified: Optional[int] = None,
    ) -> None:
        """轮次结束：写入客观计数、token、错误与 LLM 审计记录。"""
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE goal_execution_rounds
            SET completed_at = ?,
                tasks_executed = ?,
                tasks_succeeded = ?,
                tasks_failed = ?,
                tokens_used = ?,
                checkpoints_verified = COALESCE(?, checkpoints_verified),
                degradation_level = ?,
                error_message = ?,
                llm_review = ?,
                verifier_source = COALESCE(?, verifier_source),
                verifier_confidence = COALESCE(?, verifier_confidence),
                verifier_verdict = COALESCE(?, verifier_verdict),
                next_action = COALESCE(?, next_action),
                gap_fingerprint = COALESCE(?, gap_fingerprint)
            WHERE id = ?
            """,
            (
                round_result.completed_at.isoformat()
                if round_result.completed_at
                else utc_now().isoformat(),
                int(round_result.tasks_executed),
                int(round_result.tasks_succeeded),
                int(round_result.tasks_failed),
                int(round_result.tokens_used),
                checkpoints_verified,
                round_result.degradation_level.value,
                round_result.error_message,
                round_result.llm_review,
                round_result.verifier_source,
                round_result.verifier_confidence,
                round_result.verifier_verdict,
                round_result.next_action,
                round_result.gap_fingerprint,
                round_id,
            ),
        )
        conn.commit()

    def fail_execution_round(self, round_id: str, error: str) -> None:
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE goal_execution_rounds
            SET completed_at = ?, error_message = ?
            WHERE id = ? AND completed_at IS NULL
            """,
            (utc_now().isoformat(), str(error)[:500], round_id),
        )
        conn.commit()

    # ─── G11：轮内运行心跳 ──────────────────────────────────────────

    def heartbeat_open_rounds(self, goal_id: str) -> int:
        """给该目标所有未收口轮次账本行刷 ``heartbeat_at``。

        执行循环的心跳 task 每 30s 调用一次；进程崩溃重启后，
        恢复扫描按最后心跳结算中断轮的活跃时长。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE goal_execution_rounds
            SET heartbeat_at = ?
            WHERE goal_id = ? AND completed_at IS NULL
            """,
            (utc_now().isoformat(), goal_id),
        )
        conn.commit()
        return cursor.rowcount

    def list_open_rounds(self, goal_id: str) -> List[dict]:
        """返回该目标尚未收口（completed_at IS NULL）的轮次账本行。"""
        conn = self.db.get_connection()
        rows = conn.execute(
            """
            SELECT * FROM goal_execution_rounds
            WHERE goal_id = ? AND completed_at IS NULL
            ORDER BY round_number ASC
            """,
            (goal_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def find_goals_with_orphaned_open_rounds(self) -> List[str]:
        """G21：返回遗留开放轮账本行、且目标已非 RUNNING 的目标 ID 列表。

        启动期崩溃对账用：RUNNING 目标的开放轮在 reset 时随
        ``recover_interrupted_goals`` 结算；非 RUNNING 状态（PAUSED /
        BLOCKED / CANCELLED 等）目标遗留的开放行不会被任何扫描覆盖。
        """
        conn = self.db.get_connection()
        rows = conn.execute(
            """
            SELECT DISTINCT r.goal_id AS goal_id
            FROM goal_execution_rounds r
            JOIN autonomous_goals g ON g.id = r.goal_id
            WHERE r.completed_at IS NULL AND g.status != 'running'
            ORDER BY r.goal_id ASC
            """
        ).fetchall()
        return [str(row["goal_id"]) for row in rows]

    # ─── G11：中断轮心跳结算 ────────────────────────────────────────

    def settle_interrupted_rounds(
        self, goal_id: str, cap_seconds: int = 3600
    ) -> int:
        """按最后心跳结算崩溃中断的轮次（启动恢复用）。

        ``autonomous_goals.rounds`` JSON 只含执行循环自行收口的轮次，
        ``_active_seconds`` 只累计它们；进程崩溃时开放的账本行从未进入
        该 JSON，活跃时长会被低估。这里对每个开放行：

        - 账本行 ``completed_at`` 回填为
          ``min(heartbeat_at or started_at, started_at + cap)``，
          避免 ``reset_running_to_paused`` 按重启时刻收口而过记时长；
        - JSON 中缺同轮号时补一条结算轮（幂等：已存在则跳过）。

        返回本次补进 JSON 的结算轮数。
        """
        conn = self.db.get_connection()
        rows = conn.execute(
            """
            SELECT id, round_number, started_at, heartbeat_at,
                   tokens_used, tasks_executed, tasks_succeeded, tasks_failed,
                   checkpoints_verified
            FROM goal_execution_rounds
            WHERE goal_id = ? AND completed_at IS NULL
            ORDER BY round_number ASC
            """,
            (goal_id,),
        ).fetchall()
        if not rows:
            return 0

        goal_row = conn.execute(
            "SELECT rounds FROM autonomous_goals WHERE id = ?", (goal_id,)
        ).fetchone()
        if goal_row is None:
            return 0
        try:
            rounds = json.loads(goal_row["rounds"]) if goal_row["rounds"] else []
        except (TypeError, json.JSONDecodeError):
            rounds = []
        existing_numbers = {
            int(r.get("round_number", -1))
            for r in rounds
            if isinstance(r, dict) and r.get("round_number") is not None
        }

        settled = 0
        for row in rows:
            started = ensure_utc(datetime.fromisoformat(row["started_at"]))
            heartbeat_at = row["heartbeat_at"]
            last_activity = (
                ensure_utc(datetime.fromisoformat(heartbeat_at))
                if heartbeat_at
                else started
            )
            capped = started + timedelta(seconds=int(cap_seconds))
            completed = max(started, min(last_activity, capped))
            conn.execute(
                """
                UPDATE goal_execution_rounds
                SET completed_at = ?,
                    error_message = COALESCE(
                        error_message, 'process interrupted (heartbeat settle)'
                    )
                WHERE id = ? AND completed_at IS NULL
                """,
                (completed.isoformat(), row["id"]),
            )
            number = int(row["round_number"])
            if number in existing_numbers:
                continue
            rounds.append(
                {
                    "round_number": number,
                    "started_at": started.isoformat(),
                    "completed_at": completed.isoformat(),
                    "tasks_executed": int(row["tasks_executed"] or 0),
                    "tasks_succeeded": int(row["tasks_succeeded"] or 0),
                    "tasks_failed": int(row["tasks_failed"] or 0),
                    "tokens_used": int(row["tokens_used"] or 0),
                    "checkpoints_verified": int(
                        row["checkpoints_verified"] or 0
                    ),
                    "degradation_level": "none",
                    "error_message": "process interrupted (heartbeat settle)",
                }
            )
            existing_numbers.add(number)
            settled += 1
        if settled:
            conn.execute(
                """
                UPDATE autonomous_goals
                SET rounds = ?, current_round = MAX(current_round, ?)
                WHERE id = ?
                """,
                (
                    json.dumps(rounds, ensure_ascii=False),
                    max(existing_numbers),
                    goal_id,
                ),
            )
        conn.commit()
        return settled

    # ─── G12：usage_limited（配额/限流可恢复状态）────────────────────

    def mark_usage_limited(
        self, goal_id: str, recoverable_at: str, detail: str
    ) -> bool:
        """RUNNING → USAGE_LIMITED：记录可恢复时刻并释放 claim。

        仅当目标仍为 RUNNING 时生效（并发 pause/cancel 时放弃写回）。
        revision + 1，与其它状态流转一致。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = 'usage_limited',
                claim_running = 0,
                claimed_at = NULL,
                lease_expires_at = NULL,
                recoverable_at = ?,
                last_error = ?,
                status_reason = ?,
                revision = revision + 1
            WHERE id = ? AND status = 'running'
            """,
            (
                recoverable_at,
                detail[:500],
                json.dumps(
                    {"code": "usage-limited", "detail": detail[:500]},
                    ensure_ascii=False,
                ),
                goal_id,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0

    def find_due_usage_limited(
        self, now_iso: Optional[str] = None
    ) -> List[Goal]:
        """返回可恢复时刻已到（recoverable_at <= now）的 USAGE_LIMITED 目标。"""
        from backend.utils.timezones import utc_now

        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            SELECT * FROM autonomous_goals
            WHERE status = 'usage_limited'
              AND recoverable_at IS NOT NULL
              AND recoverable_at <= ?
            """,
            (now_iso or utc_now().isoformat(),),
        )
        return [self._row_to_goal(row) for row in cursor.fetchall()]

    def restore_usage_limited_to_pending(self, goal_id: str) -> bool:
        """USAGE_LIMITED 到期 → PENDING（调度器随后按时间窗自动启动）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE autonomous_goals
            SET status = 'pending',
                recoverable_at = NULL,
                status_reason = NULL,
                last_error = NULL,
                revision = revision + 1
            WHERE id = ? AND status = 'usage_limited'
            """,
            (goal_id,),
        )
        conn.commit()
        return cursor.rowcount > 0

    # ─── G13：进度提醒（加权完成度长期不动）──────────────────────────

    def touch_progress(self, goal_id: str, at_iso: Optional[str] = None) -> None:
        """记录完成度最后变化时间（G13 提醒扫描依据）。"""
        from backend.utils.timezones import utc_now

        conn = self.db.get_connection()
        conn.execute(
            "UPDATE autonomous_goals SET progress_updated_at = ? WHERE id = ?",
            (at_iso or utc_now().isoformat(), goal_id),
        )
        conn.commit()

    def find_stale_progress_goals(
        self, progress_cutoff_iso: str, reminded_cutoff_iso: str
    ) -> List[Goal]:
        """返回 RUNNING 且完成度长期未更新、且近期未提醒过的目标。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            SELECT * FROM autonomous_goals
            WHERE status = 'running'
              AND (progress_updated_at IS NULL OR progress_updated_at < ?)
              AND (progress_reminded_at IS NULL OR progress_reminded_at < ?)
            """,
            (progress_cutoff_iso, reminded_cutoff_iso),
        )
        return [self._row_to_goal(row) for row in cursor.fetchall()]

    def mark_progress_reminded(
        self, goal_id: str, at_iso: Optional[str] = None
    ) -> None:
        """记录一次进度提醒（去抖，避免重复推送）。"""
        from backend.utils.timezones import utc_now

        conn = self.db.get_connection()
        conn.execute(
            "UPDATE autonomous_goals SET progress_reminded_at = ? WHERE id = ?",
            (at_iso or utc_now().isoformat(), goal_id),
        )
        conn.commit()

    # ─── G15：mutation 幂等回执 ─────────────────────────────────────

    def claim_operation_receipt(
        self,
        operation_id: str,
        goal_id: Optional[str],
        action: str,
        fingerprint: str,
        issued_at_iso: str,
    ) -> Optional[dict]:
        """尝试预占 operation_id（INSERT OR IGNORE）。

        返回 ``None`` 表示预占成功（调用方执行 mutation 后回填 response）；
        返回已有行 dict 表示该 operation_id 已被占用，由调用方比较指纹
        决定回放回执还是 409。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO goal_operation_receipts
                (operation_id, goal_id, action, fingerprint, issued_at, response)
            VALUES (?, ?, ?, ?, ?, NULL)
            """,
            (operation_id, goal_id, action, fingerprint, issued_at_iso),
        )
        conn.commit()
        if cursor.rowcount > 0:
            return None
        return self.get_operation_receipt(operation_id)

    def get_operation_receipt(self, operation_id: str) -> Optional[dict]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM goal_operation_receipts WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        return dict(row) if row else None

    def complete_operation_receipt(
        self, operation_id: str, goal_id: Optional[str], response_json: str
    ) -> None:
        """回填执行结果（create 场景可顺带回填新目标的 goal_id）。"""
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE goal_operation_receipts
            SET response = ?, goal_id = COALESCE(goal_id, ?)
            WHERE operation_id = ?
            """,
            (response_json, goal_id, operation_id),
        )
        conn.commit()

    def delete_operation_receipt(self, operation_id: str) -> None:
        """执行失败时删除预占，允许同一 operation_id 重试。"""
        conn = self.db.get_connection()
        conn.execute(
            "DELETE FROM goal_operation_receipts WHERE operation_id = ?",
            (operation_id,),
        )
        conn.commit()

    def prune_operation_receipts(self, before_iso: str) -> int:
        """清理发放窗口外的回执（24h TTL）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            "DELETE FROM goal_operation_receipts WHERE issued_at < ?",
            (before_iso,),
        )
        conn.commit()
        return cursor.rowcount

    def list_execution_rounds(
        self, goal_id: str, limit: int = 50
    ) -> List[dict]:
        conn = self.db.get_connection()
        rows = conn.execute(
            """
            SELECT * FROM goal_execution_rounds
            WHERE goal_id = ?
            ORDER BY round_number DESC LIMIT ?
            """,
            (goal_id, int(limit)),
        ).fetchall()
        return [dict(row) for row in rows]

    def record_plan_revision(
        self,
        goal_id: str,
        plan: List[dict],
        reason: Optional[str] = None,
    ) -> int:
        """G10：记录一次目标计划版本（revision = MAX+1）。"""
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT COALESCE(MAX(revision), 0) AS rev "
            "FROM goal_plan_revisions WHERE goal_id = ?",
            (goal_id,),
        ).fetchone()
        revision = int(row["rev"] if row else 0) + 1
        conn.execute(
            """
            INSERT INTO goal_plan_revisions
                (goal_id, revision, plan_json, reason, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                goal_id,
                revision,
                json.dumps(plan, ensure_ascii=False),
                reason,
                utc_now().isoformat(),
            ),
        )
        conn.commit()
        return revision

    def list_plan_revisions(
        self, goal_id: str, limit: int = 50
    ) -> List[dict]:
        conn = self.db.get_connection()
        rows = conn.execute(
            """
            SELECT goal_id, revision, plan_json, reason, created_at
            FROM goal_plan_revisions
            WHERE goal_id = ?
            ORDER BY revision DESC LIMIT ?
            """,
            (goal_id, int(limit)),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["plan"] = json.loads(item.pop("plan_json"))
            except (json.JSONDecodeError, TypeError):
                item["plan"] = []
            result.append(item)
        return result

    def _row_to_goal(self, row: sqlite3.Row) -> Goal:
        """将数据库行转换为 Goal 对象"""
        time_window_data = json.loads(row["time_window"]) if row["time_window"] else {}
        budget_data = json.loads(row["budget"]) if row["budget"] else {}
        checkpoints_data = json.loads(row["checkpoints"]) if row["checkpoints"] else []
        rounds_data = json.loads(row["rounds"]) if row["rounds"] else []
        conditions_data = (
            json.loads(row["execution_conditions"])
            if row["execution_conditions"]
            else []
        )
        block_reason_data = (
            json.loads(row["block_reason"]) if row["block_reason"] else None
        )
        quality_gates_data = (
            json.loads(row["quality_gates"]) if row["quality_gates"] else []
        )
        wait_on_data = json.loads(row["wait_on"]) if row["wait_on"] else None

        return Goal(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            status=GoalStatus(row["status"]),
            session_id=row["session_id"],
            time_window=TimeWindow.from_dict(time_window_data),
            budget=ExecutionBudget.from_dict(budget_data),
            checkpoints=[Checkpoint.from_dict(c) for c in checkpoints_data],
            rounds=[ExecutionRound.from_dict(r) for r in rounds_data],
            current_round=row["current_round"],
            # 历史行落库时没有偏移后缀 (naive); 统一补 UTC, 防止与 aware
            # 的 utc_now() 做差时抛 TypeError.
            created_at=ensure_utc(datetime.fromisoformat(row["created_at"])),
            started_at=ensure_utc(datetime.fromisoformat(row["started_at"])) if row["started_at"] else None,
            completed_at=ensure_utc(datetime.fromisoformat(row["completed_at"])) if row["completed_at"] else None,
            total_tokens_used=row["total_tokens_used"],
            completion_percentage=row["completion_percentage"],
            degradation_level=DegradationLevel(row["degradation_level"]),
            last_error=row["last_error"],
            trigger_mode=TriggerMode(row["trigger_mode"] or "immediate"),
            execution_conditions=[
                ExecutionCondition.from_dict(c) for c in conditions_data
            ],
            block_reason=block_reason_data,
            revision=int(row["revision"]) if row["revision"] is not None else 1,
            boot_id=row["boot_id"],
            status_reason=(
                json.loads(row["status_reason"]) if row["status_reason"] else None
            ),
            quality_gates=quality_gates_data,
            wait_on=wait_on_data,
            recoverable_at=(
                ensure_utc(datetime.fromisoformat(row["recoverable_at"]))
                if row["recoverable_at"]
                else None
            ),
            progress_updated_at=(
                ensure_utc(datetime.fromisoformat(row["progress_updated_at"]))
                if row["progress_updated_at"]
                else None
            ),
            progress_reminded_at=(
                ensure_utc(datetime.fromisoformat(row["progress_reminded_at"]))
                if row["progress_reminded_at"]
                else None
            ),
            fresh_context=bool(row["fresh_context"]),
            contract=(
                GoalContract.from_dict(json.loads(row["contract"]))
                if row["contract"]
                else None
            ),
            require_acceptance=bool(row["require_acceptance"]),
            delivery_summary=row["delivery_summary"],
            acceptance_feedback=row["acceptance_feedback"],
            approved_digest=row["approved_digest"],
        )
