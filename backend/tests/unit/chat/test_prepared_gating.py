"""P1-A: prepared compaction 门控（缓存 TTL / 失败预算 / tail 上限）。"""

from __future__ import annotations

import time
from types import SimpleNamespace

from backend.api.chat_session_lifecycle import (
    _get_prepared_compaction,
    _prepared_cache_warm,
    _try_splice_prepared,
)
from backend.chat.prepared_compaction import (
    MAX_CONSECUTIVE_FAILURES,
    PreparedCompaction,
    PreparedSummary,
)

_DIGEST = (
    "## 目标\nok\n## 决策\n无\n## 涉及文件与代码\n无\n## 错误与修复\n无\n"
    "## 关键事实\n无\n## 待办事项\n无\n## 当前状态与下一步\n无"
)


# ── 失败预算与退避 ───────────────────────────────────────────────────────────


def test_failure_budget_disables_prepare():
    prepared = PreparedCompaction("s")
    assert prepared.should_prepare(95, 100)
    prepared._mark_failed("x")
    prepared._mark_failed("y")
    assert MAX_CONSECUTIVE_FAILURES == 2
    assert not prepared.should_prepare(95, 100)
    prepared.note_compaction_completed()
    assert prepared.should_prepare(95, 100)


def test_backoff_escalates_and_caps():
    prepared = PreparedCompaction("s")
    prepared._mark_failed("a")
    first = prepared._retry_after - time.monotonic()
    prepared._mark_failed("b")
    second = prepared._retry_after - time.monotonic()
    prepared._mark_failed("c")
    third = prepared._retry_after - time.monotonic()
    prepared._mark_failed("d")
    fourth = prepared._retry_after - time.monotonic()
    assert 50 <= first <= 70
    assert 110 <= second <= 130
    assert 230 <= third <= 250
    assert 290 <= fourth <= 310


# ── 缓存温热门控 ─────────────────────────────────────────────────────────────


def test_cache_warm_gate(monkeypatch):
    monkeypatch.delenv("SAGE_PREPARED_CACHE_TTL_SECONDS", raising=False)
    now_ms = 1_000_000.0
    recent = [SimpleNamespace(created_at=now_ms - 1000)]
    stale = [SimpleNamespace(created_at=now_ms - 400_000)]
    assert _prepared_cache_warm(recent, now_ms=now_ms)
    assert not _prepared_cache_warm(stale, now_ms=now_ms)


def test_cache_gate_disabled_by_zero_ttl(monkeypatch):
    monkeypatch.setenv("SAGE_PREPARED_CACHE_TTL_SECONDS", "0")
    stale = [SimpleNamespace(created_at=0)]
    assert _prepared_cache_warm(stale, now_ms=1_000_000.0)


# ── 换入 tail 上限 ───────────────────────────────────────────────────────────


def _messages(n=10, size=1500):
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": "m%d " % i + "x" * size,
        }
        for i in range(n)
    ]


def _seed_prepared(monkeypatch, compress_end=8):
    prepared = PreparedCompaction("s1")
    entry = PreparedSummary(
        session_id="s1",
        compress_end=compress_end,
        identities=tuple(),
        digest=_DIGEST,
        created_at=0.0,
    )
    monkeypatch.setattr(prepared, "take", lambda messages: entry)
    return prepared


def test_tail_over_ratio_rejected(monkeypatch):
    prepared = _seed_prepared(monkeypatch, compress_end=8)
    # 尾部 2 条 ×1500 字符 ≈ 860 tok > 1000 × 0.4
    assert _try_splice_prepared(
        prepared, _messages(10), admission_limit=1000
    ) is None


def test_tail_within_ratio_admitted(monkeypatch):
    prepared = _seed_prepared(monkeypatch, compress_end=8)
    assert (
        _try_splice_prepared(
            prepared, _messages(10), admission_limit=1_000_000
        )
        is not None
    )


# ── 成功压缩重置失败预算 ─────────────────────────────────────────────────────


def test_persist_compaction_resets_prepared_failures(monkeypatch):
    import backend.api.chat_session_lifecycle as lifecycle

    prepared = _get_prepared_compaction("session-reset")
    prepared._mark_failed("x")
    prepared._mark_failed("y")
    assert not prepared.should_prepare(95, 100)

    captured = {}

    class FakeRepo:
        def replace_prefix_with_continuation(
            self, session_id, stale_ids, continuation
        ):
            captured["content"] = continuation.content

    monkeypatch.setattr(lifecycle, "MessageRepository", lambda: FakeRepo())
    messages = [SimpleNamespace(id="m1", created_at=1000, segment_id=1)]
    lifecycle._persist_compaction(
        "session-reset",
        messages,
        [{"role": "assistant", "content": "摘要"}],
        1,
    )
    assert prepared.should_prepare(95, 100)
