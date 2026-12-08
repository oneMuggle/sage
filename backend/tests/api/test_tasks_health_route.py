"""X3：任务系统健康聚合端点 ``GET /api/v1/tasks/health`` 的 API 回归测试。

覆盖：
- 响应包含五个域 section（jobs / off_peak / goals / scheduled / notifications）
- jobs：各状态计数 + stalled/lost + 卡死作业明细
- scheduled：missed/expired 计数、槽位账本计数、leader 租约透传
- off_peak：状态计数 + 排队等待原因分布
- goals：状态计数 + 活跃目标轮次/修订号
- 单域故障降级（``available: false`` + error），端点整体不 500

各域数据源通过 monkeypatch 注入假实现（真实单例的导入发生在函数体内，
运行时从模块属性解析，因此 patch 模块级符号即可生效）。
Python 3.8 兼容：不使用括号化 ``with`` 与 PEP 604 联合类型写法。
"""

from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

import backend.data.goal_repository as goal_repo_mod
import backend.services.job_registry as job_registry_mod
import backend.services.leader_lease as leader_lease_mod
import backend.services.off_peak_service as off_peak_mod
import backend.services.scheduler as scheduler_mod
from backend.domain.autonomous_goals import Goal, GoalStatus
from backend.domain.job import JobKind, JobSnapshot, JobStatus
from backend.domain.off_peak import OffPeakStatus
from backend.domain.scheduler import ScheduledTask
from backend.main import app

# ---------- 假数据构造 ----------


def _job(
    job_id: str,
    status: JobStatus,
    *,
    stalled: bool = False,
    stall_reason=None,
    progress_age_s=None,
) -> JobSnapshot:
    return JobSnapshot(
        job_id=job_id,
        kind=JobKind.AGENT,
        label=f"label-{job_id}",
        owner_session_id="s1",
        status=status,
        started_at=datetime(
            2026, 12, 8, tzinfo=timezone.utc  # noqa: UP017 — py3.8 兼容
        ),
        progress_age_s=progress_age_s,
        stalled=stalled,
        stall_reason=stall_reason,
    )


def _scheduled(task_id: str, last_status: str, enabled: bool = True):
    return ScheduledTask(
        id=task_id,
        name=task_id,
        type="recurring",
        schedule={"kind": "recurring"},
        session_id="s1",
        content="",
        enabled=enabled,
        created_at=0,
        last_status=last_status,
    )


class _FakeRegistry:
    def __init__(self, snapshots):
        self._snapshots = snapshots

    def list_jobs(self, owner=None):
        return list(self._snapshots)


class _BoomRegistry:
    def list_jobs(self, owner=None):
        raise RuntimeError("registry boom")


class _FakeOccurrences:
    def counts_by_status(self):
        return {"completed": 3, "missed": 1}


class _FakeScheduler:
    def __init__(self, tasks):
        self._tasks = tasks
        self._occurrence_repository = _FakeOccurrences()

    def list_tasks(self):
        return list(self._tasks)


class _FakeLeaderLease:
    def current_holder(self):
        return {"is_holder": True, "instance_id": "i-test"}


class _FakeOffPeak:
    def __init__(self, tasks):
        self._tasks = tasks

    def list_all_tasks(self, status=None, limit=50):
        return list(self._tasks)

    def describe_tasks(self, tasks, idle_level=None):
        return [{"wait_reason": "idle_required"} for _ in tasks]


class _FakeGoalRepository:
    def __init__(self, goals):
        self._goals = goals

    def list_all(self, status=None, limit=50, offset=0):
        return list(self._goals)


def _apply_default_patches(monkeypatch, jobs=None, tasks=None, off_peak=None):
    """把四个易受全局单例影响的域替换成确定性假实现。"""
    monkeypatch.setattr(job_registry_mod, "get_job_registry", lambda: jobs)
    monkeypatch.setattr(
        scheduler_mod, "get_scheduler_service", lambda: _FakeScheduler(tasks or [])
    )
    monkeypatch.setattr(
        leader_lease_mod, "get_leader_lease", lambda: _FakeLeaderLease()
    )
    monkeypatch.setattr(
        off_peak_mod, "get_off_peak_service", lambda: off_peak or _FakeOffPeak([])
    )


def _get_health():
    return TestClient(app).get("/api/v1/tasks/health")


# ---------- 用例 ----------


def test_health_returns_all_sections(monkeypatch):
    _apply_default_patches(monkeypatch, jobs=_FakeRegistry([]))
    resp = _get_health()
    assert resp.status_code == 200
    body = resp.json()
    assert body["generated_at"]
    assert set(body) >= {
        "generated_at",
        "jobs",
        "off_peak",
        "goals",
        "scheduled",
        "notifications",
    }
    assert body["jobs"]["available"] is True
    assert body["notifications"]["available"] is True


def test_health_counts_jobs_with_stalled_and_lost(monkeypatch):
    snapshots = [
        _job("j1", JobStatus.RUNNING),
        _job(
            "j2",
            JobStatus.RUNNING,
            stalled=True,
            stall_reason="no_progress",
            progress_age_s=700.0,
        ),
        _job("j3", JobStatus.LOST),
        _job("j4", JobStatus.COMPLETED),
    ]
    _apply_default_patches(monkeypatch, jobs=_FakeRegistry(snapshots))

    jobs = _get_health().json()["jobs"]
    assert jobs["total"] == 4
    assert jobs["running"] == 2
    assert jobs["queued"] == 0
    assert jobs["stalled"] == 1
    assert jobs["lost"] == 1
    assert jobs["counts_by_status"]["completed"] == 1
    assert jobs["stalled_jobs"][0]["job_id"] == "j2"
    assert jobs["stalled_jobs"][0]["stall_reason"] == "no_progress"
    assert jobs["stalled_jobs"][0]["progress_age_s"] == 700.0


def test_health_scheduled_missed_expired_and_leader(monkeypatch):
    tasks = [
        _scheduled("t1", "missed"),
        _scheduled("t2", "expired"),
        _scheduled("t3", "succeeded"),
        _scheduled("t4", "never", enabled=False),
    ]
    _apply_default_patches(
        monkeypatch, jobs=_FakeRegistry([]), tasks=tasks
    )

    scheduled = _get_health().json()["scheduled"]
    assert scheduled["available"] is True
    assert scheduled["total_tasks"] == 4
    assert scheduled["enabled_tasks"] == 3
    assert scheduled["missed"] == 1
    assert scheduled["expired"] == 1
    assert scheduled["occurrences"] == {"completed": 3, "missed": 1}
    assert scheduled["leader"]["is_holder"] is True


def test_health_off_peak_waiting_reasons(monkeypatch):
    off_peak = _FakeOffPeak(
        [
            SimpleNamespace(status=OffPeakStatus.QUEUED),
            SimpleNamespace(status=OffPeakStatus.QUEUED),
            SimpleNamespace(status=OffPeakStatus.RUNNING),
        ]
    )
    _apply_default_patches(
        monkeypatch, jobs=_FakeRegistry([]), off_peak=off_peak
    )

    section = _get_health().json()["off_peak"]
    assert section["available"] is True
    assert section["total"] == 3
    assert section["queued"] == 2
    assert section["running"] == 1
    assert section["waiting_by_reason"] == {"idle_required": 2}


def test_health_goals_active_revision(monkeypatch):
    goals = [
        Goal(
            id="g1",
            name="目标一",
            description="",
            status=GoalStatus.RUNNING,
            current_round=3,
            revision=7,
        ),
        Goal(
            id="g2",
            name="目标二",
            description="",
            status=GoalStatus.COMPLETED,
        ),
    ]
    _apply_default_patches(monkeypatch, jobs=_FakeRegistry([]))
    monkeypatch.setattr(
        goal_repo_mod, "GoalRepository", lambda: _FakeGoalRepository(goals)
    )

    section = _get_health().json()["goals"]
    assert section["total"] == 2
    assert section["counts_by_status"]["running"] == 1
    assert section["counts_by_status"]["completed"] == 1
    assert len(section["active"]) == 1
    assert section["active"][0]["goal_id"] == "g1"
    assert section["active"][0]["current_round"] == 3
    assert section["active"][0]["revision"] == 7


def test_health_degraded_section_does_not_fail_endpoint(monkeypatch):
    _apply_default_patches(monkeypatch, jobs=_BoomRegistry())

    resp = _get_health()
    assert resp.status_code == 200
    body = resp.json()
    assert body["jobs"]["available"] is False
    assert "boom" in body["jobs"]["error"]
    # 其它域不受影响
    assert body["notifications"]["available"] is True
