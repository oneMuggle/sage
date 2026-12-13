"""计划级确定性验证门禁单测（P1-6，2026-12-11）。"""
from backend.orchestration.plan_verify_gate import (
    MAX_EVIDENCE_ITEM_CHARS,
    MAX_EVIDENCE_ITEMS,
    build_deterministic_block,
    cap_evidence,
    deterministic_plan_verdict,
)


def _state(task_id="t1", status="done", output="产出", error=None):
    return {
        "task_id": task_id,
        "status": status,
        "output": output,
        "error": error,
    }


# ---------------------------------------------------------------------------
# cap_evidence
# ---------------------------------------------------------------------------


def test_cap_evidence_drops_blank_and_truncates_items():
    long_text = "x" * (MAX_EVIDENCE_ITEM_CHARS + 50)
    capped = cap_evidence(["", "  ", "ok", long_text])
    assert capped[0] == "ok"
    assert capped[1].endswith("…")
    assert len(capped[1]) == MAX_EVIDENCE_ITEM_CHARS


def test_cap_evidence_item_and_total_caps():
    capped = cap_evidence([f"item{i}" for i in range(10)])
    assert len(capped) == MAX_EVIDENCE_ITEMS
    total = cap_evidence(
        ["a" * 300, "b" * 300], max_item_chars=400, max_total_chars=500
    )
    assert total == ["a" * 300]  # 第二条会超总长 → 丢弃


# ---------------------------------------------------------------------------
# deterministic_plan_verdict
# ---------------------------------------------------------------------------


def test_failed_task_yields_fail_tasks_failed():
    verdict = deterministic_plan_verdict(
        [_state("t1", "done"), _state("t2", "failed", output=None, error="boom")],
        now_ms=123,
    )
    assert verdict is not None
    assert verdict["status"] == "FAIL"
    assert verdict["reason"] == "tasks_failed"
    assert verdict["failed_count"] == 1
    assert verdict["gate"] == "deterministic"
    assert verdict["at"] == 123
    assert verdict["evidence"] == ["[t2] failed: boom"]


def test_cancelled_counts_as_failure():
    verdict = deterministic_plan_verdict(
        [_state("t1", "cancelled", output=None)]
    )
    assert verdict is not None
    assert verdict["failed_count"] == 1
    assert verdict["reason"] == "tasks_failed"


def test_skipped_alone_is_not_hard_failure():
    """用户单步跳过 / 级联 skip 不硬判负（级联上游 failed 自身会命中）。"""
    assert deterministic_plan_verdict([_state("t1", "skipped", output=None)]) is None


def test_evidence_capped_for_many_failures():
    states = [_state(f"t{i}", "failed", output=None, error="e") for i in range(6)]
    verdict = deterministic_plan_verdict(states)
    assert verdict is not None
    assert len(verdict["evidence"]) == MAX_EVIDENCE_ITEMS
    assert verdict["failed_count"] == 6


def test_all_done_with_blank_outputs_yields_no_deliverables():
    verdict = deterministic_plan_verdict(
        [_state("t1", "done", output=""), _state("t2", "done", output="   ")]
    )
    assert verdict is not None
    assert verdict["status"] == "FAIL"
    assert verdict["reason"] == "no_deliverables"
    assert verdict["gate"] == "deterministic"


def test_all_done_with_any_output_returns_none():
    # 有任一有效产出 → 无法确定性判负，交 reviewer 裁决。
    assert (
        deterministic_plan_verdict(
            [_state("t1", "done", output=""), _state("t2", "done", output="ok")]
        )
        is None
    )


def test_no_states_returns_none():
    assert deterministic_plan_verdict([]) is None
    assert deterministic_plan_verdict([None]) is None


def test_object_states_supported():
    class _S:
        def __init__(self, task_id, status, output=None, error=None):
            self.task_id = task_id
            self.status = status
            self.output = output
            self.error = error

    verdict = deterministic_plan_verdict([_S("t9", "failed", error="x")])
    assert verdict is not None
    assert verdict["evidence"] == ["[t9] failed: x"]


# ---------------------------------------------------------------------------
# build_deterministic_block
# ---------------------------------------------------------------------------


def test_build_deterministic_block_contains_heading_and_guidance():
    verdict = {
        "reason": "tasks_failed",
        "evidence": ["[t2] failed: boom"],
    }
    block = build_deterministic_block(verdict)
    assert "## 复核结果（确定性门禁）" in block
    assert "fail（tasks_failed）" in block
    assert "[t2] failed: boom" in block
    assert "修复失败任务" in block


def test_build_deterministic_block_no_deliverables_guidance():
    block = build_deterministic_block({"reason": "no_deliverables", "evidence": []})
    assert "evidence:\n" not in block  # 空 evidence 不渲染明细行
    assert "重新执行未产出结果的任务" in block
