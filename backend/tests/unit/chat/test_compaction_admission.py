"""P1-A: 压缩产物 final admission。"""

from __future__ import annotations

import pytest

from backend.api.chat_session_lifecycle import (
    _admit_compaction_result,
    _compact_session_messages,
    _try_splice_prepared,
)
from backend.chat.compaction import DEFAULT_KEEP_RECENT
from backend.chat.prepared_compaction import PreparedCompaction, PreparedSummary

_DIGEST = (
    "## 目标\nok\n## 决策\n无\n## 涉及文件与代码\n无\n## 错误与修复\n无\n"
    "## 关键事实\n无\n## 待办事项\n无\n## 当前状态与下一步\n无"
)


def _messages(n=20, size=1500):
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": "m%d " % i + "x" * size,
        }
        for i in range(n)
    ]


async def _ok_complete(prompt):
    return _DIGEST


class _OkClient:
    async def chat(self, messages):  # noqa: A002 — 与 LLMClient 接口一致
        from backend.core.legacy.llm_client import LLMResponse

        return LLMResponse(content=_DIGEST)


# ── 准入判定 ─────────────────────────────────────────────────────────────────


def test_admission_disabled_always_true():
    assert _admit_compaction_result([], 1000, None)
    assert _admit_compaction_result([], 1000, 0)


def test_admission_rejects_over_limit():
    candidate = [{"role": "assistant", "content": "x" * 10_000}]
    assert not _admit_compaction_result(candidate, 20_000, 100)


def test_admission_rejects_not_smaller():
    candidate = [{"role": "assistant", "content": "short"}]
    assert not _admit_compaction_result(candidate, 1, 10_000)


def test_admission_accepts_good_result():
    candidate = [{"role": "assistant", "content": "short"}]
    assert _admit_compaction_result(candidate, 10_000, 10_000)


# ── 三级链路接入 ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_tiny_admission_forces_mechanical_fallback():
    out, _removed, mode = await _compact_session_messages(
        _messages(),
        _ok_complete,
        None,
        keep_recent_tokens=2000,
        focus_topic=None,
        admission_limit=1,
    )
    assert mode == "mechanical"
    assert len(out) == DEFAULT_KEEP_RECENT + 1
    assert out[0]["role"] == "assistant"


@pytest.mark.asyncio()
async def test_generous_admission_keeps_prefix_path():
    out, removed, mode = await _compact_session_messages(
        _messages(),
        None,
        _OkClient(),
        keep_recent_tokens=2000,
        focus_topic=None,
        admission_limit=1_000_000,
    )
    assert mode == "prefix"
    assert removed > 0
    assert out[0]["role"] == "assistant"


# ── 预计算 splice 准入 ───────────────────────────────────────────────────────


def _seed_prepared(monkeypatch, digest=_DIGEST):
    prepared = PreparedCompaction("s1")
    entry = PreparedSummary(
        session_id="s1",
        compress_end=6,
        identities=tuple(),
        digest=digest,
        created_at=0.0,
    )
    monkeypatch.setattr(prepared, "take", lambda messages: entry)
    return prepared


def test_prepared_splice_rejected_by_admission(monkeypatch):
    prepared = _seed_prepared(monkeypatch)
    assert _try_splice_prepared(prepared, _messages(10), admission_limit=1) is None


def test_prepared_splice_admitted_with_large_limit(monkeypatch):
    prepared = _seed_prepared(monkeypatch)
    result = _try_splice_prepared(
        prepared, _messages(10), admission_limit=1_000_000
    )
    assert result is not None
