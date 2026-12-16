"""Off-Peak 闲时任务单元测试。

覆盖域模型、仓储 claim 语义、服务 dispatch 与 REST 端点：
- ``OffPeakTask`` 序列化往返
- ``claim_due`` 的 idle level 分层（NONE < SHORT < DEEP）
- claim 的并发上限（CAS + limit）
- 重试计数与超过 ``max_retries`` 后落 FAILED
- O11 内容键去重（QUEUED 最新胜 / RUNNING 观察者合并）
- O12 失败分类（permanent 不耗重试 / 死信 failure_kind / requeue 复活）
- ``recover_interrupted`` 把滞留 running 收口回 queued
- ``cancel``（仅 QUEUED）/ ``delete``（仅终态）
- 端点：POST 创建 / GET 列表 / GET 详情 / POST 取消 / POST 重排 / DELETE 删除
"""

from __future__ import annotations

import asyncio

import pytest

from backend.core.errors import LLMError, LLMErrorType
from backend.data.off_peak_repository import OffPeakRepository
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    FAILURE_KIND_DEAD_LETTER,
    FAILURE_KIND_PERMANENT,
    OffPeakStatus,
    OffPeakTask,
    compute_dedupe_key,
    create_off_peak_task,
    normalize_prompt,
)
from backend.domain.time_utils import utc_now
from backend.services.off_peak_failure import (
    PERMANENT,
    TRANSIENT,
    classify_off_peak_failure,
)
from backend.services.off_peak_service import OffPeakService


@pytest.fixture(autouse=True)
def _resource_gate_permissive(monkeypatch):
    """队列/重试测试聚焦调度语义，资源门由独立资源测试覆盖。"""
    monkeypatch.setattr(
        "backend.services.off_peak_service.is_resource_available",
        lambda: True,
    )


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

    def test_dedupe_key_normalizes_whitespace(self):
        assert normalize_prompt("  整理\t笔记\n 内容 ") == "整理 笔记 内容"
        a = compute_dedupe_key("sess-1", "整理  笔记\n内容")
        b = compute_dedupe_key("sess-1", "整理 笔记 内容")
        assert a == b
        assert len(a) == 64

    def test_dedupe_key_is_session_scoped(self):
        assert compute_dedupe_key("sess-1", "p") != compute_dedupe_key(
            "sess-2", "p"
        )

    def test_factory_sets_dedupe_key(self):
        task = create_off_peak_task("sess-1", "t", "p")
        assert task.dedupe_key == compute_dedupe_key("sess-1", "p")
        assert task.failure_kind is None


class TestServiceCrud:
    def test_create_task_persists(self, service: OffPeakService):
        task = service.create_task("sess-1", "标题", "prompt")
        assert service.get_task(task.task_id) is not None

    def test_create_dedupes_same_prompt_within_session(
        self, service: OffPeakService
    ):
        # O11：内容键去重 —— 同会话同 prompt（标题不同也算同内容）。
        first = service.create_task("sess-1", "整理笔记", "同一 prompt")
        second = service.create_task("sess-1", "整理笔记 v2", "同一 prompt")

        assert second.task_id == first.task_id
        reloaded = service.get_task(first.task_id)
        assert reloaded is not None
        assert reloaded.title == "整理笔记 v2"  # 最新胜包含标题
        queued = service.list_tasks("sess-1", status=OffPeakStatus.QUEUED)
        assert len(queued) == 1

    def test_create_different_prompts_do_not_merge(
        self, service: OffPeakService
    ):
        # O11：内容不同（即使标题相同）不再去重，各自排队。
        first = service.create_task("sess-1", "整理笔记", "旧 prompt")
        second = service.create_task("sess-1", "整理笔记", "新 prompt")

        assert second.task_id != first.task_id
        assert len(service.list_tasks("sess-1")) == 2

    def test_create_merges_whitespace_variant_prompts(
        self, service: OffPeakService
    ):
        first = service.create_task("sess-1", "t", "整理  笔记\n内容")
        second = service.create_task("sess-1", "t", "整理 笔记 内容")

        assert second.task_id == first.task_id

    def test_create_while_running_returns_observer_merge(
        self, service: OffPeakService
    ):
        # O11：同内容任务在飞时，重复提交不新建、不修改，直接返回在飞任务。
        task = service.create_task("sess-1", "t", "p")
        conn = service.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'running' WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()

        again = service.create_task("sess-1", "t-renamed", "p", priority=9)

        assert again.task_id == task.task_id
        assert again.status is OffPeakStatus.RUNNING
        reloaded = service.get_task(task.task_id)
        assert reloaded is not None
        assert reloaded.title == "t"  # 观察者合并不修改参数
        assert reloaded.priority == 0

    def test_create_after_cancel_creates_new_task(
        self, service: OffPeakService
    ):
        first = service.create_task("sess-1", "整理笔记", "p")
        service.cancel_task(first.task_id)

        # 终态任务不参与去重：同内容重提会新建。
        second = service.create_task("sess-1", "整理笔记", "p")

        assert second.task_id != first.task_id

    def test_create_same_prompt_different_sessions_no_merge(
        self, service: OffPeakService
    ):
        a = service.create_task("sess-1", "t", "p")
        b = service.create_task("sess-2", "t", "p")

        assert a.task_id != b.task_id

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
        cancelled = service.create_task("sess-1", "b", "p2")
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
        service.create_task("sess-a", "a1", "pa1", idle_level_required=IdleLevel.NONE)
        service.create_task("sess-a", "a2", "pa2", idle_level_required=IdleLevel.NONE)
        service.create_task("sess-a", "a3", "pa3", idle_level_required=IdleLevel.NONE)
        service.create_task("sess-b", "b1", "pb1", idle_level_required=IdleLevel.NONE)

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


class TestFailureClassification:
    def test_auth_failed_llm_error_is_permanent(self):
        exc = LLMError(LLMErrorType.AUTH_FAILED, "invalid api key")
        assert classify_off_peak_failure(exc) == PERMANENT

    def test_permission_error_is_permanent(self):
        assert classify_off_peak_failure(PermissionError("denied")) == PERMANENT

    def test_rate_limited_is_transient(self):
        exc = LLMError(LLMErrorType.RATE_LIMITED, "slow down")
        assert classify_off_peak_failure(exc) == TRANSIENT

    def test_unknown_errors_default_to_transient(self):
        assert classify_off_peak_failure(RuntimeError("boom")) == TRANSIENT
        timeout_exc = asyncio.TimeoutError()  # noqa: UP041 — py3.8 别名兼容
        assert classify_off_peak_failure(timeout_exc) == TRANSIENT


class TestFailureKinds:
    @pytest.mark.asyncio()
    async def test_permanent_failure_skips_retries(
        self, service: OffPeakService
    ):
        # O12：凭证类错误重试无意义 —— 直接 FAILED，不消耗重试预算。
        service.create_task(
            "sess-1", "t", "p", idle_level_required=IdleLevel.NONE, max_retries=3
        )

        async def _auth_fail(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            raise LLMError(LLMErrorType.AUTH_FAILED, "invalid api key")

        service.set_chat_executor(_auth_fail)
        await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        task = service.list_tasks("sess-1")[0]
        assert task.status is OffPeakStatus.FAILED
        assert task.failure_kind == FAILURE_KIND_PERMANENT
        assert task.retry_count == 0
        assert task.next_retry_at is None

    @pytest.mark.asyncio()
    async def test_exhausted_retries_mark_dead_letter(
        self, service: OffPeakService
    ):
        # O12：max_retries=0 时首次 transient 失败即死信。
        service.create_task(
            "sess-1", "t", "p", idle_level_required=IdleLevel.NONE, max_retries=0
        )

        async def _boom(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            raise RuntimeError("boom")

        service.set_chat_executor(_boom)
        await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        task = service.list_tasks("sess-1")[0]
        assert task.status is OffPeakStatus.FAILED
        assert task.failure_kind == FAILURE_KIND_DEAD_LETTER

    @pytest.mark.asyncio()
    async def test_transient_backoff_clears_failure_kind(
        self, service: OffPeakService
    ):
        # 重试中的失败不写 failure_kind（只有终态才分类落库）。
        service.create_task(
            "sess-1", "t", "p", idle_level_required=IdleLevel.NONE, max_retries=3
        )

        async def _boom(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            raise RuntimeError("boom")

        service.set_chat_executor(_boom)
        await service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        task = service.list_tasks("sess-1")[0]
        assert task.status is OffPeakStatus.QUEUED
        assert task.retry_count == 1
        assert task.failure_kind is None


class TestRequeue:
    @staticmethod
    def _make_failed(service: OffPeakService) -> OffPeakTask:
        task = service.create_task("sess-1", "t", "p")
        conn = service.repo.db.get_connection()
        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'failed', retry_count = 3, error = 'boom',
                failure_kind = 'dead_letter', completed_at = ?
            WHERE task_id = ?
            """,
            (utc_now().isoformat(), task.task_id),
        )
        conn.commit()
        return task

    def test_requeue_resets_failed_task(self, service: OffPeakService):
        task = self._make_failed(service)

        requeued = service.requeue_task(task.task_id)

        assert requeued is not None
        assert requeued.status is OffPeakStatus.QUEUED
        assert requeued.retry_count == 0
        assert requeued.error is None
        assert requeued.failure_kind is None
        assert requeued.completed_at is None

    def test_requeue_queued_returns_none(self, service: OffPeakService):
        task = service.create_task("sess-1", "t", "p")
        assert service.requeue_task(task.task_id) is None

    def test_requeue_unknown_returns_none(self, service: OffPeakService):
        assert service.requeue_task("nope") is None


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

    @pytest.mark.asyncio()
    async def test_requeue_endpoint(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        conn = svc.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'failed', "
            "failure_kind = 'dead_letter' WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.post(f"/api/v1/off-peak/{task.task_id}/requeue")

        assert resp.status_code == 200
        assert resp.json()["status"] == "queued"

    @pytest.mark.asyncio()
    async def test_requeue_endpoint_404_for_unknown(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.post("/api/v1/off-peak/nope/requeue")

        assert resp.status_code == 404

    @pytest.mark.asyncio()
    async def test_requeue_endpoint_rejects_queued(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.post(f"/api/v1/off-peak/{task.task_id}/requeue")

        assert resp.status_code == 409

    @pytest.mark.asyncio()
    async def test_get_endpoint_exposes_failure_kind(self, client, monkeypatch):
        from backend.api import off_peak_router as router_mod

        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task("sess-1", "t", "p", idle_level_required=IdleLevel.NONE)
        conn = svc.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'failed', "
            "error = 'invalid api key', failure_kind = 'permanent' "
            "WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()
        monkeypatch.setattr(router_mod, "get_off_peak_service", lambda: svc)

        resp = await client.get(f"/api/v1/off-peak/{task.task_id}")

        assert resp.status_code == 200
        assert resp.json()["failure_kind"] == "permanent"
