"""v6 Prepared Compaction 单元测试（v7 P0-5 补测）。"""

from __future__ import annotations

import pytest

from backend.chat.prepared_compaction import (
    PreparedCompaction,
    PreparedSummary,
    message_identity,
)

pytestmark = pytest.mark.unit


def _msg(role: str, content: str, tool_call_id: str = ""):
    return {"role": role, "content": content, "id": "", "tool_call_id": tool_call_id}


def test_message_identity_deterministic():
    msg = _msg("user", "hello world")
    id1 = message_identity(msg)
    id2 = message_identity(msg)
    assert id1 == id2
    assert len(id1) == 3  # (role, identity, tool_call_id)


def test_message_identity_differs_for_different_content():
    msg1 = _msg("user", "hello")
    msg2 = _msg("user", "world")
    assert message_identity(msg1) != message_identity(msg2)


def test_message_identity_includes_role():
    msg_user = _msg("user", "same content")
    msg_assistant = _msg("assistant", "same content")
    id_user = message_identity(msg_user)
    id_assistant = message_identity(msg_assistant)
    # role 不同 → 身份不同
    assert id_user[0] != id_assistant[0]
    assert id_user != id_assistant


def test_prepared_compaction_initial_state():
    compaction = PreparedCompaction("sess_123")
    assert compaction.has_candidate is False
    assert compaction.pass_running is False
    # 未进入准备区时不应触发预计算
    assert compaction.in_prepare_band(current_tokens=100, threshold_tokens=1000) is False


def test_prepared_summary_dataclass():
    summary = PreparedSummary(
        session_id="sess_123",
        compress_end=10,
        identities=(("user", "abc", ""), ("assistant", "def", "")),
        digest="摘要内容",
        created_at=1700000000.0,
    )
    assert summary.session_id == "sess_123"
    assert summary.digest == "摘要内容"
    assert summary.created_at == 1700000000.0


def test_prepared_compaction_constants():
    from backend.chat.prepared_compaction import (
        MAX_CONCURRENT_PASSES,
        PREPARE_BAND_RATIO,
    )

    assert 0 < PREPARE_BAND_RATIO < 1
    assert MAX_CONCURRENT_PASSES >= 1
