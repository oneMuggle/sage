"""Wave 3 B1 — run_review 模块化：验证环逻辑与 ChatDispatcher 解耦。"""
from unittest.mock import MagicMock

import pytest

from backend.orchestration.review import (
    build_plan_verification,
    parse_assertions,
    run_review,
)


def test_parse_assertions_module_function():
    """parse_assertions 从 dispatcher 搬出，行为不变。"""
    raw = "[FACT] 事实一 (confidence: 0.9)\n[GARBAGE] 无效行\n[NEGATIVE_EVIDENCE] 反例 (confidence: 0.8)"
    assertions = parse_assertions(raw)
    assert len(assertions) == 2
    assert assertions[0].type.value == "fact"
    assert assertions[1].confidence == 0.8


@pytest.mark.asyncio()
async def test_run_review_success_path():
    """reviewer 成功 → verdict/block/assertion_count；emit 回调被调。"""
    emitted = []

    async def fake_run_lane(executor, lane, agent_id):
        return {"status": "succeeded", "result": {"output": "[FACT] 复核通过 (confidence: 0.9)"}}

    import backend.orchestration.review as review_mod

    orig = review_mod.run_lane_with_retry
    review_mod.run_lane_with_retry = fake_run_lane
    try:
        outcome = await run_review(
            run_id="r1",
            aggregated="聚合内容",
            task_registry=MagicMock(),
            lane_registry=MagicMock(),
            event_recorder=MagicMock(),
            llm_config={"model": "x"},
            emit_review=lambda *a: emitted.append(a),
        )
    finally:
        review_mod.run_lane_with_retry = orig
    assert outcome["verdict"] == "pass"
    assert outcome["assertion_count"] == 1
    assert outcome["assertions"][0]["type"] == "fact"
    assert "复核结果" in outcome["block"]
    assert emitted  # emit_review 被调用


class TestPlanVerification:
    def test_pass_maps_to_pass_with_evidence(self):
        verification = build_plan_verification(
            {
                "verdict": "pass",
                "assertion_count": 4,
                "assertions": [
                    {"statement": "A"},
                    {"statement": "B"},
                    {"statement": "C"},
                    {"statement": "D"},
                ],
            }
        )

        assert verification["status"] == "PASS"
        assert verification["reason"] == "passed"
        assert verification["failed_count"] == 0
        assert verification["evidence"] == ["A", "B", "C"]
        assert verification["at"] > 0

    def test_fail_with_assertions_maps_to_fail(self):
        """2026-12-06 语义修正：「有证据但未过」就是 FAIL，不是 PARTIAL。"""
        verification = build_plan_verification(
            {
                "verdict": "fail",
                "assertion_count": 2,
                "assertions": [
                    {"type": "negative_evidence", "statement": "X", "confidence": 0.9},
                    {"type": "fact", "statement": "Y", "confidence": 0.8},
                ],
            }
        )

        assert verification["status"] == "FAIL"
        assert verification["reason"] == "assertions_failed"
        # 失败数只数高置信 NEGATIVE_EVIDENCE，不是断言总数。
        assert verification["failed_count"] == 1
        # 失败证据优先，FACT 补位。
        assert verification["evidence"] == ["X", "Y"]

    def test_fail_evidence_prioritizes_negative_even_when_not_first(self):
        verification = build_plan_verification(
            {
                "verdict": "fail",
                "assertion_count": 4,
                "assertions": [
                    {"type": "fact", "statement": "A", "confidence": 0.9},
                    {"type": "negative_evidence", "statement": "B", "confidence": 0.8},
                    {"type": "fact", "statement": "C", "confidence": 0.7},
                    {"type": "fact", "statement": "D", "confidence": 0.6},
                ],
            }
        )

        assert verification["status"] == "FAIL"
        assert verification["failed_count"] == 1
        assert verification["evidence"] == ["B", "A", "C"]

    def test_fail_without_assertions_maps_to_partial(self):
        """无断言的 fail 意味着「无法验证」→ PARTIAL（UnknownNotChecked）。"""
        verification = build_plan_verification(
            {"verdict": "fail", "assertion_count": 0, "assertions": []}
        )

        assert verification["status"] == "PARTIAL"
        assert verification["reason"] == "no_assertions"
        assert verification["failed_count"] == 0
        assert verification["evidence"] == []
