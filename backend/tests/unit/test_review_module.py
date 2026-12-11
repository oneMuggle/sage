"""Wave 3 B1 — run_review 模块化：验证环逻辑与 ChatDispatcher 解耦。"""
from unittest.mock import MagicMock

import pytest

from backend.orchestration.report_schema import Assertion, AssertionType
from backend.orchestration.review import (
    build_plan_verification,
    build_review_block,
    compute_verdict,
    parse_assertions,
    partition_assertions,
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


class TestUnknownNotChecked:
    """「未检查 / 无法核实」与「已检查未通过」必须分开（负证据二态）。"""

    def test_parse_assertions_accepts_unknown_not_checked(self):
        assertions = parse_assertions(
            "[UNKNOWN_NOT_CHECKED] 未检查集成测试 (confidence: 0.4)\n[FACT] 已核实 (confidence: 0.9)"
        )
        assert len(assertions) == 2
        assert assertions[0].type == AssertionType.UNKNOWN_NOT_CHECKED
        assert assertions[0].confidence == 0.4

    def test_compute_verdict_all_unknown_fails(self):
        """只有「没查」不能算通过（防假 PASS）。"""
        assertions = parse_assertions("[UNKNOWN_NOT_CHECKED] 边界未覆盖 (confidence: 0.9)")
        assert compute_verdict(assertions) == "fail"

    def test_compute_verdict_unknown_mixed_with_fact_passes(self):
        """task 级保持二值：混合场景不因「未检查」直接判失败。"""
        assertions = parse_assertions(
            "[FACT] 已核实 (confidence: 0.9)\n[UNKNOWN_NOT_CHECKED] 边界未覆盖 (confidence: 0.9)"
        )
        assert compute_verdict(assertions) == "pass"

    def test_partition_assertions_splits_three_ways(self):
        partition = partition_assertions(
            [
                Assertion(AssertionType.FACT, "事实", 0.9),
                Assertion(AssertionType.NEGATIVE_EVIDENCE, "真失败", 0.9),
                Assertion(AssertionType.NEGATIVE_EVIDENCE, "低置信负证据", 0.4),
                Assertion(AssertionType.UNKNOWN_NOT_CHECKED, "未检查", 0.8),
            ]
        )
        assert [a.statement for a in partition.failed] == ["真失败"]
        assert [a.statement for a in partition.not_checked] == ["未检查"]
        assert [a.statement for a in partition.others] == ["事实", "低置信负证据"]

    def test_plan_verification_unknown_maps_to_partial_not_checked(self):
        """verdict=pass 但含未检查项 → PARTIAL(not_checked)，不再假 PASS。"""
        verification = build_plan_verification(
            {
                "verdict": "pass",
                "assertion_count": 2,
                "assertions": [
                    {"type": "fact", "statement": "A", "confidence": 0.9},
                    {"type": "unknown_not_checked", "statement": "B", "confidence": 0.6},
                ],
            }
        )

        assert verification["status"] == "PARTIAL"
        assert verification["reason"] == "not_checked"
        assert verification["not_checked_count"] == 1
        assert verification["failed_count"] == 0
        # 未检查项优先展示 —— 用户先看到「哪些没验」。
        assert verification["evidence"] == ["B", "A"]

    def test_plan_verification_negative_evidence_beats_unknown(self):
        """真负证据优先：存在失败项时仍是 FAIL（不是 PARTIAL）。"""
        verification = build_plan_verification(
            {
                "verdict": "fail",
                "assertion_count": 2,
                "assertions": [
                    {"type": "unknown_not_checked", "statement": "B", "confidence": 0.6},
                    {"type": "negative_evidence", "statement": "A", "confidence": 0.9},
                ],
            }
        )

        assert verification["status"] == "FAIL"
        assert verification["reason"] == "assertions_failed"
        assert verification["failed_count"] == 1
        assert verification["not_checked_count"] == 1
        assert verification["evidence"] == ["A", "B"]

    def test_plan_verification_without_unknown_keeps_not_checked_count_zero(self):
        verification = build_plan_verification(
            {
                "verdict": "pass",
                "assertion_count": 1,
                "assertions": [{"type": "fact", "statement": "A", "confidence": 0.9}],
            }
        )

        assert verification["status"] == "PASS"
        assert verification["not_checked_count"] == 0

    def test_plan_verification_evidence_accepts_assertion_objects(self):
        """run_review 直传 Assertion 对象时 evidence 提取不能静默为空。"""
        verification = build_plan_verification(
            {
                "verdict": "pass",
                "assertion_count": 2,
                "assertions": [
                    Assertion(AssertionType.FACT, "对象断言甲", 0.9),
                    Assertion(AssertionType.FACT, "对象断言乙", 0.8),
                ],
            }
        )

        assert verification["status"] == "PASS"
        assert verification["evidence"] == ["对象断言甲", "对象断言乙"]


class TestBuildReviewBlockWording:
    """复核回显文案必须与三态裁决一致（2026-12-07 review 修复）。"""

    def test_fail_with_real_negative_evidence(self):
        block = build_review_block("fail", 2, failed_count=1, not_checked_count=1)
        assert "NEGATIVE_EVIDENCE" in block
        assert "请修复" in block

    def test_fail_with_only_not_checked_asks_to_investigate(self):
        block = build_review_block("fail", 2, not_checked_count=2)
        assert "未检查" in block
        assert "补查" in block
        assert "请修复" not in block

    def test_fail_without_assertions_mentions_missing_assertions(self):
        block = build_review_block("fail", 0, note="reviewer 未产出任何可解析 assertion")
        assert "无可解析 assertion" in block

    def test_pass_with_not_checked_is_partial_wording(self):
        block = build_review_block("pass", 3, not_checked_count=1)
        assert "部分通过" in block
        assert "全部断言通过" not in block

    def test_pass_all_checked(self):
        block = build_review_block("pass", 3)
        assert "全部断言通过" in block


def test_plan_verification_evidence_capped_and_truncated():
    """P1-6：evidence brief 硬上限（≤3 条 / 单条 ≤200 字符）。"""
    assertions = [
        {"statement": "x" * 500, "type": "negative_evidence", "confidence": 0.9},
        {"statement": "b", "type": "negative_evidence", "confidence": 0.9},
        {"statement": "c", "type": "negative_evidence", "confidence": 0.9},
        {"statement": "d", "type": "negative_evidence", "confidence": 0.9},
    ]
    record = build_plan_verification(
        {"verdict": "fail", "assertion_count": 4, "assertions": assertions}
    )
    assert record["failed_count"] == 4
    assert len(record["evidence"]) <= 3
    assert all(len(item) <= 200 for item in record["evidence"])


def test_plan_verification_passes_gate_through():
    """P1-6：确定性门禁来源标记随验证记录透传。"""
    record = build_plan_verification(
        {
            "verdict": "fail",
            "assertion_count": 1,
            "assertions": [
                {"statement": "s", "type": "negative_evidence", "confidence": 0.9}
            ],
            "gate": "deterministic",
        }
    )
    assert record["gate"] == "deterministic"


@pytest.mark.asyncio()
async def test_run_review_truncates_raw_output(monkeypatch):
    """P1-6：reviewer 原始输出解析前截断到 MAX_REVIEW_OUTPUT_CHARS。"""
    import backend.orchestration.review as review_mod
    from backend.orchestration.review import MAX_REVIEW_OUTPUT_CHARS

    captured = {}

    def fake_parse(raw):
        captured["len"] = len(raw)
        return []

    async def fake_run_lane(executor, lane, agent_id):
        return {
            "status": "succeeded",
            "result": {"output": "x" * (MAX_REVIEW_OUTPUT_CHARS + 500)},
        }

    monkeypatch.setattr(review_mod, "parse_assertions", fake_parse)
    monkeypatch.setattr(review_mod, "run_lane_with_retry", fake_run_lane)
    await run_review(
        run_id="r-cap",
        aggregated="a",
        task_registry=MagicMock(),
        lane_registry=MagicMock(),
        event_recorder=MagicMock(),
        llm_config={"model": "x"},
    )
    assert captured["len"] == MAX_REVIEW_OUTPUT_CHARS


@pytest.mark.asyncio()
async def test_run_review_passes_policy_root_and_readonly_runner(monkeypatch):
    """P1-6：policy_root 落 Task.parameters.workspace_dir；runner 只读构造。"""
    import backend.orchestration.review as review_mod

    task_registry = MagicMock()
    runner_cls = MagicMock(return_value=MagicMock())

    async def fake_run_lane(executor, lane, agent_id):
        return {
            "status": "succeeded",
            "result": {"output": "[FACT] ok (confidence: 0.9)"},
        }

    monkeypatch.setattr(review_mod, "SubagentRunner", runner_cls)
    monkeypatch.setattr(review_mod, "run_lane_with_retry", fake_run_lane)
    await run_review(
        run_id="r-ws",
        aggregated="a",
        task_registry=task_registry,
        lane_registry=MagicMock(),
        event_recorder=MagicMock(),
        llm_config={"model": "x"},
        policy_root="/tmp/orch-workspace",
    )
    created_task = task_registry.create_task.call_args[0][0]
    assert created_task.parameters["workspace_dir"] == "/tmp/orch-workspace"
    runner_cls.assert_called_once()
    assert runner_cls.call_args.kwargs.get("readonly") is True
