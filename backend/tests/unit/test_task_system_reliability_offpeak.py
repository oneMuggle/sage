"""批次 1B：闲时任务可靠性回归测试。

覆盖 v36 行为：
- 运行中 claim 租约与过期回收（不消耗重试）；
- 原子上限 + 同标题去重（并发安全）；
- 系统资源门阻止 dispatch（不消耗重试）；
- 单次 runtime/token 预算超限 → 退避重排而非直接失败；
- 闲时执行轮工具隔离。
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

from backend.data.off_peak_repository import OffPeakRepository
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    MAX_QUEUED_PER_SESSION,
    OffPeakQueueFullError,
    OffPeakStatus,
    is_off_peak_turn,
)
from backend.services import off_peak_service as off_peak_service_mod
from backend.services.off_peak_service import OffPeakService, off_peak_execution
from backend.tools.context import (
    ToolExecutionContext,
    reset_tool_context,
    set_tool_context,
)
from backend.tools.off_peak import EnqueueOffPeakTool

pytestmark = pytest.mark.unit

SESSION = "sess-rel-offpeak"


@pytest.fixture()
def service() -> OffPeakService:
    return OffPeakService(repo=OffPeakRepository())


class TestClaimLease:
    def test_claim_sets_lease_and_stale_recovery_keeps_retry(
        self, service: OffPeakService, setup_test_db: Any
    ) -> None:
        task = service.create_task(SESSION, "lease", "do it", IdleLevel.SHORT)
        claimed = service.repo.claim_due(IdleLevel.SHORT, limit=1)

        assert len(claimed) == 1
        claimed_task = claimed[0]
        assert claimed_task.status is OffPeakStatus.RUNNING
        assert claimed_task.claim_owner
        assert claimed_task.lease_expires_at is not None

        past_iso = datetime.fromtimestamp(
            time.time() - 60,
            timezone.utc,  # noqa: UP017 — py3.10 无 datetime.UTC
        ).isoformat()
        service.repo.db.get_connection().execute(
            "UPDATE off_peak_tasks SET lease_expires_at = ? WHERE task_id = ?",
            (past_iso, task.task_id),
        )
        service.repo.db.get_connection().commit()

        assert service.repo.recover_stale_claims() == 1
        recovered = service.repo.get(task.task_id)
        assert recovered is not None
        assert recovered.status is OffPeakStatus.QUEUED
        assert recovered.retry_count == 0
        assert recovered.claim_owner is None

    @pytest.mark.asyncio()
    async def test_lease_is_renewed_during_long_execution(
        self,
        service: OffPeakService,
        setup_test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """review H2：执行期间续约 lease，避免长任务被 stale 回收后重跑。"""
        service.create_task(SESSION, "long", "prompt", IdleLevel.SHORT)
        claimed = service.repo.claim_due(IdleLevel.SHORT, limit=1)[0]
        before = claimed.lease_expires_at
        observed: Dict[str, Any] = {}

        async def _executor(*_args: Any) -> str:
            await asyncio.sleep(0.2)
            current = service.repo.get(claimed.task_id)
            observed["lease"] = current.lease_expires_at if current else None
            return SESSION

        service.set_chat_executor(_executor)
        monkeypatch.setattr(
            off_peak_service_mod, "CLAIM_RENEW_INTERVAL_SECONDS", 0.05
        )

        await service._execute_task(claimed)  # noqa: SLF001

        assert observed["lease"] is not None
        assert observed["lease"] > before


class TestAtomicQueueLimit:
    def test_limit_is_enforced_and_dedupe_still_works(
        self, service: OffPeakService, setup_test_db: Any
    ) -> None:
        created = [
            service.create_task(
                SESSION, f"task-{i}", f"prompt-{i}", IdleLevel.SHORT,
                enforce_queue_limit=True,
            )
            for i in range(MAX_QUEUED_PER_SESSION)
        ]
        assert len(created) == MAX_QUEUED_PER_SESSION

        with pytest.raises(OffPeakQueueFullError):
            service.create_task(
                SESSION, "one-too-many", "prompt", IdleLevel.SHORT,
                enforce_queue_limit=True,
            )

        # 队列满时同内容（O11 内容键）重复提交仍走"最新胜"更新，而不是 409。
        touched = service.create_task(
            SESSION, "task-0-v2", "prompt-0", IdleLevel.SHORT,
            priority=5, enforce_queue_limit=True,
        )
        assert touched.task_id == created[0].task_id
        assert touched.prompt == "prompt-0"
        assert touched.priority == 5
        assert len(service.list_tasks(SESSION, status=OffPeakStatus.QUEUED)) == (
            MAX_QUEUED_PER_SESSION
        )


class TestResourceGate:
    @pytest.mark.asyncio()
    async def test_dispatch_skips_when_pressure_high(
        self, service: OffPeakService, setup_test_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        service.create_task(SESSION, "blocked", "prompt", IdleLevel.SHORT)
        monkeypatch.setattr(
            off_peak_service_mod, "is_resource_available", lambda: False
        )

        claimed = await service.dispatch_due_tasks(IdleLevel.SHORT, limit=1)

        assert claimed == []
        tasks = service.list_tasks(SESSION)
        assert tasks[0].status is OffPeakStatus.QUEUED
        assert tasks[0].retry_count == 0


class TestExecutionBudget:
    @pytest.mark.asyncio()
    async def test_runtime_budget_requeues_instead_of_failing(
        self, service: OffPeakService, setup_test_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        service.create_task(
            SESSION, "slow", "prompt", IdleLevel.SHORT,
            max_runtime_seconds=1,
        )

        async def _executor(*_args: Any) -> str:
            return SESSION

        async def _timeout(coro: Any, timeout: float) -> Any:
            coro.close()
            raise asyncio.TimeoutError()  # noqa: UP041 — py3.10 与内置 TimeoutError 不同

        service.set_chat_executor(_executor)
        monkeypatch.setattr(off_peak_service_mod.asyncio, "wait_for", _timeout)

        claimed = service.repo.claim_due(IdleLevel.SHORT, limit=1)
        await service._execute_task(claimed[0])  # noqa: SLF001

        task = service.repo.get(claimed[0].task_id)
        assert task is not None
        assert task.status is OffPeakStatus.QUEUED
        assert task.retry_count == 1
        assert "runtime budget exceeded" in (task.error or "")

    @pytest.mark.asyncio()
    async def test_token_budget_requeues_instead_of_failing(
        self, service: OffPeakService, setup_test_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        service.create_task(
            SESSION, "token-heavy", "prompt", IdleLevel.SHORT,
            max_tokens=10,
        )

        async def _executor(*_args: Any) -> str:
            return SESSION

        service.set_chat_executor(_executor)
        monkeypatch.setattr(
            OffPeakService, "_session_tokens_since", staticmethod(lambda *a: 100)
        )

        claimed = service.repo.claim_due(IdleLevel.SHORT, limit=1)
        await service._execute_task(claimed[0])  # noqa: SLF001

        task = service.repo.get(claimed[0].task_id)
        assert task is not None
        assert task.status is OffPeakStatus.QUEUED
        assert task.retry_count == 1
        assert "token budget exceeded" in (task.error or "")


class TestOffPeakTurnIsolation:
    def test_enqueue_tool_rejected_during_off_peak_turn(self) -> None:
        token = set_tool_context(
            ToolExecutionContext(
                session_id=SESSION,
                stream_id="stream-1",
                binding_generation=0,
                office_doc_scope=frozenset(),
            )
        )
        try:
            tool = EnqueueOffPeakTool(service_getter=lambda: MagicMock())
            with off_peak_execution():
                assert is_off_peak_turn() is True
                result = tool.execute(title="nested", prompt="should fail")
            assert result.success is False
            assert "闲时任务执行轮" in (result.error or "")
            assert is_off_peak_turn() is False
        finally:
            reset_tool_context(token)
