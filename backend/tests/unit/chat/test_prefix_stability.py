"""P1-7: prompt 前缀指纹与逐会话漂移检测单测。"""

from __future__ import annotations

import pytest

from backend.chat import prefix_stability as ps
from backend.chat.prefix_stability import (
    PrefixFingerprint,
    PrefixStabilityTracker,
    compute_prefix_fingerprint,
)

pytestmark = pytest.mark.unit

_TOOLS = [{"name": "read_file", "description": "读文件"}]


def test_fingerprint_is_deterministic():
    assert compute_prefix_fingerprint("head", _TOOLS) == compute_prefix_fingerprint(
        "head", _TOOLS
    )


def test_fingerprint_insensitive_to_dict_key_order():
    a = compute_prefix_fingerprint("h", [{"name": "a", "description": "d"}])
    b = compute_prefix_fingerprint("h", [{"description": "d", "name": "a"}])
    assert a == b


def test_fingerprint_sensitive_to_tool_order_and_content():
    base = [{"name": "a"}, {"name": "b"}]
    swapped = [{"name": "b"}, {"name": "a"}]
    changed = [{"name": "a"}, {"name": "b", "description": "新"}]
    assert compute_prefix_fingerprint("h", base) != compute_prefix_fingerprint("h", swapped)
    assert compute_prefix_fingerprint("h", base) != compute_prefix_fingerprint("h", changed)


def test_fingerprint_shape():
    fp = compute_prefix_fingerprint("h", None)
    assert isinstance(fp, PrefixFingerprint)
    assert len(fp.system) == 64
    assert len(fp.tools) == 64


def test_first_observation_is_baseline_not_drift():
    tracker = PrefixStabilityTracker()
    assert tracker.observe("s1", "head", _TOOLS) is False
    assert tracker.last_drifted("s1") is False


def test_stable_inputs_do_not_drift():
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS)
    assert tracker.observe("s1", "head", _TOOLS) is False
    assert tracker.last_drifted("s1") is False


def test_system_change_is_drift():
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS)
    assert tracker.observe("s1", "head + 新块", _TOOLS) is True
    assert tracker.last_drifted("s1") is True


def test_tools_change_is_drift():
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS)
    assert tracker.observe("s1", "head", []) is True
    assert tracker.last_drifted("s1") is True


def test_drift_flag_clears_after_stable_turn():
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS)
    tracker.observe("s1", "head2", _TOOLS)
    assert tracker.observe("s1", "head2", _TOOLS) is False
    assert tracker.last_drifted("s1") is False


def test_unknown_session_never_drifted():
    assert PrefixStabilityTracker().last_drifted("nope") is False


def test_without_session_id_never_drifts():
    tracker = PrefixStabilityTracker()
    assert tracker.observe(None, "head", _TOOLS) is False
    assert tracker.last_drifted(None) is False


def test_tracker_evicts_least_recently_used():
    tracker = PrefixStabilityTracker(max_sessions=2)
    tracker.observe("s1", "head", _TOOLS)
    tracker.observe("s2", "head", _TOOLS)
    tracker.observe("s3", "head", _TOOLS)  # 挤掉 s1
    # s1 被挤出后重新观测视为基线 → 不算漂移
    assert tracker.observe("s1", "changed", _TOOLS) is False


# ------------------------------------------------------- 不可序列化对象的稳定性


def test_unserializable_tool_entry_does_not_cause_false_drift():
    """工具 schema 里的非 JSON 对象（如 MagicMock）不得每轮都误报漂移。

    ``json.dumps(default=str)`` 会把 ``repr`` 里的内存地址写进指纹 →
    同一份 schema 每轮指纹都变 → 每轮都判定"前缀漂移"，归因结论直接失效。
    """
    tracker = PrefixStabilityTracker()

    class _Tool:
        def __init__(self, name):
            self.name = name

    tracker.observe("s1", "head", [{"name": "a", "handler": _Tool("x")}])
    assert tracker.observe("s1", "head", [{"name": "a", "handler": _Tool("x")}]) is False
    assert tracker.last_drifted("s1") is False


def test_unserializable_tool_entry_still_detects_real_change():
    """稳定占位不能把真实变化也吃掉。"""
    tracker = PrefixStabilityTracker()

    class _Tool:
        def __init__(self, name):
            self.name = name

    tracker.observe("s1", "head", [{"name": "a", "handler": _Tool("x")}])
    assert tracker.observe("s1", "head", [{"name": "b", "handler": _Tool("x")}]) is True


def test_unserializable_tools_fall_back_to_stable_placeholder():
    """整个工具列表不可序列化 → 退回稳定占位（不是 ``repr``）。"""
    tracker = PrefixStabilityTracker()

    class _Boom:
        def __repr__(self):  # pragma: no cover — 只为构造不可序列化对象
            return "boom"

    # dict 的键不可序列化 → json.dumps 抛错 → 走 except 分支
    assert tracker.observe("s1", "head", [{_Boom(): 1}]) is False
    assert tracker.observe("s1", "head", [{_Boom(): 1}]) is False


# ------------------------------------------------------------ drifted_between


def test_drifted_between_true_for_in_window_drift():
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS, ts_ms=1000)
    tracker.observe("s1", "head2", _TOOLS, ts_ms=2000)  # 漂移
    assert tracker.drifted_between("s1", 1500, 2500) is True


def test_drifted_between_false_for_out_of_window_drift():
    """窗口外的漂移不能被算成本轮的候选解释。"""
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS, ts_ms=1000)
    tracker.observe("s1", "head2", _TOOLS, ts_ms=2000)  # 漂移，早于窗口
    assert tracker.drifted_between("s1", 3000, 4000) is False


def test_drifted_between_false_when_drift_outside_window():
    """更早的漂移 + 窗口内稳定 → 不算漂移（"漂移后又恢复"的中间态）。"""
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS, ts_ms=1000)
    tracker.observe("s1", "head2", _TOOLS, ts_ms=1500)  # 漂移
    tracker.observe("s1", "head2", _TOOLS, ts_ms=2000)  # 恢复
    assert tracker.drifted_between("s1", 1800, 2500) is False


def test_drifted_between_window_is_left_closed_right_open():
    """窗口是 ``(start, end]``：恰好落在 start 上的漂移不算，落在 end 上算。"""
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS, ts_ms=1000)
    tracker.observe("s1", "head2", _TOOLS, ts_ms=2000)  # 漂移
    assert tracker.drifted_between("s1", 2000, 3000) is False
    assert tracker.drifted_between("s1", 1999, 2000) is True


def test_drifted_between_invalid_window_returns_false():
    tracker = PrefixStabilityTracker()
    tracker.observe("s1", "head", _TOOLS, ts_ms=1000)
    tracker.observe("s1", "head2", _TOOLS, ts_ms=2000)
    assert tracker.drifted_between("s1", 3000, 2000) is False
    assert tracker.drifted_between("s1", 0, 3000) is False
    assert tracker.drifted_between("s1", 1000, 0) is False


def test_drifted_between_unknown_session_returns_false():
    assert PrefixStabilityTracker().drifted_between("nope", 1, 2) is False


def test_drifted_between_without_session_id_returns_false():
    tracker = PrefixStabilityTracker()
    tracker.observe(None, "head", _TOOLS, ts_ms=1000)
    assert tracker.drifted_between(None, 1, 2) is False


# ------------------------------------------------------- 观测计数 / 会话存在性


def test_observation_count_grows_with_each_observation():
    tracker = PrefixStabilityTracker()
    assert tracker.observation_count("s1") == 0
    tracker.observe("s1", "head", _TOOLS, ts_ms=1000)
    assert tracker.observation_count("s1") == 1
    tracker.observe("s1", "head", _TOOLS, ts_ms=2000)
    assert tracker.observation_count("s1") == 2


def test_observation_count_unknown_session_is_zero():
    assert PrefixStabilityTracker().observation_count("nope") == 0


def test_has_session():
    tracker = PrefixStabilityTracker()
    assert tracker.has_session("s1") is False
    tracker.observe("s1", "head", _TOOLS)
    assert tracker.has_session("s1") is True


def test_observations_are_bounded_per_session():
    """每会话观测条数有上限（防长会话内存无界增长）。"""
    tracker = PrefixStabilityTracker()
    for i in range(ps.MAX_OBSERVATIONS + 10):
        tracker.observe("s1", f"head{i}", _TOOLS, ts_ms=1000 + i)
    assert tracker.observation_count("s1") == ps.MAX_OBSERVATIONS


def test_overlong_session_key_is_not_tracked():
    """超长会话键不建基线（客户端可控 → 防内存放大）。"""
    tracker = PrefixStabilityTracker()
    long_id = "s" * (ps.MAX_SESSION_KEY_CHARS + 1)
    assert tracker.observe(long_id, "head", _TOOLS) is False
    assert tracker.has_session(long_id) is False
    assert tracker.observation_count(long_id) == 0
