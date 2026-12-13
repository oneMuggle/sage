"""Unit tests for task-level review — prompt construction + verdict parsing."""

from backend.orchestration.task_review import (
    build_task_review_prompt,
    parse_review_verdict,
)


class TestBuildTaskReviewPrompt:
    def test_includes_goal(self):
        prompt = build_task_review_prompt(
            goal="实现用户登录接口",
            implementer_output="done",
            tdd_snapshot={"mode": "tdd"},
        )
        assert "实现用户登录接口" in prompt

    def test_includes_implementer_output(self):
        prompt = build_task_review_prompt(
            goal="G",
            implementer_output="新增 endpoint /api/v1/login",
            tdd_snapshot={"mode": "tdd"},
        )
        assert "/api/v1/login" in prompt

    def test_includes_tdd_evidence(self):
        prompt = build_task_review_prompt(
            goal="G",
            implementer_output="out",
            tdd_snapshot={
                "mode": "tdd",
                "test_files": ["backend/tests/unit/test_login.py"],
                "test_runs": [{"command": "pytest", "exit_code": 1}],
                "red_seen": True,
                "green_seen": False,
                "compliant": False,
            },
        )
        assert "test_login.py" in prompt
        assert "pytest" in prompt
        assert "red" in prompt.lower()

    def test_includes_acceptance_report(self):
        prompt = build_task_review_prompt(
            goal="G",
            implementer_output="out",
            tdd_snapshot={"mode": "tdd"},
            acceptance_report={
                "checks": [{"name": "pytest", "passed": False, "summary": "1 failed"}],
                "all_passed": False,
            },
        )
        assert "pytest" in prompt
        assert "1 failed" in prompt

    def test_fast_mode_omits_tdd_dimension(self):
        prompt = build_task_review_prompt(
            goal="G",
            implementer_output="out",
            tdd_snapshot={"mode": "fast"},
        )
        assert "TDD compliance" not in prompt

    def test_tdd_mode_includes_tdd_dimension(self):
        prompt = build_task_review_prompt(
            goal="G",
            implementer_output="out",
            tdd_snapshot={"mode": "tdd"},
        )
        assert "TDD compliance" in prompt

    def test_includes_output_format_instructions(self):
        prompt = build_task_review_prompt(
            goal="G",
            implementer_output="out",
            tdd_snapshot={"mode": "tdd"},
        )
        assert "VERDICT" in prompt
        assert "NEGATIVE_EVIDENCE" in prompt

    def test_output_format_teaches_unknown_not_checked(self):
        """提示词必须区分「已检查未通过」与「未检查」——否则模型把「没查」写成负证据。"""
        prompt = build_task_review_prompt(
            goal="G",
            implementer_output="out",
            tdd_snapshot={"mode": "tdd"},
        )
        assert "UNKNOWN_NOT_CHECKED" in prompt
        assert "未检查" in prompt


class TestParseReviewVerdict:
    def test_pass(self):
        parsed = parse_review_verdict("[FACT] 登录接口已实现 (confidence: 0.9)\nVERDICT: PASS")
        assert parsed["verdict"] == "pass"
        assert len(parsed["assertions"]) == 1

    def test_fail_with_reason(self):
        parsed = parse_review_verdict(
            "[NEGATIVE_EVIDENCE] 缺少错误处理 (confidence: 0.9)\n"
            "VERDICT: FAIL\nREASON: 未处理密码错误"
        )
        assert parsed["verdict"] == "fail"
        assert parsed["reason"] == "未处理密码错误"

    def test_fail_without_reason(self):
        parsed = parse_review_verdict("VERDICT: FAIL")
        assert parsed["verdict"] == "fail"
        assert parsed["reason"]

    def test_no_verdict_line_falls_back_to_assertions(self):
        parsed = parse_review_verdict(
            "[FACT] 实现完整 (confidence: 0.9)\n[HYPOTHESIS] 可上线 (confidence: 0.6)"
        )
        assert parsed["verdict"] == "pass"
        assert len(parsed["assertions"]) == 2

    def test_negative_evidence_without_verdict_line_fails(self):
        parsed = parse_review_verdict("[NEGATIVE_EVIDENCE] 目标未达成 (confidence: 0.9)")
        assert parsed["verdict"] == "fail"

    def test_no_assertions_and_no_verdict_fails(self):
        parsed = parse_review_verdict("看起来还行")
        assert parsed["verdict"] == "fail"
        assert parsed["reason"]

    def test_explicit_pass_downgraded_by_negative_evidence(self):
        """fail-safe：显式 PASS 与高置信 NEGATIVE_EVIDENCE 冲突时判 fail。"""
        parsed = parse_review_verdict(
            "[NEGATIVE_EVIDENCE] 关键缺陷 (confidence: 0.9)\nVERDICT: PASS"
        )
        assert parsed["verdict"] == "fail"

    def test_explicit_fail_wins_over_assertions(self):
        parsed = parse_review_verdict(
            "[FACT] 看起来没问题 (confidence: 0.9)\nVERDICT: FAIL\nREASON: 仍有缺口"
        )
        assert parsed["verdict"] == "fail"
        assert parsed["reason"] == "仍有缺口"


class TestUnknownNotChecked:
    """「未检查」是独立一态：不是失败证据，也不是已验证。"""

    def test_not_checked_count_is_reported(self):
        parsed = parse_review_verdict(
            "[FACT] 已核实 (confidence: 0.9)\n[UNKNOWN_NOT_CHECKED] 未跑集成测试 (confidence: 0.6)"
        )
        assert parsed["not_checked_count"] == 1
        assert len(parsed["assertions"]) == 2

    def test_not_checked_count_is_zero_without_unknown(self):
        parsed = parse_review_verdict("[FACT] 已核实 (confidence: 0.9)")
        assert parsed["not_checked_count"] == 0

    def test_explicit_pass_downgraded_when_only_unknown(self):
        """只有「没查」→ fail-safe 判不通过（防假 PASS）。"""
        parsed = parse_review_verdict(
            "[UNKNOWN_NOT_CHECKED] 未跑集成测试 (confidence: 0.9)\nVERDICT: PASS"
        )
        assert parsed["verdict"] == "fail"

    def test_reason_mentions_not_checked_items(self):
        parsed = parse_review_verdict("[UNKNOWN_NOT_CHECKED] 未跑集成测试 (confidence: 0.9)")
        assert parsed["verdict"] == "fail"
        assert "未检查" in parsed["reason"]
        assert "未跑集成测试" in parsed["reason"]

    def test_high_confidence_negative_becomes_reason(self):
        parsed = parse_review_verdict("[NEGATIVE_EVIDENCE] 目标未达成 (confidence: 0.9)")
        assert parsed["verdict"] == "fail"
        assert parsed["reason"] == "目标未达成"

    def test_low_confidence_negative_not_reported_as_failure_reason(self):
        """低置信负证据不算「已确认不通过」，不能抢占 reason（与 partition 同口径）。"""
        parsed = parse_review_verdict(
            "[NEGATIVE_EVIDENCE] 疑似缺陷 (confidence: 0.4)\nVERDICT: FAIL"
        )
        assert parsed["verdict"] == "fail"
        assert "疑似缺陷" not in parsed["reason"]
