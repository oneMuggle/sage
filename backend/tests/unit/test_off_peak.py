"""Off-Peak 闲时任务单元测试。

覆盖域模型、仓储 claim 语义、服务 dispatch 与 REST 端点：
- ``OffPeakTask`` 序列化往返
- ``claim_due`` 的 idle level 分层（NONE < SHORT < DEEP）
- claim 的并发上限（CAS + limit）
- 重试计数与超过 ``max_retries`` 后落 FAILED
- ``recover_interrupted`` 把滞留 running 收口回 queued
- ``cancel``（仅 QUEUED）/ ``delete``（仅终态）
- 端点：POST 创建 / GET 列表 / GET 详情 / POST 取消 / DELETE 删除
"""

from __future__ import annotations

import pytest

from backend.data.off_peak_repository import OffPeakRepository
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    OffPeakStatus,
    OffPeakTask,
    create_off_peak_task,
)
from backend.services.off_peak_service import OffPeakService


@pytest.fixture()
def service() -> OffPeakService:
    # 使用 autouse 的 setup_test_db fixture 自动建好的临时库（含 v27 迁移）。
    return OffPeakService(repo=OffPeakRepository())


def _ensure_session(db) -> None:
    """端点测试：确保目标 session 存在。"""
    db.execute(
        "INSERT OR IGNORE INTO sessions (session_id, title) VALUES (?, ?)",
        ("sess-1", "Test"),
    )


class TestOffPeakTask:
    def test_create_defaults_to_queued(self):
        task = create_off_peak_task("sess-1", "标题", "prompt 内容")
        assert task.status is OffPeakStatus.QUEUED
        assert task.idle_level_required is IdleLevel.DEEP
        assert task.retry_count == 0
        assert task.max_retries == 3
        assert task.resume_session is False
        assert task.priority == 0

    def test_task_id_is_unique(self):
        a = create_off_peak_task("sess-1", "a", "p")
        b = create_off_peak_task("sess-1", "b", "p")
        assert a.task_id != b.task_id

    def test_dict_roundtrip(self):
        task = create_off_peak_task("sess-1", "标题", "prompt", IdleLevel.SHORT)
        restored = OffPeakTask.from_dict(task.to_dict())

        assert restored.task_id == task.task_id
        assert restored.session_id == "sess-1"
        assert restored.title == "标题"
        assert restored.prompt == "prompt"
        assert restored.status is OffPeakStatus.QUEUED
        assert restored.idle_level_required is IdleLevel.SHORT
        assert restored.created_at == task.created_at

    def test_to_dict_date_fields_are_iso(self):
        task = create_off_peak_task("sess-1", "t", "p")
        data = task.to_dict()

        assert data["created_at"] == task.created_at.isoformat()
        assert data["started_at"] is None
        assert data["completed_at"] is None

    def test_status_terminal_flags(self):
        assert OffPeakStatus.COMPLETED.is_terminal
        assert OffPeakStatus.FAILED.is_terminal
        assert OffPeakStatus.CANCELLED.is_terminal
        assert OffPeakStatus.QUEUED.is_terminal is False
        assert OffPeakStatus.RUNNING.is_terminal is False


class TestServiceCrud:
    def test_create_task_persists(self, service: OffPeakService):
        task = service.create_task("sess-1", "标题", "prompt")
        assert service.get_task(task.task_id) is not None

    def test_create_dedupes_same_title_within_session(
        self, service: OffPeakService
    ):
        first = service.create_task("sess-1", "整理笔记", "旧 prompt")
        second = service.create_task("sess-1", "整理笔记", "新 prompt")

        assert second.task_id == first.task_id
        reloaded = service.get_task(first.task_id)
        assert reloaded is not None
        assert reloaded.prompt == "新 prompt"
        queued = service.list_tasks("sess-1", status=OffPeakStatus.QUEUED)
        assert len(queued) == 1

    def test_create_after_cancel_creates_new_task(
        self, service: OffPeakService
    ):
        first = service.create_task("sess-1", "整理笔记", "p")
        service.cancel_task(first.task_id)

        second = service.create_task("sess-1", "整理笔记", "p2")

        assert second.task_id != first.task_id

    def test_list_all_tasks_crosses_sessions(self, service: OffPeakService):
        a = service.create_task("sess-1", "a", "p")
        b = service.create_task("sess-2", "b", "p")

        ids = {t.task_id for t in service.list_all_tasks()}

        assert {a.task_id, b.task_id} <= ids

    def test_list_tasks_filters_by_session(self, service: OffPeakService):
        a = service.create_task("sess-1", "a", "p")
        service.create_task("sess-2", "b", "p")

        tasks = service.list_tasks("sess-1")
        assert [t.task_id for t in tasks] == [a.task_id]

    def test_list_tasks_filters_by_status(self, service: OffPeakService):
        queued = service.create_task("sess-1", "a", "p")
        cancelled = service.create_task("sess-1", "b", "p")
        service.cancel_task(cancelled.task_id)

        tasks = service.list_tasks("sess-1", status=OffPeakStatus.QUEUED)
        assert [t.task_id for t in tasks] == [queued.task_id]

    def test_cancel_only_queued(self, service: OffPeakService):
        task = service.create_task("sess-1", "t", "p")
        assert service.cancel_task(task.task_id) is True
        assert service.get_task(task.task_id).status is OffPeakStatus.CANCELLED
        # 二次取消失败（已终态）
        assert service.cancel_task(task.task_id) is False

    def test_cancel_unknown_task_returns_false(self, service: OffPeakService):
        assert service.cancel_task("nope") is False

    def test_delete_only_terminal(self, service: OffPeakService):
        task = service.create_task("sess-1", "t", "p")
        assert service.delete_task(task.task_id) is False

        service.cancel_task(task.task_id)
        assert service.delete_task(task.task_id) is True
        assert service.get_task(task.task_id) is None

    def test_cancel_running_task_fails(self, service: OffPeakService):
        task = service.create_task("sess-1", "t", "p")
        conn = service.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'running' WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()
        assert service.cancel_task(task.task_id) is False


class TestClaimDue:
    @pytest.mark.asyncio()
    async def test_claim_is_fair_across_sessions(
        self, service: OffPeakService
    ):
        # 全局 FIFO 会先取 sess-a 的前两条；公平轮转应各取一条。
        service.create_task("sess-a", "a1", "p", idle_level_required=IdleLevel.NONE)
        service.create_task("sess-a", "a2", "p", idle_level_required=IdleLevel.NONE)
        service.create_task("sess-a", "a3", "p", idle_level_required=IdleLevel.NONE)
        service.create_task("sess-b", "b1", "p", idle_level_required=IdleLevel.NONE)

        claimed = await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP, limit=2)

        assert {t.session_id for t in claimed} == {"sess-a", "sess-b"}

    @pytest.mark.asyncio()
    async def test_claim_prefers_higher_priority(self, service: OffPeakService):
        service.create_task(
            "sess-a", "low", "p", idle_level_required=IdleLevel.NONE, priority=0
        )
        service.create_task(
            "sess-b", "high", "p", idle_level_required=IdleLevel.NONE, priority=5
        )

        claimed = await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP, limit=1)

        assert [t.title for t in claimed] == ["high"]

    def test_create_dedupe_updates_priority(self, service: OffPeakService):
        first = service.create_task("sess-1", "t", "p", priority=0)
        second = service.create_task("sess-1", "t", "p", priority=7)

        assert second.task_id == first.task_id
        assert service.get_task(first.task_id).priority == 7
    @pytest.mark.asyncio()
    async def test_deep_idle_claims_deep_task(self, service: OffPeakService):
        service.create_task(
            "sess-1", "deep", "p", idle_level_required=IdleLevel.DEEP
        )

        claimed = await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        assert len(claimed) == 1

    @pytest.mark.asyncio()
    async def test_none_idle_claims_none_level_task(self, service: OffPeakService):
        service.create_task(
            "sess-1", "none", "p", idle_level_required=IdleLevel.NONE
        )

        claimed = await service.dispatch_due_tasks(idle_level=IdleLevel.NONE)

        assert len(claimed) == 1

    @pytest.mark.asyncio()
    async def test_short_idle_skips_deep_task(self, service: OffPeakService):
        service.create_task(
            "sess-1", "deep", "p", idle_level_required=IdleLevel.DEEP
        )

        claimed = await service.dispatch_due_tasks(idle_level=IdleLevel.SHORT)

        assert claimed == []

    @pytest.mark.asyncio()
    async def test_deep_idle_also_claims_short_and_none(self, service: OffPeakService):
        service.create_task("sess-1", "short", "p", idle_level_required=IdleLevel.SHORT)
        service.create_task("sess-2", "none", "p", idle_level_required=IdleLevel.NONE)

        claimed = await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP, limit=10)

        assert len(claimed) == 2

    @pytest.mark.asyncio()
    async def test_dispatch_respects_limit(self, service: OffPeakService):
        for i in range(5):
            service.create_task(
                f"sess-{i}", f"t{i}", "p", idle_level_required=IdleLevel.NONE
            )

        claimed = await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP, limit=2)

        assert len(claimed) == 2

    @pytest.mark.asyncio()
    async def test_dispatch_marks_completed_on_success(
        self, service: OffPeakService, monkeypatch
    ):
        service.create_task(
            "sess-1", "t", "p", idle_level_required=IdleLevel.NONE
        )

        async def _noop_executor(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            return session_id

        service.set_chat_executor(_noop_executor)

        await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        tasks = service.list_tasks("sess-1")
        assert tasks[0].status is OffPeakStatus.COMPLETED
        assert tasks[0].result_session_id == "sess-1"

    @pytest.mark.asyncio()
    async def test_dispatch_failure_requeues_then_fails(
        self, service: OffPeakService, monkeypatch
    ):
        service.create_task(
            "sess-1", "t", "p", idle_level_required=IdleLevel.NONE, max_retries=1
        )

        async def _boom_executor(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            raise RuntimeError("boom")

        service.set_chat_executor(_boom_executor)

        # 第一次失败 → retry_count=1，进入退避排队
        await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)
        tasks = service.list_tasks("sess-1")
        assert tasks[0].status is OffPeakStatus.QUEUED
        assert tasks[0].retry_count == 1
        assert tasks[0].next_retry_at is not None

        # 退避期内不会被再次 claim
        await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)
        tasks = service.list_tasks("sess-1")
        assert tasks[0].status is OffPeakStatus.QUEUED

        # 把退避时间拨到过去，模拟到期后第二次失败 → 超过 max_retries → FAILED
        conn = service.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET next_retry_at = NULL WHERE task_id = ?",
            (tasks[0].task_id,),
        )
        conn.commit()
        await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)
        tasks = service.list_tasks("sess-1")
        assert tasks[0].status is OffPeakStatus.FAILED


class TestRecovery:
    def test_recover_interrupted_requeues_running(self, service: OffPeakService):
        task = service.create_task("sess-1", "t", "p")
        conn = service.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'running' WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()

        recovered = service.recover_interrupted()

        assert recovered == [task.task_id]
        assert service.get_task(task.task_id).status is OffPeakStatus.QUEUED

    def test_recover_interrupted_ignores_queued(self, service: OffPeakService):
        service.create_task("sess-1", "t", "p")
        assert service.recover_interrupted() == []


class TestEndpoints:
    """REST 端点通过 client fixture 调用（autouse 的 setup_test_db 提供 DB）。"""

    @pytest.mark.asyncio()
    async def test_list_all_endpoint_truncates_prompt(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        svc.create_task("sess-1", "t1", "x" * 500)
        svc.create_task("sess-2", "t2", "p2")
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.get("/api/v1/off-peak/all")

        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] == 2
        assert all(len(t["prompt"]) <= 200 for t in body["tasks"])

    @pytest.mark.asyncio()
    async def test_create_endpoint_priority_bounds(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        ok = await client.post(
            "/api/v1/off-peak/",
            json={
                "session_id": "sess-1",
                "title": "t",
                "prompt": "p",
                "idle_level_required": "short",
                "priority": 3,
            },
        )
        assert ok.status_code == 201
        assert ok.json()["priority"] == 3

        bad = await client.post(
            "/api/v1/off-peak/",
            json={
                "session_id": "sess-1",
                "title": "t2",
                "prompt": "p",
                "idle_level_required": "short",
                "priority": 11,
            },
        )
        assert bad.status_code == 422

    @pytest.mark.asyncio()
    async def test_create_endpoint(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.post(
            "/api/v1/off-peak/",
            json={
                "session_id": "sess-1",
                "title": "t",
                "prompt": "p",
                # HIGH-4 修正：idle_level="none" 被拒绝（闲时任务不能立即执行）
                "idle_level_required": "short",
            },
        )

        assert resp.status_code == 201
        body = resp.json()
        assert body["status"] == "queued"
        assert body["idle_level_required"] == "short"
        assert "task_id" in body

    @pytest.mark.asyncio()
    async def test_create_endpoint_rejects_idle_level_none(self, client, monkeypatch):
        """HIGH-4：闲时任务不接受 idle_level="none"（语义冲突）。"""
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.post(
            "/api/v1/off-peak/",
            json={
                "session_id": "sess-1",
                "title": "t",
                "prompt": "p",
                "idle_level_required": "none",
            },
        )

        assert resp.status_code == 400

    @pytest.mark.asyncio()
    async def test_list_endpoint_by_session(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        a = svc.create_task("sess-1", "a", "p", idle_level_required=IdleLevel.NONE)
        svc.create_task("sess-2", "b", "p", idle_level_required=IdleLevel.NONE)
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.get("/api/v1/off-peak/?session_id=sess-1")

        assert resp.status_code == 200
        ids = [item["task_id"] for item in resp.json()]
        assert ids == [a.task_id]

    @pytest.mark.asyncio()
    async def test_get_endpoint(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.get(f"/api/v1/off-peak/{task.task_id}")

        assert resp.status_code == 200
        assert resp.json()["task_id"] == task.task_id

    @pytest.mark.asyncio()
    async def test_get_endpoint_404_for_unknown(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.get("/api/v1/off-peak/nope")

        assert resp.status_code == 404

    @pytest.mark.asyncio()
    async def test_cancel_endpoint(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.post(f"/api/v1/off-peak/{task.task_id}/cancel")

        assert resp.status_code == 200
        assert resp.json()["status"] == "cancelled"

    @pytest.mark.asyncio()
    async def test_cancel_endpoint_rejects_running(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        conn = svc.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'running' WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.post(f"/api/v1/off-peak/{task.task_id}/cancel")

        assert resp.status_code == 409

    @pytest.mark.asyncio()
    async def test_delete_endpoint(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        svc.cancel_task(task.task_id)
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.delete(f"/api/v1/off-peak/{task.task_id}")

        assert resp.status_code == 204

    @pytest.mark.asyncio()
    async def test_delete_endpoint_rejects_queued(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.delete(f"/api/v1/off-peak/{task.task_id}")

        assert resp.status_code == 409
