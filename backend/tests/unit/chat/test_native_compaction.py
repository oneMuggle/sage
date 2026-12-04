# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""M5(v6)：Provider Native Compaction 单元测试。"""

from __future__ import annotations

import pytest

from backend.chat.native_compaction import (
    _REJECTED_MODELS,
    build_native_compaction_body,
    clear_native_compaction_rejections,
    is_structured_context_management_rejection,
    mark_native_compaction_rejected,
    resolve_compact_threshold,
)
from backend.model_catalog.context import (
    MODEL_NATIVE_COMPACTION,
    NativeCompactionConfig,
    native_compaction_for,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_rejections():
    """每个测试前后重置拒绝集，避免跨测试污染。"""
    clear_native_compaction_rejections()
    yield
    clear_native_compaction_rejections()


# ── NativeCompactionConfig ──────────────────────────────────────────────


class TestNativeCompactionConfig:
    """NativeCompactionConfig 默认值与字段。"""

    def test_default_disabled(self):
        cfg = NativeCompactionConfig()
        assert cfg.enabled is False
        assert cfg.compact_threshold == 0
        assert cfg.safety_margin == 8_192
        assert cfg.dialect == "openai_responses"

    def test_custom_values(self):
        cfg = NativeCompactionConfig(
            enabled=True,
            compact_threshold=150_000,
            safety_margin=4_096,
            dialect="anthropic_messages",
        )
        assert cfg.enabled is True
        assert cfg.compact_threshold == 150_000
        assert cfg.safety_margin == 4_096
        assert cfg.dialect == "anthropic_messages"

    def test_frozen(self):
        cfg = NativeCompactionConfig()
        with pytest.raises(AttributeError):
            cfg.enabled = True


# ── native_compaction_for ───────────────────────────────────────────────


class TestNativeCompactionFor:
    """native_compaction_for 匹配规则。"""

    def test_none_model(self):
        assert native_compaction_for(None) is None

    def test_empty_model(self):
        assert native_compaction_for("") is None

    def test_not_in_table(self):
        assert native_compaction_for("unknown-model-xyz") is None

    def test_disabled_config_returns_none(self):
        MODEL_NATIVE_COMPACTION["test-disabled"] = NativeCompactionConfig(enabled=False)
        try:
            assert native_compaction_for("test-disabled") is None
        finally:
            del MODEL_NATIVE_COMPACTION["test-disabled"]

    def test_enabled_config_returns_config(self):
        cfg = NativeCompactionConfig(enabled=True, compact_threshold=100_000)
        MODEL_NATIVE_COMPACTION["test-enabled"] = cfg
        try:
            result = native_compaction_for("test-enabled")
            assert result is cfg
        finally:
            del MODEL_NATIVE_COMPACTION["test-enabled"]

    def test_prefix_match(self):
        cfg = NativeCompactionConfig(enabled=True)
        MODEL_NATIVE_COMPACTION["test-prefix"] = cfg
        try:
            assert native_compaction_for("test-prefix-variant") is cfg
        finally:
            del MODEL_NATIVE_COMPACTION["test-prefix"]

    def test_longest_prefix_wins(self):
        short = NativeCompactionConfig(enabled=True, compact_threshold=100_000)
        long = NativeCompactionConfig(enabled=True, compact_threshold=200_000)
        MODEL_NATIVE_COMPACTION["test-lp"] = short
        MODEL_NATIVE_COMPACTION["test-lp-specific"] = long
        try:
            assert native_compaction_for("test-lp-specific-v2") is long
        finally:
            del MODEL_NATIVE_COMPACTION["test-lp"]
            del MODEL_NATIVE_COMPACTION["test-lp-specific"]


# ── resolve_compact_threshold ───────────────────────────────────────────


class TestResolveCompactThreshold:
    """resolve_compact_threshold 计算逻辑。"""

    def test_auto_derive_from_local_trigger(self):
        cfg = NativeCompactionConfig(enabled=True, compact_threshold=0)
        result = resolve_compact_threshold(cfg, local_trigger=200_000)
        assert result == 200_000 - 8_192

    def test_explicit_threshold_clamped(self):
        cfg = NativeCompactionConfig(enabled=True, compact_threshold=250_000)
        result = resolve_compact_threshold(cfg, local_trigger=200_000)
        # min(250_000, 200_000 - 8_192) = 191_808
        assert result == 191_808

    def test_minimum_floor_1000(self):
        cfg = NativeCompactionConfig(enabled=True, compact_threshold=0, safety_margin=999_999)
        result = resolve_compact_threshold(cfg, local_trigger=100_000)
        assert result == 1_000

    def test_custom_safety_margin(self):
        cfg = NativeCompactionConfig(enabled=True, compact_threshold=0, safety_margin=4_096)
        result = resolve_compact_threshold(cfg, local_trigger=100_000)
        assert result == 100_000 - 4_096


# ── build_native_compaction_body ────────────────────────────────────────


class TestBuildNativeCompactionBody:
    """build_native_compaction_body 协议方言与门控。"""

    def test_none_model(self):
        assert build_native_compaction_body(None, 100_000) is None

    def test_unconfigured_model(self):
        assert build_native_compaction_body("gpt-4o", 100_000) is None

    def test_rejected_model(self):
        cfg = NativeCompactionConfig(enabled=True)
        MODEL_NATIVE_COMPACTION["test-rej"] = cfg
        try:
            mark_native_compaction_rejected("test-rej")
            assert build_native_compaction_body("test-rej", 100_000) is None
        finally:
            del MODEL_NATIVE_COMPACTION["test-rej"]

    def test_openai_responses_dialect(self):
        cfg = NativeCompactionConfig(
            enabled=True, dialect="openai_responses", compact_threshold=150_000,
        )
        MODEL_NATIVE_COMPACTION["test-oai"] = cfg
        try:
            result = build_native_compaction_body("test-oai", 200_000)
            assert result is not None
            assert "body" in result
            cm = result["body"]["context_management"]
            assert isinstance(cm, list)
            assert len(cm) == 1
            assert cm[0]["type"] == "compaction"
            assert cm[0]["compact_threshold"] == 150_000
            assert "headers" not in result
        finally:
            del MODEL_NATIVE_COMPACTION["test-oai"]

    def test_anthropic_messages_dialect(self):
        cfg = NativeCompactionConfig(
            enabled=True, dialect="anthropic_messages", compact_threshold=150_000,
        )
        MODEL_NATIVE_COMPACTION["test-ant"] = cfg
        try:
            result = build_native_compaction_body("test-ant", 200_000)
            assert result is not None
            cm = result["body"]["context_management"]
            assert isinstance(cm, dict)
            assert "edits" in cm
            assert cm["edits"][0]["type"] == "clear_tool_uses_20250919"
            assert cm["edits"][0]["trigger"]["value"] == 150_000
            assert result["headers"]["Anthropic-Beta"] == "context-management-2025-06-27"
        finally:
            del MODEL_NATIVE_COMPACTION["test-ant"]

    def test_unknown_dialect_returns_none(self):
        cfg = NativeCompactionConfig(enabled=True, dialect="unknown_dialect")
        MODEL_NATIVE_COMPACTION["test-unk"] = cfg
        try:
            assert build_native_compaction_body("test-unk", 100_000) is None
        finally:
            del MODEL_NATIVE_COMPACTION["test-unk"]


# ── is_structured_context_management_rejection ──────────────────────────


class TestIsStructuredContextManagementRejection:
    """rejection 检测。"""

    def test_empty_string(self):
        assert is_structured_context_management_rejection("") is False

    def test_openai_rejection(self):
        text = "Error: Unknown parameter: 'context_management'"
        assert is_structured_context_management_rejection(text) is True

    def test_anthropic_rejection(self):
        text = "context_management is not a valid parameter for this endpoint"
        assert is_structured_context_management_rejection(text) is True

    def test_unrelated_error(self):
        text = "Error: Invalid API key"
        assert is_structured_context_management_rejection(text) is False

    def test_context_management_mentioned_but_not_rejection(self):
        text = "context_management threshold too low"
        assert is_structured_context_management_rejection(text) is False

    def test_anthropic_extra_inputs_rejection(self):
        """Anthropic 返回 'Extra inputs are not permitted'，应匹配。"""
        text = (
            "messages.0.content.0.context_management: "
            "Extra inputs are not permitted"
        )
        assert is_structured_context_management_rejection(text) is True

    def test_extra_inputs_without_context_management_is_not_rejection(self):
        """'Extra inputs' 文本必须同时提到 context_management 才算命中。"""
        assert is_structured_context_management_rejection(
            "Extra inputs are not permitted"
        ) is False


# ── mark / clear rejections ─────────────────────────────────────────────


class TestRejectionTracking:
    """拒绝集管理。"""

    def test_mark_adds_to_set(self):
        mark_native_compaction_rejected("model-a")
        assert "model-a" in _REJECTED_MODELS

    def test_mark_empty_model_ignored(self):
        mark_native_compaction_rejected("")
        assert len(_REJECTED_MODELS) == 0

    def test_clear_empties_set(self):
        mark_native_compaction_rejected("model-b")
        clear_native_compaction_rejections()
        assert len(_REJECTED_MODELS) == 0
