"""TEC M2 Verifier 闸门单元测试。

覆盖 ``GoalVerifier`` 的三条路径：
- LLM 判定 complete 且 confidence 高 → 完成成立（不否决）
- LLM 判定 incomplete 且 confidence >= 0.6 → 否决
- LLM 判定 incomplete 但 confidence < 0.6 → 弱判断不构成否决
- LLM 不可用 / 调用失败 → 回落启发式判定
- JSON 解析的容错：fenced / 带额外文字 / 置信度越界
- ``build_verifier_prompt`` 的审计清单构造

不依赖真实 LLM 端点，通过 monkeypatch ``complete_utility`` 控制返回值。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional
from unittest.mock import patch

import pytest

from backend.domain.autonomous_goals import (
    Checkpoint,
    CheckpointType,
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.services.checkpoint_manager import CheckpointReport, VerificationResult
from backend.services.goal_verifier import (
    VERIFIER_CONFIDENCE_THRESHOLD,
    VERIFIER_MAX_TOKENS,
    GoalVerifier,
    VerifierVerdict,
    _clamp_confidence,
    _parse_verdict,
    build_verifier_prompt,
    heuristic_complete,
)

# ── 测试桩辅助 ─────────────────────────────────────────────────────

def _make_checkpoint(checkpoint_id: str, description: str = "") -> Checkpoint:
    return Checkpoint(id=checkpoint_id, type=CheckpointType.FILE, description=description)


def _make_report(
    total: int = 2,
    passed: int = 2,
    progress: float = 100.0,
) -> CheckpointReport:
    results = [
        VerificationResult(
            checkpoint_id=f"cp-{i}",
            passed=i < passed,
            actual_value="ok" if i < passed else "",
            expected_value="ok",
        )
        for i in range(total)
    ]
    return CheckpointReport(
        total=total,
        passed=passed,
        failed=total - passed,
        pending=0,
        results=results,
        progress_percentage=progress,
    )


def _make_goal(checkpoints: Optional[List[Checkpoint]] = None) -> Goal:
    return Goal(
        id="goal-1",
        name="TEC M2 测试目标",
        description="验证 verifier 闸门行为",
        status=GoalStatus.RUNNING,
        checkpoints=checkpoints or [_make_checkpoint("cp-0")],
    )


# ── 启发式完成判定 ─────────────────────────────────────────────────

class TestHeuristicComplete:
    def test_all_pass(self):
        assert heuristic_complete(_make_report(2, 2, 100.0)) is True

    def test_partial_pass_above_95(self):
        assert heuristic_complete(_make_report(20, 19, 95.0)) is True

    def test_partial_pass_below_95(self):
        assert heuristic_complete(_make_report(10, 8, 80.0)) is False

    def test_zero_total_progress_decides(self):
        assert heuristic_complete(_make_report(0, 0, 96.0)) is True
        assert heuristic_complete(_make_report(0, 0, 94.0)) is False


# ── Verdict 语义 ─────────────────────────────────────────────────

class TestVerdictSemantics:
    def test_llm_complete_does_not_veto(self):
        verdict = VerifierVerdict(
            is_complete=True, confidence=0.9, source="llm", reasoning="ok"
        )
        assert verdict.vetoes() is False

    def test_llm_incomplete_with_high_confidence_vetoes(self):
        verdict = VerifierVerdict(
            is_complete=False,
            confidence=VERIFIER_CONFIDENCE_THRESHOLD + 0.1,
            source="llm",
            reasoning="evidence insufficient",
        )
        assert verdict.vetoes() is True

    def test_llm_incomplete_with_low_confidence_does_not_veto(self):
        verdict = VerifierVerdict(
            is_complete=False,
            confidence=VERIFIER_CONFIDENCE_THRESHOLD - 0.1,
            source="llm",
        )
        assert verdict.vetoes() is False

    def test_heuristic_source_never_vetoes(self):
        verdict = VerifierVerdict(
            is_complete=False, confidence=1.0, source="heuristic"
        )
        assert verdict.vetoes() is False

    def test_exact_threshold_vetoes(self):
        verdict = VerifierVerdict(
            is_complete=False,
            confidence=VERIFIER_CONFIDENCE_THRESHOLD,
            source="llm",
        )
        assert verdict.vetoes() is True


# ── JSON 解析容错 ─────────────────────────────────────────────────

class TestVerdictParsing:
    def _fallback(self) -> VerifierVerdict:
        return VerifierVerdict(is_complete=False, confidence=0.3, source="heuristic")

    def test_clean_json(self):
        verdict = _parse_verdict(
            '{"is_complete": true, "confidence": 0.9, "reasoning": "all good"}',
            fallback=self._fallback(),
        )
        assert verdict.is_complete is True
        assert verdict.confidence == 0.9
        assert verdict.reasoning == "all good"
        assert verdict.source == "llm"

    def test_fenced_json(self):
        verdict = _parse_verdict(
            '```json\n{"is_complete": false, "confidence": 0.7}\n```',
            fallback=self._fallback(),
        )
        assert verdict.is_complete is False
        assert verdict.confidence == 0.7
        assert verdict.source == "llm"

    def test_json_with_surrounding_text(self):
        verdict = _parse_verdict(
            'Here is the verdict:\n{"is_complete": false, "confidence": 0.8}\nDone.',
            fallback=self._fallback(),
        )
        assert verdict.is_complete is False
        assert verdict.source == "llm"

    def test_unparseable_falls_back(self):
        verdict = _parse_verdict("garbage text", fallback=self._fallback())
        # v57：解析失败独立来源（与调用失败分开计数）；is_complete 仍取启发式
        assert verdict.is_complete is False
        assert verdict.confidence == 0.0
        assert verdict.source == "parse-failed"

    def test_confidence_clamped_to_unit_interval(self):
        verdict = _parse_verdict(
            '{"is_complete": true, "confidence": 1.5}',
            fallback=self._fallback(),
        )
        assert verdict.confidence == 1.0

    def test_missing_confidence_defaults_to_half(self):
        verdict = _parse_verdict(
            '{"is_complete": false}',
            fallback=self._fallback(),
        )
        assert verdict.confidence == 0.5

    def test_blocked_checks_extracted(self):
        verdict = _parse_verdict(
            '{"is_complete": false, "confidence": 0.8, "blocked_checks": ["cp-3", "cp-7"]}',
            fallback=self._fallback(),
        )
        assert verdict.blocked_checks == ["cp-3", "cp-7"]


class TestClampConfidence:
    def test_within_range(self):
        assert _clamp_confidence(0.7) == 0.7

    def test_negative_clamps_to_zero(self):
        assert _clamp_confidence(-0.3) == 0.0

    def test_over_one_clamps_to_one(self):
        assert _clamp_confidence(5.0) == 1.0

    def test_unparseable_defaults_to_half(self):
        assert _clamp_confidence("not a number") == 0.5
        assert _clamp_confidence(None) == 0.5


# ── Prompt 构造 ─────────────────────────────────────────────────

class TestVerifierPrompt:
    def test_prompt_contains_target_and_checklist(self):
        checkpoints = [
            _make_checkpoint("cp-0", "实现功能 A"),
            _make_checkpoint("cp-1", "实现功能 B"),
        ]
        goal = _make_goal(checkpoints)
        report = _make_report(2, 1, 50.0)

        prompt = build_verifier_prompt(goal, report)

        assert goal.name in prompt
        assert goal.description in prompt
        assert "cp-0" in prompt
        assert "cp-1" in prompt
        assert "实现功能 A" in prompt
        assert "实现功能 B" in prompt
        assert "[通过]" in prompt
        assert "[未通过]" in prompt
        assert "判定规则" in prompt

    def test_prompt_mentions_recent_rounds(self):
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)  # noqa: UP017
        goal = _make_goal([_make_checkpoint("cp-1")])
        goal.current_round = 3
        goal.rounds = [
            ExecutionRound(
                round_number=i,
                started_at=now,
                tasks_executed=2,
                tasks_succeeded=2 if i > 1 else 0,
            )
            for i in range(1, 4)
        ]
        prompt = build_verifier_prompt(goal, _make_report())

        assert "第 1 轮" in prompt
        assert "第 3 轮" in prompt

    def test_empty_report_produces_placeholder(self):
        goal = _make_goal([])
        prompt = build_verifier_prompt(goal, _make_report(0, 0, 0.0))
        assert "没有检查点证据" in prompt


# ── GoalVerifier.verify 路径测试 ──────────────────────────────

_PATCH_TARGET = "backend.orchestration.llm_factory.complete_utility"


class TestGoalVerifierPaths:
    @pytest.mark.asyncio()
    async def test_llm_veto_overrides_heuristic_complete(self):
        goal = _make_goal()
        report = _make_report(1, 1, 100.0)

        async def fake_complete(prompt, **kwargs):
            return '{"is_complete": false, "confidence": 0.8}'

        verifier = GoalVerifier(llm_client="fake-client")
        with patch(_PATCH_TARGET, side_effect=fake_complete):
            verdict = await verifier.verify(goal, report)

        assert verdict.source == "llm"
        assert verdict.is_complete is False
        assert verdict.vetoes() is True

    @pytest.mark.asyncio()
    async def test_llm_confirms_complete_does_not_veto(self):
        goal = _make_goal()
        report = _make_report(1, 1, 100.0)

        async def fake_complete(prompt, **kwargs):
            return '{"is_complete": true, "confidence": 0.9}'

        verifier = GoalVerifier(llm_client="fake-client")
        with patch(_PATCH_TARGET, side_effect=fake_complete):
            verdict = await verifier.verify(goal, report)

        assert verdict.source == "llm"
        assert verdict.is_complete is True
        assert verdict.vetoes() is False

    @pytest.mark.asyncio()
    async def test_llm_failure_falls_back_to_heuristic(self):
        goal = _make_goal()
        report = _make_report(1, 1, 100.0)

        async def always_fail(prompt, **kwargs):
            raise RuntimeError("simulated LLM failure")

        verifier = GoalVerifier(llm_client="fake-client")
        with patch(_PATCH_TARGET, side_effect=always_fail):
            verdict = await verifier.verify(goal, report)

        # 两次尝试都失败 → 判定回落启发式（report passed/total == 1/1 → 完成），
        # 但 source 标记为 failed：调用方据此按 fail-closed 收口（拿不到 next_action）。
        assert verdict.source == "failed"
        assert verdict.is_complete is True
        assert verdict.blocked_checks == []

    @pytest.mark.asyncio()
    async def test_no_client_no_llm_available_falls_back(self):
        goal = _make_goal()
        report = _make_report(1, 0, 50.0)

        verifier = GoalVerifier(llm_client=None)

        # _build_client 也返回 None
        with patch.object(verifier, "_build_client", return_value=None):
            verdict = await verifier.verify(goal, report)

        assert verdict.source == "heuristic"
        assert verdict.is_complete is False

    @pytest.mark.asyncio()
    async def test_weak_llm_verdict_does_not_veto(self):
        goal = _make_goal()
        report = _make_report(1, 1, 100.0)

        async def weak_verdict(prompt, **kwargs):
            return '{"is_complete": false, "confidence": 0.3}'

        verifier = GoalVerifier(llm_client="fake-client")
        with patch(_PATCH_TARGET, side_effect=weak_verdict):
            verdict = await verifier.verify(goal, report)

        # 完成度 100% 但 LLM 说 incomplete + confidence 0.3 < 0.6 → 弱判断不否决
        assert verdict.source == "llm"
        assert verdict.vetoes() is False

    @pytest.mark.asyncio()
    async def test_build_client_overrides_max_tokens(self):
        """_build_client 把 max_tokens 覆盖成 verifier 专用值。"""
        from dataclasses import dataclass

        @dataclass
        class FakeConfig:
            max_tokens: int = 4096

        @dataclass
        class FakeClient:
            config: FakeConfig = None

        fake_client = FakeClient(config=FakeConfig(max_tokens=4096))
        verifier = GoalVerifier(max_tokens=VERIFIER_MAX_TOKENS)

        with patch(
            "backend.orchestration.llm_factory.build_utility_llm_client",
            return_value=fake_client,
        ):
            built = verifier._build_client()

        assert built is not None
        assert built.config.max_tokens == VERIFIER_MAX_TOKENS

    @pytest.mark.asyncio()
    async def test_build_client_returns_none_when_factory_returns_none(self):
        verifier = GoalVerifier()
        with patch(
            "backend.orchestration.llm_factory.build_utility_llm_client",
            return_value=None,
        ):
            assert verifier._build_client() is None
