"""Tests for M8: plan approval gate (强制审批门禁)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.orchestration.plan_approval_gate import (
    BLOCK_PREFIX,
    check_plan_approval,
    enforce_plan_approval,
    plan_complexity,
)


class TestPlanComplexity:
    """plan_complexity() 解析 message 级复杂度结论。"""

    def test_none_input(self):
        assert plan_complexity(None) is None

    def test_empty_string(self):
        assert plan_complexity("") is None

    def test_invalid_json(self):
        assert plan_complexity("not valid json {{{") is None

    def test_non_dict_json(self):
        assert plan_complexity('["array", "not", "dict"]') is None

    def test_missing_complexity_key(self):
        plan = json.dumps({"tasks": [], "reasoning": "test"})
        assert plan_complexity(plan) is None

    def test_empty_complexity_value(self):
        plan = json.dumps({"tasks": [], "complexity": ""})
        assert plan_complexity(plan) is None

    def test_whitespace_complexity_value(self):
        plan = json.dumps({"tasks": [], "complexity": "   "})
        assert plan_complexity(plan) is None

    def test_complex_returns_complex(self):
        plan = json.dumps({"tasks": [], "complexity": "complex"})
        assert plan_complexity(plan) == "complex"

    def test_simple_returns_simple(self):
        plan = json.dumps({"tasks": [], "complexity": "simple"})
        assert plan_complexity(plan) == "simple"

    def test_medium_returns_medium(self):
        plan = json.dumps({"tasks": [], "complexity": "medium"})
        assert plan_complexity(plan) == "medium"

    def test_uppercase_normalized_to_lowercase(self):
        plan = json.dumps({"tasks": [], "complexity": "COMPLEX"})
        assert plan_complexity(plan) == "complex"

    def test_mixed_case_with_whitespace(self):
        plan = json.dumps({"tasks": [], "complexity": "  Complex  "})
        assert plan_complexity(plan) == "complex"


class TestCheckPlanApproval:
    """check_plan_approval() 判定是否阻断派发。"""

    @patch("backend.orchestration.orch_settings.load_orch_settings")
    def test_gate_off_returns_none(self, mock_load_settings):
        """门禁关闭 → 恒返回 None（不拦截）。"""
        mock_settings = MagicMock()
        mock_settings.require_plan_approval_complex = False
        mock_load_settings.return_value = mock_settings

        assert check_plan_approval("run_123") is None

    @patch("backend.orchestration.orch_settings.load_orch_settings")
    def test_config_read_failure_returns_none(self, mock_load_settings):
        """配置读取失败 → None（视为关闭，避免误拦）。"""
        mock_load_settings.side_effect = Exception("config not found")

        assert check_plan_approval("run_123") is None

    @patch("backend.data.orch_run_repo.OrchRunRepository")
    @patch("backend.orchestration.orch_settings.load_orch_settings")
    def test_run_not_found_returns_none(self, mock_load_settings, mock_repo_cls):
        """门禁开启但 run 缺失 → None（不拦截）。"""
        mock_settings = MagicMock()
        mock_settings.require_plan_approval_complex = True
        mock_load_settings.return_value = mock_settings

        mock_repo = MagicMock()
        mock_repo.get.return_value = None
        mock_repo_cls.return_value = mock_repo

        assert check_plan_approval("run_missing") is None

    @patch("backend.data.orch_run_repo.OrchRunRepository")
    @patch("backend.orchestration.orch_settings.load_orch_settings")
    def test_complexity_not_complex_returns_none(
        self, mock_load_settings, mock_repo_cls
    ):
        """门禁开启但复杂度非 complex → None。"""
        mock_settings = MagicMock()
        mock_settings.require_plan_approval_complex = True
        mock_load_settings.return_value = mock_settings

        mock_run = MagicMock()
        mock_run.plan_json = json.dumps({"tasks": [], "complexity": "simple"})
        mock_run.confirmed_at = None
        mock_repo = MagicMock()
        mock_repo.get.return_value = mock_run
        mock_repo_cls.return_value = mock_repo

        assert check_plan_approval("run_simple") is None

    @patch("backend.data.orch_run_repo.OrchRunRepository")
    @patch("backend.orchestration.orch_settings.load_orch_settings")
    def test_already_confirmed_returns_none(self, mock_load_settings, mock_repo_cls):
        """门禁开启 + complex + 已确认 → None。"""
        mock_settings = MagicMock()
        mock_settings.require_plan_approval_complex = True
        mock_load_settings.return_value = mock_settings

        mock_run = MagicMock()
        mock_run.plan_json = json.dumps({"tasks": [], "complexity": "complex"})
        mock_run.confirmed_at = 1701712345000  # 已确认
        mock_repo = MagicMock()
        mock_repo.get.return_value = mock_run
        mock_repo_cls.return_value = mock_repo

        assert check_plan_approval("run_confirmed") is None

    @patch("backend.data.orch_run_repo.OrchRunRepository")
    @patch("backend.orchestration.orch_settings.load_orch_settings")
    def test_complex_and_unconfirmed_returns_block(
        self, mock_load_settings, mock_repo_cls
    ):
        """门禁开启 + complex + 未确认 → 返回拦截原因。"""
        mock_settings = MagicMock()
        mock_settings.require_plan_approval_complex = True
        mock_load_settings.return_value = mock_settings

        mock_run = MagicMock()
        mock_run.plan_json = json.dumps({"tasks": [], "complexity": "complex"})
        mock_run.confirmed_at = None  # 未确认
        mock_repo = MagicMock()
        mock_repo.get.return_value = mock_run
        mock_repo_cls.return_value = mock_repo

        result = check_plan_approval("run_unconfirmed")
        assert result is not None
        assert result.startswith(BLOCK_PREFIX)
        assert "复杂计划必须经用户确认后才能派发子任务" in result

    @patch("backend.data.orch_run_repo.OrchRunRepository")
    @patch("backend.orchestration.orch_settings.load_orch_settings")
    def test_persistent_read_failure_returns_block(
        self, mock_load_settings, mock_repo_cls
    ):
        """门禁开启后持久化读取失败 → fail-closed（返回拦截原因）。"""
        mock_settings = MagicMock()
        mock_settings.require_plan_approval_complex = True
        mock_load_settings.return_value = mock_settings

        mock_repo = MagicMock()
        mock_repo.get.side_effect = Exception("DB connection lost")
        mock_repo_cls.return_value = mock_repo

        result = check_plan_approval("run_db_fail")
        assert result is not None
        assert result.startswith(BLOCK_PREFIX)


class TestEnforcePlanApproval:
    """enforce_plan_approval() 阻断时抛 ValueError。"""

    @patch("backend.orchestration.plan_approval_gate.check_plan_approval")
    def test_no_block_does_not_raise(self, mock_check):
        """不阻断 → 不抛异常。"""
        mock_check.return_value = None
        enforce_plan_approval("run_ok")  # Should not raise

    @patch("backend.orchestration.plan_approval_gate.check_plan_approval")
    def test_block_raises_value_error(self, mock_check):
        """阻断 → 抛 ValueError（与 budget_exceeded 同语义）。"""
        mock_check.return_value = "plan_approval_required: 复杂计划必须经用户确认"
        with pytest.raises(ValueError, match="plan_approval_required"):
            enforce_plan_approval("run_blocked")
