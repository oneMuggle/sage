"""Goal 生命周期 P2（G15）单元测试：收尾回合。

覆盖：
- G15 ``goal_wrapup``：prompt 构建（检查点 / 轮次 / 契约 / 空证据兜底）、
  ``append_wrapup``（空 narrative / 预留 LLM 节空间 / 超长截断）、
  ``GoalWrapup.summarize`` fail-open（成功清理去围栏 / 异常 / 空输出 /
  超时 / 无端点 / 默认客户端失败退回兜底）；
- G15 服务接线：注入 stub wrapup —— 待验收与完成两分支的 delivery_summary
  带 ``### 收尾总结（LLM）`` 节；wrapup 抛异常仍正常收口；wrapup=None 跳过。
"""

from __future__ import annotations

from typing import Any, Optional

import pytest

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    Checkpoint,
    CheckpointType,
    ExecutionRound,
    Goal,
    GoalContract,
    GoalStatus,
)
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_service import GoalService
from backend.services.goal_wrapup import (
    DELIVERY_SUMMARY_LIMIT,
    WRAPUP_MAX_CHARS,
    WRAPUP_SECTION_TITLE,
    GoalWrapup,
    append_wrapup,
    build_wrapup_prompt,
)
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit


# ─── 夹具（仿 test_goal_wait 的桩）─────────────────────────────────


class _FakeCheckpoints:
    async def verify_all(self, checkpoints: Any) -> CheckpointReport:
        return CheckpointReport(
            total=0,
            passed=0,
            failed=0,
            pending=0,
            results=[],
            progress_percentage=0.0,
        )


class _FakeWindow:
    def should_execute_now(self, goal: Any) -> bool:
        return True

    def get_next_execution_time(self, goal: Any) -> Any:
        return utc_now()


class _StubRoundService(GoalService):
    async def execute_round(self, goal_id: str) -> ExecutionRound:  # noqa: D401
        now = utc_now()
        return ExecutionRound(
            round_number=1,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=1,
        )


def _service(wrapup: Any = None) -> GoalService:
    return _StubRoundService(
        goal_repository=GoalRepository(),
        checkpoint_manager=_FakeCheckpoints(),
        time_window_manager=_FakeWindow(),
        goal_wrapup=wrapup,
    )


def _report(total: int = 2, passed: int = 2, pct: float = 100.0) -> CheckpointReport:
    return CheckpointReport(
        total=total,
        passed=passed,
        failed=total - passed,
        pending=0,
        results=[],
        progress_percentage=pct,
    )


class _StubWrapup:
    """可控收尾总结桩（与 GoalWrapup.summarize 同接口）。"""

    def __init__(self, text: Optional[str] = "本轮完成了所有交付", boom: bool = False) -> None:
        self._text = text
        self._boom = boom
        self.calls: list = []

    async def summarize(
        self,
        goal: Any,
        checkpoint_report: Any,
        base_summary: str,
    ) -> Optional[str]:
        self.calls.append((goal.id, base_summary))
        if self._boom:
            raise RuntimeError("wrapup boom")
        return self._text


# ─── G15：goal_wrapup 纯函数 ────────────────────────────────────────


class TestWrapupPrompt:
    def test_prompt_includes_goal_evidence(self):
        cp_pass = Checkpoint(
            id="c1", type=CheckpointType.FILE, description="README 已更新",
            file_path="README.md", verified=True,
        )
        cp_fail = Checkpoint(
            id="c2", type=CheckpointType.COMMAND, description="pytest 全绿",
            verification_command="pytest", verified=False,
        )
        round_result = ExecutionRound(
            round_number=2, started_at=utc_now(), completed_at=utc_now(),
            tasks_executed=3, tasks_succeeded=2,
        )
        goal = Goal(
            id="g", name="整理文档", description="把 README 整理好",
            current_round=2, total_tokens_used=1234,
            checkpoints=[cp_pass, cp_fail], rounds=[round_result],
            contract=GoalContract(
                outcome="README 完成", verification="pytest -q",
                stop_when="验收标准达成",
            ),
        )
        prompt = build_wrapup_prompt(
            goal, _report(total=2, passed=1, pct=50.0), "### 交付摘要\n- 完成度 50%"
        )
        assert "- 名称：整理文档" in prompt
        assert "[通过] README 已更新" in prompt
        assert "[未通过] pytest 全绿" in prompt
        assert "第 2 轮：任务成功 2/3" in prompt
        assert "- 停止条件：验收标准达成" in prompt
        assert "- 验收标准：pytest -q" in prompt
        assert "50.0%（通过 1/2）" in prompt
        assert "### 交付摘要" in prompt

    def test_prompt_falls_back_when_no_evidence(self):
        goal = Goal(id="g", name="n", description="d")
        prompt = build_wrapup_prompt(goal, _report(total=0, passed=0, pct=0.0), "")
        assert "该目标没有配置检查点" in prompt
        assert "尚无历史轮次" in prompt
        assert "停止条件" not in prompt


class TestAppendWrapup:
    def test_empty_narrative_returns_base(self):
        assert append_wrapup("### 交付摘要", None) == "### 交付摘要"
        assert append_wrapup("### 交付摘要", "   ") == "### 交付摘要"

    def test_appends_section_after_base(self):
        result = append_wrapup("### 交付摘要\n- 完成", "本轮完成了交付")
        assert result.startswith("### 交付摘要")
        assert result.endswith(f"{WRAPUP_SECTION_TITLE}\n本轮完成了交付")

    def test_long_base_keeps_wrapup_section(self):
        base = "x" * (DELIVERY_SUMMARY_LIMIT + 500)
        result = append_wrapup(base, "总结尾巴")
        assert len(result) <= DELIVERY_SUMMARY_LIMIT
        assert WRAPUP_SECTION_TITLE in result
        assert "总结尾巴" in result

    def test_empty_base_returns_section_only(self):
        result = append_wrapup("", "只有总结")
        assert result == f"{WRAPUP_SECTION_TITLE}\n只有总结"

    def test_oversized_narrative_still_bounded(self):
        result = append_wrapup("base", "y" * (DELIVERY_SUMMARY_LIMIT + 100))
        assert len(result) <= DELIVERY_SUMMARY_LIMIT


class TestGoalWrapupSummarize:
    @pytest.mark.asyncio()
    async def test_success_cleans_fences_and_whitespace(self, monkeypatch):
        async def fake_complete(prompt, *, task_type="classification", llm_client=None):  # noqa: ARG001
            return "```markdown\n  收尾   总结内容  \n```"

        monkeypatch.setattr(
            "backend.orchestration.llm_factory.complete_utility", fake_complete
        )
        wrapup = GoalWrapup(llm_client=object())
        out = await wrapup.summarize(
            Goal(id="g", name="n", description="d"), _report(), "base"
        )
        assert out == "收尾 总结内容"

    @pytest.mark.asyncio()
    async def test_empty_output_returns_none(self, monkeypatch):
        async def fake_complete(prompt, *, task_type="classification", llm_client=None):  # noqa: ARG001
            return "   ```   "

        monkeypatch.setattr(
            "backend.orchestration.llm_factory.complete_utility", fake_complete
        )
        wrapup = GoalWrapup(llm_client=object())
        assert (
            await wrapup.summarize(Goal(id="g", name="n", description="d"), _report(), "b")
            is None
        )

    @pytest.mark.asyncio()
    async def test_injected_client_error_returns_none(self, monkeypatch):
        async def fake_complete(prompt, *, task_type="classification", llm_client=None):  # noqa: ARG001
            raise RuntimeError("llm down")

        monkeypatch.setattr(
            "backend.orchestration.llm_factory.complete_utility", fake_complete
        )
        wrapup = GoalWrapup(llm_client=object())
        assert (
            await wrapup.summarize(Goal(id="g", name="n", description="d"), _report(), "b")
            is None
        )

    @pytest.mark.asyncio()
    async def test_default_client_failure_falls_back_once(self, monkeypatch):
        calls: list = []

        async def fake_complete(prompt, *, task_type="classification", llm_client=None):  # noqa: ARG001
            calls.append(llm_client)
            if llm_client is not None:
                raise RuntimeError("primary down")
            return "兜底总结"

        monkeypatch.setattr(
            "backend.orchestration.llm_factory.complete_utility", fake_complete
        )
        monkeypatch.setattr(GoalWrapup, "_build_client", lambda self: object())
        wrapup = GoalWrapup()
        out = await wrapup.summarize(
            Goal(id="g", name="n", description="d"), _report(), "b"
        )
        assert out == "兜底总结"
        assert len(calls) == 2
        assert calls[0] is not None
        assert calls[1] is None

    @pytest.mark.asyncio()
    async def test_timeout_returns_none(self, monkeypatch):
        import asyncio

        async def fake_complete(prompt, *, task_type="classification", llm_client=None):  # noqa: ARG001
            await asyncio.sleep(5.0)
            return "迟到的总结"

        monkeypatch.setattr(
            "backend.orchestration.llm_factory.complete_utility", fake_complete
        )
        wrapup = GoalWrapup(llm_client=object(), timeout_seconds=0.05)
        assert (
            await wrapup.summarize(Goal(id="g", name="n", description="d"), _report(), "b")
            is None
        )

    @pytest.mark.asyncio()
    async def test_no_endpoint_returns_none_without_call(self, monkeypatch):
        async def fake_complete(prompt, *, task_type="classification", llm_client=None):  # noqa: ARG001
            raise AssertionError("不应被调用")

        monkeypatch.setattr(
            "backend.orchestration.llm_factory.complete_utility", fake_complete
        )
        monkeypatch.setattr(GoalWrapup, "_build_client", lambda self: None)
        wrapup = GoalWrapup()
        assert (
            await wrapup.summarize(Goal(id="g", name="n", description="d"), _report(), "b")
            is None
        )

    def test_clean_wrapup_clips_length(self):
        from backend.services.goal_wrapup import _clean_wrapup

        clipped = _clean_wrapup("x" * (WRAPUP_MAX_CHARS + 100))
        assert len(clipped) == WRAPUP_MAX_CHARS + 1
        assert clipped.endswith("…")


# ─── G15：服务接线（stub wrapup 注入）──────────────────────────────


class TestServiceCompleteWithWrapup:
    @pytest.mark.asyncio()
    async def test_awaiting_acceptance_includes_wrapup_section(self, setup_test_db):
        wrapup = _StubWrapup("收尾：交付了 README 与测试")
        svc = _service(wrapup=wrapup)
        goal = await svc.create_goal(
            name="g", description="d", require_acceptance=True
        )
        goal.status = GoalStatus.RUNNING
        goal.current_round = 1
        outcome = await svc._complete_or_await_acceptance(
            goal, goal.id, int(goal.revision), _report()
        )
        assert outcome == "awaiting_acceptance"
        assert "交付摘要" in goal.delivery_summary
        assert WRAPUP_SECTION_TITLE in goal.delivery_summary
        assert "收尾：交付了 README 与测试" in goal.delivery_summary
        assert wrapup.calls
        assert wrapup.calls[0][0] == goal.id

    @pytest.mark.asyncio()
    async def test_completed_persists_wrapup_summary(self, setup_test_db):
        svc = _service(wrapup=_StubWrapup("完成总结文本"))
        goal = await svc.create_goal(name="g", description="d")
        goal.status = GoalStatus.RUNNING
        outcome = await svc._complete_or_await_acceptance(
            goal, goal.id, int(goal.revision), _report()
        )
        assert outcome == "completed"
        reloaded = GoalRepository().get(goal.id)
        assert reloaded.status is GoalStatus.COMPLETED
        assert WRAPUP_SECTION_TITLE in reloaded.delivery_summary
        assert "完成总结文本" in reloaded.delivery_summary

    @pytest.mark.asyncio()
    async def test_wrapup_exception_still_completes_with_base_summary(
        self, setup_test_db
    ):
        svc = _service(wrapup=_StubWrapup(boom=True))
        goal = await svc.create_goal(name="g", description="d")
        goal.status = GoalStatus.RUNNING
        outcome = await svc._complete_or_await_acceptance(
            goal, goal.id, int(goal.revision), _report()
        )
        assert outcome == "completed"
        assert "交付摘要" in goal.delivery_summary
        assert WRAPUP_SECTION_TITLE not in goal.delivery_summary

    @pytest.mark.asyncio()
    async def test_wrapup_none_skips_summarize(self, setup_test_db):
        svc = _service()
        svc.wrapup = None
        goal = await svc.create_goal(name="g", description="d")
        goal.status = GoalStatus.RUNNING
        outcome = await svc._complete_or_await_acceptance(
            goal, goal.id, int(goal.revision), _report()
        )
        assert outcome == "completed"
        assert "交付摘要" in goal.delivery_summary
        assert WRAPUP_SECTION_TITLE not in goal.delivery_summary
