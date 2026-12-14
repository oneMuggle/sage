"""P2-L：子代理结算与 untrusted 包裹（纯函数）。"""

from __future__ import annotations

import pytest

from backend.orchestration.subagent_settlement import (
    TRUST_NOTICE,
    settlement_stop_reason,
    wrap_subagent_result,
)

pytestmark = pytest.mark.unit


def test_wrap_wraps_text_in_trust_frame():
    wrapped = wrap_subagent_result("hello")
    assert wrapped.startswith('<subagent_result trust="untrusted_data">')
    assert wrapped.rstrip().endswith("</subagent_result>")
    assert "hello" in wrapped


def test_wrap_empty_returns_empty():
    assert wrap_subagent_result("") == ""
    assert wrap_subagent_result(None) == ""
    assert wrap_subagent_result("   ") == ""


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (None, "done"),
        ("", "done"),
        ("subagent_exhausted_iterations (limit=6)", "exhausted_iterations"),
        ("timeout: 子代理执行超时（300 秒），已取消", "timeout"),
        ("subagent_loop_failed", "error"),
        ("anything else", "error"),
    ],
)
def test_settlement_stop_reason_mapping(error, expected):
    assert settlement_stop_reason(error) == expected


def test_trust_notice_mentions_untrusted():
    assert "untrusted_data" in TRUST_NOTICE
