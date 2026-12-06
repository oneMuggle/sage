"""H1: RunningEstimator 单元测试。"""

from __future__ import annotations

from backend.chat.token_meter import (
    _EMA_ALPHA,
    _MAX_ANCHOR_RATIO,
    RunningEstimator,
    estimator_for,
    reset_estimators,
    session_estimator,
)


class TestRunningEstimator:
    def test_initial_state(self):
        est = RunningEstimator()
        assert est.correction_ratio == 1.0
        assert est.anchor_count == 0
        assert est.corrected_estimate(1000) == 1000

    def test_anchor_updates_ratio(self):
        est = RunningEstimator()
        est.anchor(estimated=1000, provider_tokens=1200)
        # ratio = 1.2, EMA: 0.8 * 1.0 + 0.2 * 1.2 = 1.04
        assert abs(est.correction_ratio - 1.04) < 0.01
        assert est.anchor_count == 1

    def test_anchor_underestimate(self):
        est = RunningEstimator()
        est.anchor(estimated=1000, provider_tokens=800)
        # ratio = 0.8, EMA: 0.8 * 1.0 + 0.2 * 0.8 = 0.96
        assert abs(est.correction_ratio - 0.96) < 0.01

    def test_multiple_anchors_converge(self):
        est = RunningEstimator()
        # 反复锚定 ratio=1.5，应逐渐趋向 1.5
        for _ in range(20):
            est.anchor(estimated=1000, provider_tokens=1500)
        # 经过 20 次 EMA，应非常接近 1.5
        assert abs(est.correction_ratio - 1.5) < 0.05

    def test_corrected_estimate_applies_ratio(self):
        est = RunningEstimator()
        est.anchor(estimated=1000, provider_tokens=1200)
        # correction_ratio ≈ 1.04
        corrected = est.corrected_estimate(2000)
        assert corrected == int(2000 * est.correction_ratio)

    def test_anchor_ignores_zero_estimated(self):
        est = RunningEstimator()
        est.anchor(estimated=0, provider_tokens=1000)
        assert est.correction_ratio == 1.0
        assert est.anchor_count == 0

    def test_anchor_ignores_zero_provider(self):
        est = RunningEstimator()
        est.anchor(estimated=1000, provider_tokens=0)
        assert est.correction_ratio == 1.0
        assert est.anchor_count == 0

    def test_anchor_ignores_negative_values(self):
        est = RunningEstimator()
        est.anchor(estimated=-100, provider_tokens=1000)
        est.anchor(estimated=1000, provider_tokens=-100)
        assert est.correction_ratio == 1.0
        assert est.anchor_count == 0

    def test_anchor_rejects_extreme_ratio(self):
        est = RunningEstimator()
        # ratio = 3.0 > _MAX_ANCHOR_RATIO (2.0) → 忽略
        est.anchor(estimated=100, provider_tokens=300)
        assert est.correction_ratio == 1.0
        assert est.anchor_count == 0

    def test_anchor_rejects_very_small_ratio(self):
        est = RunningEstimator()
        # ratio = 0.3 < 1/_MAX_ANCHOR_RATIO (0.5) → 忽略
        est.anchor(estimated=1000, provider_tokens=300)
        assert est.correction_ratio == 1.0
        assert est.anchor_count == 0

    def test_anchor_accepts_boundary_ratio(self):
        est = RunningEstimator()
        # ratio = 2.0 == _MAX_ANCHOR_RATIO → 接受（边界值）
        est.anchor(estimated=100, provider_tokens=200)
        assert est.anchor_count == 1

    def test_reset_clears_state(self):
        est = RunningEstimator()
        est.anchor(estimated=1000, provider_tokens=1200)
        est.reset()
        assert est.correction_ratio == 1.0
        assert est.anchor_count == 0


class TestSessionEstimator:
    """模块级单例的基本测试。"""

    def setup_method(self):
        session_estimator.reset()

    def teardown_method(self):
        session_estimator.reset()

    def test_session_estimator_is_running_estimator(self):
        assert isinstance(session_estimator, RunningEstimator)

    def test_session_estimator_initial_state(self):
        assert session_estimator.correction_ratio == 1.0
        assert session_estimator.anchor_count == 0

    def test_session_estimator_anchor_and_correct(self):
        session_estimator.anchor(estimated=1000, provider_tokens=1100)
        assert session_estimator.anchor_count == 1
        corrected = session_estimator.corrected_estimate(1000)
        # ratio ≈ 1.1, EMA ≈ 1.02
        assert 1010 <= corrected <= 1030


class TestEstimatorRegistry:
    """P0-3: 按模型隔离的估算器注册表。"""

    def setup_method(self):
        reset_estimators()

    def teardown_method(self):
        reset_estimators()

    def test_empty_key_returns_default(self):
        assert estimator_for(None) is session_estimator
        assert estimator_for("") is session_estimator

    def test_keys_are_isolated(self):
        a = estimator_for("openai:gpt-4o")
        b = estimator_for("anthropic:claude-sonnet-4")
        a.anchor(estimated=1000, provider_tokens=1500)
        assert a.correction_ratio > 1.0
        assert b.correction_ratio == 1.0
        assert estimator_for("openai:gpt-4o") is a

    def test_reset_estimators_clears_registry(self):
        a = estimator_for("k")
        a.anchor(estimated=100, provider_tokens=200)
        reset_estimators()
        assert a.correction_ratio == 1.0
        assert estimator_for("k") is not a


class TestConstants:
    def test_ema_alpha_value(self):
        assert _EMA_ALPHA == 0.2

    def test_max_anchor_ratio_value(self):
        assert _MAX_ANCHOR_RATIO == 2.0
