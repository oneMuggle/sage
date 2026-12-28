"""TEC M0 任务执行内核的集成测试（真实 SQLite）。

覆盖 M0 的三层落地：
- **L1 SQL 单飞认领**（``GoalRepository.claim_and_start`` / ``try_claim``）
- **L1 终态不可逆写入**（``GoalRepository.try_update_terminal_status``）
- **L1 lease 心跳 + 崩溃恢复**（``heartbeat_lease`` + ``task_recovery``）
- **L4 通知 Outbox**（``notification_outbox`` 持久化 + 回执）

与 ``test_goal_service.py`` 的分工：那边用内存 mock 测服务层分支；
这里用**真实 SQLite** 测 SQL 层的 CAS 语义 —— 单飞认领、终态不可逆、
lease 过期回收这些性质只有在真 SQL 上才验得准（mock 复刻不出并发 CAS）。
"""

import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from backend.data import goal_repository as goal_repository_module
from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import DegradationLevel, Goal, GoalStatus
from backend.services import notification_outbox, task_recovery
from backend.utils.timezones import utc_now

GOALS_TABLE = """
CREATE TABLE autonomous_goals (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    status TEXT NOT NULL,
    session_id TEXT,
    time_window TEXT,
    budget TEXT,
    checkpoints TEXT,
    rounds TEXT,
    current_round INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    total_tokens_used INTEGER NOT NULL DEFAULT 0,
    completion_percentage REAL NOT NULL DEFAULT 0,
    degradation_level TEXT NOT NULL DEFAULT 'none',
    last_error TEXT,
    claim_running INTEGER NOT NULL DEFAULT 0,
    claimed_at TEXT,
    lease_expires_at TEXT,
    trigger_mode TEXT NOT NULL DEFAULT 'immediate',
    execution_conditions TEXT NOT NULL DEFAULT '[]',
    block_reason TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    boot_id TEXT,
    status_reason TEXT,
    wait_on TEXT,
    quality_gates TEXT NOT NULL DEFAULT '[]',
    recoverable_at TEXT,
    progress_updated_at TEXT,
    progress_reminded_at TEXT,
    fresh_context INTEGER NOT NULL DEFAULT 0,
    contract TEXT,
    require_acceptance INTEGER NOT NULL DEFAULT 0,
    delivery_summary TEXT,
    acceptance_feedback TEXT,
    approved_digest TEXT
)
"""

OUTBOX_TABLE = """
CREATE TABLE notification_outbox (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0
)
"""

GOAL_ROUNDS_TABLE = """
CREATE TABLE goal_execution_rounds (
    id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL,
    round_number INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    tasks_executed INTEGER DEFAULT 0,
    tasks_succeeded INTEGER DEFAULT 0,
    tasks_failed INTEGER DEFAULT 0,
    tokens_used INTEGER DEFAULT 0,
    checkpoints_verified INTEGER DEFAULT 0,
    degradation_level TEXT DEFAULT 'none',
    error_message TEXT,
    llm_review TEXT,
    heartbeat_at TEXT
)
"""


class _FakeDB:
    """最小 DB 替身：只提供 get_connection()。"""

    def __init__(self, conn):
        self._conn = conn

    def get_connection(self):
        return self._conn


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute(GOALS_TABLE)
    c.execute(OUTBOX_TABLE)
    c.execute(GOAL_ROUNDS_TABLE)
    c.commit()
    yield c
    c.close()


@pytest.fixture()
def repo(conn):
    """绑定到内存 DB 的真实 GoalRepository。"""
    fake = _FakeDB(conn)
    with patch.object(goal_repository_module, "get_database", return_value=fake):
        yield GoalRepository()


@pytest.fixture()
def outbox(conn):
    """绑定到内存 DB 的通知 outbox。"""
    fake = _FakeDB(conn)
    with patch.object(notification_outbox, "get_database", return_value=fake):
        yield fake


@pytest.fixture(autouse=True)
def _clean_loop_tasks():
    """隔离进程内 task 注册表，避免跨用例串味。"""
    task_recovery._active_loop_tasks.clear()
    yield
    task_recovery._active_loop_tasks.clear()


def _make_goal(goal_id="goal_test_1", status="pending"):
    return Goal(
        id=goal_id,
        name="测试目标",
        description="",
        status=GoalStatus(status),
    )


# ── L1：SQL 单飞认领 ────────────────────────────────────────────────


class TestSingleFlightClaim:
    def test_claim_and_start_succeeds_once(self, repo):
        """第一次认领成功，第二次被 CAS 拒绝（claim_running=0 条件不满足）。"""
        repo.create(_make_goal())

        started_at = utc_now().isoformat()
        first = repo.claim_and_start(
            "goal_test_1", new_status="running", started_at=started_at
        )
        assert first is not None
        assert first.status == GoalStatus.RUNNING
        assert first.started_at is not None

        second = repo.claim_and_start("goal_test_1", new_status="running")
        assert second is None, "已被认领的目标不得二次认领"

    def test_claim_and_start_rejects_running_goal(self, repo):
        """已是 RUNNING 的目标不能被重新 start。"""
        repo.create(_make_goal(status="running"))
        assert repo.claim_and_start("goal_test_1") is None

    def test_claim_and_start_rejects_completed_goal(self, repo):
        """终态目标不得被重新拉起。"""
        repo.create(_make_goal(status="completed"))
        assert repo.claim_and_start("goal_test_1") is None

    def test_claim_and_start_rejects_missing_goal(self, repo):
        assert repo.claim_and_start("nope") is None

    def test_try_claim_is_exclusive(self, repo):
        """try_claim 同样是单飞的：先到先得。"""
        repo.create(_make_goal())
        assert repo.try_claim("goal_test_1") is not None
        assert repo.try_claim("goal_test_1") is None

    def test_release_claim_allows_reclaim(self, repo):
        """释放 claim 后可以再次认领。"""
        repo.create(_make_goal())
        assert repo.try_claim("goal_test_1") is not None
        repo.release_claim("goal_test_1")
        assert repo.try_claim("goal_test_1") is not None

    def test_heartbeat_extends_lease(self, repo, conn):
        """心跳续约把 lease_expires_at 推到未来。"""
        repo.create(_make_goal())
        repo.claim_and_start("goal_test_1", lease_seconds=1)
        before = conn.execute(
            "SELECT lease_expires_at FROM autonomous_goals WHERE id = ?",
            ("goal_test_1",),
        ).fetchone()["lease_expires_at"]

        repo.heartbeat_lease("goal_test_1", lease_seconds=3600)
        after = conn.execute(
            "SELECT lease_expires_at FROM autonomous_goals WHERE id = ?",
            ("goal_test_1",),
        ).fetchone()["lease_expires_at"]
        assert after > before

    def test_heartbeat_noop_without_claim(self, repo):
        """未认领时心跳不应凭空写 lease。"""
        repo.create(_make_goal())
        repo.heartbeat_lease("goal_test_1")
        assert repo.find_expired_claims() == []


# ── L1：终态不可逆写入 ──────────────────────────────────────────────


class TestTerminalIrreversibleWrite:
    def test_first_terminal_write_wins(self, repo):
        repo.create(_make_goal())
        assert repo.try_update_terminal_status("goal_test_1", "completed") is True
        assert repo.get("goal_test_1").status == GoalStatus.COMPLETED

    def test_second_terminal_write_is_dropped(self, repo):
        """终态之后的迟到写回静默丢弃（返回 False，不抛错）。"""
        repo.create(_make_goal())
        repo.try_update_terminal_status("goal_test_1", "completed")
        assert repo.try_update_terminal_status("goal_test_1", "failed") is False
        assert repo.get("goal_test_1").status == GoalStatus.COMPLETED

    def test_terminal_write_preserves_degradation_level(self, repo):
        """终态写入要带上 degradation_level —— 否则降级状态会丢。"""
        repo.create(_make_goal())
        repo.try_update_terminal_status(
            "goal_test_1",
            "failed",
            last_error="boom",
            degradation_level=DegradationLevel.STOPPED.value,
        )
        goal = repo.get("goal_test_1")
        assert goal.degradation_level == DegradationLevel.STOPPED
        assert goal.last_error == "boom"

    def test_terminal_write_keeps_existing_error_when_none_given(self, repo):
        """last_error 缺省时保留旧值（COALESCE 语义）。"""
        repo.create(_make_goal())
        repo.try_update_terminal_status("goal_test_1", "failed", last_error="first")
        repo.try_update_terminal_status("goal_test_1", "failed")
        # 第二次写入被拒（已是终态），旧值仍在
        assert repo.get("goal_test_1").last_error == "first"


# ── L1：崩溃恢复 ────────────────────────────────────────────────────


class TestTaskRecovery:
    def test_orphan_running_goal_is_reset(self, repo):
        """进程内无对应 task 的 RUNNING 目标 → 回退 PAUSED（重启不自动续跑）。"""
        repo.create(_make_goal())
        repo.claim_and_start("goal_test_1")

        recovered = task_recovery.recover_interrupted_goals(repo)
        assert recovered == 1
        goal = repo.get("goal_test_1")
        assert goal.status == GoalStatus.PAUSED
        assert "进程中断" in (goal.last_error or "")
        assert repo.try_claim("goal_test_1") is not None, "claim 应已释放"

    def test_active_goal_is_not_reset(self, repo):
        """进程内仍有活跃 task 的目标不得被回收。"""
        repo.create(_make_goal())
        repo.claim_and_start("goal_test_1")
        task_recovery.register_loop_task("goal_test_1", MagicMock())

        recovered = task_recovery.recover_interrupted_goals(repo)
        assert recovered == 0
        assert repo.get("goal_test_1").status == GoalStatus.RUNNING

    def test_expired_lease_is_reset(self, repo, conn):
        """lease 已过期（执行进程心跳丢失）→ 回退 PAUSED。"""
        repo.create(_make_goal())
        repo.claim_and_start("goal_test_1")
        conn.execute(
            "UPDATE autonomous_goals SET lease_expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00+00:00", "goal_test_1"),
        )
        conn.commit()

        recovered = task_recovery.recover_interrupted_goals(repo)
        assert recovered == 1
        assert repo.get("goal_test_1").status == GoalStatus.PAUSED

    def test_pending_goal_is_untouched(self, repo):
        """PENDING 目标不参与恢复。"""
        repo.create(_make_goal())
        assert task_recovery.recover_interrupted_goals(repo) == 0

    def test_register_unregister_roundtrip(self):
        task_recovery.register_loop_task("g1", MagicMock())
        assert task_recovery.get_active_goal_ids() == {"g1"}
        task_recovery.unregister_loop_task("g1")
        assert task_recovery.get_active_goal_ids() == set()


# ── L4：通知 Outbox ─────────────────────────────────────────────────


class TestNotificationOutbox:
    def test_push_and_drain(self, outbox):
        notification_outbox.push_notification(
            "goal", "g1", {"goal_id": "g1", "status": "succeeded", "title": "T"}
        )
        items = notification_outbox.drain_outbox()
        assert len(items) == 1
        assert items[0]["kind"] == "goal"
        assert items[0]["goal_id"] == "g1"
        assert items[0]["status"] == "succeeded"
        assert "outbox_id" in items[0]

    def test_drain_skips_delivered(self, outbox):
        notification_outbox.push_notification("goal", "g1", {"goal_id": "g1"})
        items = notification_outbox.drain_outbox()
        assert notification_outbox.mark_delivered([items[0]["outbox_id"]]) == 1
        assert notification_outbox.drain_outbox() == []
        assert notification_outbox.pending_count() == 0

    def test_mark_delivered_is_idempotent(self, outbox):
        notification_outbox.push_notification("goal", "g1", {"goal_id": "g1"})
        items = notification_outbox.drain_outbox()
        outbox_id = items[0]["outbox_id"]
        assert notification_outbox.mark_delivered([outbox_id]) == 1
        assert notification_outbox.mark_delivered([outbox_id]) == 0

    def test_push_goal_notification_requires_terminal_status(self, outbox):
        """非终态目标不推通知。"""
        notification_outbox.push_goal_notification(_make_goal(status="running"))
        assert notification_outbox.pending_count() == 0

    def test_push_goal_notification_failed(self, outbox):
        goal = _make_goal(status="failed")
        goal.last_error = "模拟失败"
        notification_outbox.push_goal_notification(goal)
        items = notification_outbox.drain_outbox()
        assert len(items) == 1
        assert items[0]["status"] == "failed"
        assert "模拟失败" in items[0]["body"]

    def test_increment_attempts_keeps_pending(self, outbox):
        notification_outbox.push_notification("goal", "g1", {"goal_id": "g1"})
        items = notification_outbox.drain_outbox()
        assert notification_outbox.increment_attempts([items[0]["outbox_id"]]) == 1
        assert notification_outbox.pending_count() == 1

    def test_drain_respects_limit(self, outbox):
        for i in range(5):
            notification_outbox.push_notification("goal", "g%d" % i, {"goal_id": "g%d" % i})
        assert len(notification_outbox.drain_outbox(limit=3)) == 3


# ── L1：定时任务单飞认领（M0.4）─────────────────────────────────────


def _task_row(task_id="task-test01"):
    """最小可用的 scheduled_tasks 行（字段名对齐 ``_COLUMNS``）。"""
    return {
        "id": task_id,
        "name": "测试任务",
        "type": "recurring",
        "schedule": {"kind": "recurring", "cron": "0 3 * * *"},
        "session_id": "sess-test",
        "content": "内容",
        "enabled": True,
        "created_at": 1770000000000,
        "run_count": 0,
        "last_status": "never",
    }


class TestScheduledTaskClaim:
    """``scheduled_tasks`` 与 ``autonomous_goals`` 同构的 SQL 单飞认领。

    用真实 ``Database``（跑真实迁移）而不是手写 DDL —— 后者验不出
    "v24 迁移漏加列"这类问题。
    """

    @pytest.fixture()
    def db(self, tmp_path):
        from backend.data.database import Database

        database = Database(str(tmp_path / "sched.db"))
        database.init_db()
        yield database
        database.close()

    @pytest.fixture()
    def sched_repo(self, db):
        from backend.services.scheduler_repository import ScheduledTaskRepository

        return ScheduledTaskRepository(db)

    def test_try_claim_is_exclusive(self, sched_repo):
        sched_repo.upsert(_task_row())
        assert sched_repo.try_claim("task-test01") is True
        assert sched_repo.try_claim("task-test01") is False

    def test_release_claim_allows_reclaim(self, sched_repo):
        sched_repo.upsert(_task_row())
        assert sched_repo.try_claim("task-test01") is True
        sched_repo.release_claim("task-test01")
        assert sched_repo.try_claim("task-test01") is True

    def test_upsert_does_not_clobber_claim(self, sched_repo, db):
        """``_persist`` 走 upsert，不得把 claim 列冲掉（否则认领形同虚设）。"""
        sched_repo.upsert(_task_row())
        assert sched_repo.try_claim("task-test01") is True
        sched_repo.upsert(_task_row())
        row = db.get_connection().execute(
            "SELECT claim_running FROM scheduled_tasks WHERE id = ?", ("task-test01",)
        ).fetchone()
        assert row["claim_running"] == 1
        assert sched_repo.try_claim("task-test01") is False

    def test_heartbeat_extends_lease(self, sched_repo, db):
        sched_repo.upsert(_task_row())
        sched_repo.try_claim("task-test01", lease_seconds=1)
        before = db.get_connection().execute(
            "SELECT lease_expires_at FROM scheduled_tasks WHERE id = ?", ("task-test01",)
        ).fetchone()["lease_expires_at"]
        sched_repo.heartbeat_lease("task-test01", lease_seconds=3600)
        after = db.get_connection().execute(
            "SELECT lease_expires_at FROM scheduled_tasks WHERE id = ?", ("task-test01",)
        ).fetchone()["lease_expires_at"]
        assert after > before

    def test_find_expired_claims(self, sched_repo, db):
        sched_repo.upsert(_task_row())
        sched_repo.try_claim("task-test01")
        assert sched_repo.find_expired_claims() == []
        conn = db.get_connection()
        conn.execute(
            "UPDATE scheduled_tasks SET lease_expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00+00:00", "task-test01"),
        )
        conn.commit()
        assert sched_repo.find_expired_claims() == ["task-test01"]

    def test_reset_claim_releases(self, sched_repo):
        sched_repo.upsert(_task_row())
        sched_repo.try_claim("task-test01")
        assert sched_repo.reset_claim("task-test01") is True
        assert sched_repo.reset_claim("task-test01") is False
        assert sched_repo.try_claim("task-test01") is True

    def test_recovery_releases_expired_claim(self, sched_repo, db):
        """崩溃残留的认领在租约过期后由恢复扫描释放。"""
        sched_repo.upsert(_task_row())
        sched_repo.try_claim("task-test01")
        conn = db.get_connection()
        conn.execute(
            "UPDATE scheduled_tasks SET lease_expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00+00:00", "task-test01"),
        )
        conn.commit()

        assert task_recovery.recover_interrupted_scheduled_tasks(sched_repo) == 1
        assert sched_repo.try_claim("task-test01") is True

    def test_recovery_keeps_live_claim(self, sched_repo):
        """租约未过期的认领不得被回收。"""
        sched_repo.upsert(_task_row())
        sched_repo.try_claim("task-test01")
        assert task_recovery.recover_interrupted_scheduled_tasks(sched_repo) == 0
        assert sched_repo.try_claim("task-test01") is False


class TestSchedulerServiceClaimIntegration:
    """``SchedulerService._fire`` 必须真正走 SQL 认领层（不只是仓储层可用）。"""

    @pytest.fixture()
    def db(self, tmp_path):
        from backend.data.database import Database

        database = Database(str(tmp_path / "sched.db"))
        database.init_db()
        yield database
        database.close()

    @pytest.fixture()
    def service(self, tmp_path, db):
        from backend.services.scheduler import SchedulerService

        svc = SchedulerService(
            store_path=tmp_path / "scheduled_tasks.json",
            message_repo=MagicMock(),
            session_repo=MagicMock(),
            db=db,
        )
        svc._session_repo_exists = MagicMock(return_value=True)
        return svc

    @staticmethod
    def _add(service):
        return service.add_task(
            name="巡检",
            task_type="recurring",
            schedule={"kind": "recurring", "cron": "0 3 * * *"},
            session_id="sess-test",
            content="ping",
        )

    def test_fire_releases_claim_after_run(self, service, db):
        task = self._add(service)
        service.run_now(task.id)
        row = db.get_connection().execute(
            "SELECT claim_running FROM scheduled_tasks WHERE id = ?", (task.id,)
        ).fetchone()
        assert row["claim_running"] == 0

    def test_fire_is_skipped_when_claimed_by_other_worker(self, service, db):
        """别的 worker 持有认领时，本次触发必须被拒（单飞）。"""
        from backend.services.scheduler import ValidationError

        task = self._add(service)
        conn = db.get_connection()
        conn.execute(
            "UPDATE scheduled_tasks SET claim_running = 1, claimed_at = ?, "
            "lease_expires_at = ? WHERE id = ?",
            ("2026-12-02T10:00:00+00:00", "2099-01-01T00:00:00+00:00", task.id),
        )
        conn.commit()

        with pytest.raises(ValidationError):
            service.run_now(task.id)
