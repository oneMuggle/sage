"""编排降级上下文（downgrade_context）单元测试。

覆盖会话 0129a189 复盘 P0-1：
- ``build_downgrade_fact_block`` —— 预检产出（澄清/侦察事实/未检查/事实账本）→ 注入块；
- ``build_decompose_retry_context`` —— 拆解重试反馈上下文；
- ``apply_downgrade_facts`` —— 降级进度事件（decompose skipped + 文案，不静默）；
- ``retry_single_task_decomposition`` —— 重试一次拆解 + fail-open。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from backend.orchestration.downgrade_context import (
    build_decompose_retry_context,
    build_downgrade_fact_block,
)


async def _noop_emit(_event: dict) -> None:
    return None


class TestBuildDowngradeFactBlock:
    def test_empty_inputs_return_empty_string(self):
        assert build_downgrade_fact_block(None, None) == ""
        assert build_downgrade_fact_block({}, None) == ""
        # 非 dict 输入容错（fail-open）
        assert build_downgrade_fact_block("bad", "bad") == ""  # type: ignore[arg-type]

    def test_clarifications_and_scout_facts_included(self):
        block = build_downgrade_fact_block(
            {
                "clarifications": ["问: 关注哪些方面？\n用户已回答:\n- 性能"],
                "scout_facts": "## 相关文件\n- backend/main.py — 入口",
            },
            {"facts": [], "sections": []},
        )
        assert "编排预检产出" in block
        assert "用户澄清结论" in block
        assert "关注哪些方面" in block
        assert "backend/main.py — 入口" in block

    def test_sections_fallback_and_unchecked(self):
        block = build_downgrade_fact_block(
            {},
            {
                "sections": [
                    {
                        "title": "相关文件",
                        "items": [
                            {"text": "后端单体入口", "source": "backend/main.py"}
                        ],
                    },
                    {
                        "title": "关键事实",
                        "items": [
                            {"text": "版本 0.4.9-alpha.88", "source": "package.json"}
                        ],
                    },
                ],
                "unchecked": [{"text": "未运行构建/测试", "source": ""}],
            },
        )
        assert "相关文件" in block
        assert "后端单体入口" in block
        assert "来源: backend/main.py" in block
        assert "未检查范围" in block
        assert "未运行构建/测试" in block

    def test_fact_context_fallback_when_no_scout(self):
        block = build_downgrade_fact_block(
            {"fact_context": "- 项目.version = 0.4.9"}
        )
        assert "事实账本" in block
        assert "项目.version" in block

    def test_scout_raw_does_not_duplicate_unchecked(self):
        # scout 原文已含「未检查」小节 → 不再重复渲染 scout_detail.unchecked
        block = build_downgrade_fact_block(
            {"scout_facts": "## 关键事实\n- 事实A\n\n## 未检查\n- 未查依赖"},
            {"unchecked": [{"text": "未查依赖CVE", "source": ""}]},
        )
        assert "事实A" in block
        assert "未查依赖CVE" not in block

    def test_max_chars_truncates(self):
        block = build_downgrade_fact_block(
            {"scout_facts": "x" * 10_000}, None, max_chars=500
        )
        assert len(block) <= 500
        assert block.endswith("…（预检事实已截断）")


class TestRetryContext:
    def test_retry_context_preserves_keys_and_adds_feedback(self):
        ctx = build_decompose_retry_context(
            {"scout_facts": "F", "clarifications": ["Q"]}
        )
        assert ctx["scout_facts"] == "F"
        assert ctx["clarifications"] == ["Q"]
        feedback = ctx["decompose_feedback"]
        assert "2–" in feedback
        assert "1 个任务" in feedback

    def test_retry_context_handles_none(self):
        ctx = build_decompose_retry_context(None)
        assert "decompose_feedback" in ctx


@pytest.mark.asyncio()
async def test_apply_downgrade_facts_emits_progress_and_returns_block():
    from backend.orchestration.downgrade_context import apply_downgrade_facts

    events: list = []

    async def emit(event: dict) -> None:
        events.append(event)

    block = await apply_downgrade_facts(
        emit,
        {"scout_facts": "S-FACT", "clarifications": ["C1"]},
        None,
        plan_task_count=1,
    )
    assert "S-FACT" in block
    progress = [e for e in events if e.get("state") == "plan_progress"]
    assert progress, "降级必须推送 plan_progress 事件（不静默）"
    payload = progress[-1]["plan_progress"]
    assert payload["stage"] == "decompose"
    assert payload["status"] == "skipped"
    assert payload["kind"] == "skip_reason"
    assert "降级" in payload["text"]
    assert "已注入" in payload["text"]


@pytest.mark.asyncio()
async def test_apply_downgrade_facts_no_facts_still_emits():
    from backend.orchestration.downgrade_context import apply_downgrade_facts

    events: list = []

    async def emit(event: dict) -> None:
        events.append(event)

    block = await apply_downgrade_facts(emit, {}, None, plan_task_count=1)
    assert block == ""
    progress = [e for e in events if e.get("state") == "plan_progress"]
    assert progress
    assert "降级" in progress[-1]["plan_progress"]["text"]
    assert "已注入" not in progress[-1]["plan_progress"]["text"]


@pytest.mark.asyncio()
async def test_retry_single_task_decomposition_passes_feedback_and_returns_tasks():
    from backend.orchestration.downgrade_context import (
        retry_single_task_decomposition,
    )

    captured: dict = {}

    async def fake_decompose(message, context=None, progress=None):
        captured["context"] = context
        return type("Plan", (), {"tasks": ["t1", "t2"]})()

    with patch("backend.orchestration.planner.Planner") as MockPlanner:
        MockPlanner.return_value.decompose_request = fake_decompose
        tasks = await retry_single_task_decomposition(
            _noop_emit, "msg", {"scout_facts": "F"}
        )

    assert tasks == ["t1", "t2"]
    assert "decompose_feedback" in captured["context"]
    assert captured["context"]["scout_facts"] == "F"


@pytest.mark.asyncio()
async def test_retry_single_task_decomposition_fail_open():
    from backend.orchestration.downgrade_context import (
        retry_single_task_decomposition,
    )

    with patch("backend.orchestration.planner.Planner") as MockPlanner:
        MockPlanner.return_value.decompose_request = AsyncMock(
            side_effect=RuntimeError("boom")
        )
        result = await retry_single_task_decomposition(
            _noop_emit, "msg", {"scout_facts": "F"}
        )

    assert result is None
