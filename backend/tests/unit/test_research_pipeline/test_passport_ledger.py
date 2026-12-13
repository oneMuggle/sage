"""passport_ledger 纯函数单测（T1）。

覆盖：canonical 序列化 / 边界哈希确定性 / 重排敏感 / 占位符规约 /
resume 不参与边界哈希 / awaiting_resume / 双续接拒绝 / 篡改发现。

固定 fixture 哈希值按 ARS reset-boundary 规范口径独立计算（防漂移）：
- 首条边界 → 2a82ab979224
- 第二条边界（含前序）→ 668b13a0013c
"""

from __future__ import annotations

import pytest

from backend.research_pipeline.passport_ledger import (
    PLACEHOLDER_HASH,
    LedgerError,
    append_boundary_entry,
    append_resume_entry,
    awaiting_resume,
    canonical_json_bytes,
    compute_boundary_hash,
    find_boundary,
    is_boundary_consumed,
    verify_ledger,
)

ENTRY1 = {
    "kind": "boundary",
    "project_id": "p1",
    "stage": "literature",
    "next": "planning",
    "snapshot_digest": "a" * 64,
    "generated_at": "2026-12-08T00:00:00+00:00",
    "session_marker": "0123456789abcdef",
}

ENTRY2 = {
    "kind": "boundary",
    "project_id": "p1",
    "stage": "writing",
    "next": None,
    "snapshot_digest": "b" * 64,
    "generated_at": "2026-12-08T01:00:00+00:00",
    "session_marker": "fedcba9876543210",
}

HASH1 = "2a82ab979224"
HASH2 = "668b13a0013c"


def _resume(boundary_hash: str, **overrides):
    fields = {
        "project_id": "p1",
        "consumes_hash": boundary_hash,
        "stage": "literature",
        "generated_at": "2026-12-08T02:00:00+00:00",
        "session_marker": "1111222233334444",
        "user_note": None,
    }
    fields.update(overrides)
    return fields


def _ledger_two_boundaries():
    entries = append_boundary_entry((), dict(ENTRY1))
    return append_boundary_entry(entries, dict(ENTRY2))


class TestCanonicalJson:
    def test_sorted_keys_compact_and_utf8(self):
        data = {"b": 1, "a": "中文"}
        assert canonical_json_bytes(data) == '{"a":"中文","b":1}'.encode()

    def test_rejects_float(self):
        with pytest.raises(LedgerError):
            canonical_json_bytes({"ratio": 0.5})

    def test_rejects_nested_float(self):
        with pytest.raises(LedgerError):
            canonical_json_bytes({"items": [{"score": 1.25}]})


class TestBoundaryHash:
    def test_first_boundary_known_hash(self):
        assert compute_boundary_hash((), dict(ENTRY1)) == HASH1

    def test_second_boundary_known_hash(self):
        first = dict(ENTRY1, hash=HASH1)
        assert compute_boundary_hash((first,), dict(ENTRY2)) == HASH2

    def test_hash_is_12_lowercase_hex(self):
        value = compute_boundary_hash((), dict(ENTRY1))
        assert len(value) == 12
        assert value == value.lower()
        int(value, 16)  # 全部为十六进制字符

    def test_prior_order_sensitive(self):
        e1 = dict(ENTRY1, hash=HASH1)
        e2 = dict(ENTRY2, hash=HASH2)
        assert compute_boundary_hash(
            (e1, e2), dict(ENTRY1)
        ) != compute_boundary_hash((e2, e1), dict(ENTRY1))

    def test_placeholder_not_taken_from_entry(self):
        # 输入条目自带的 hash 字段必须被占位符覆盖，不得参与哈希。
        entry_with_old_hash = dict(ENTRY1, hash="deadbeefcafe")
        assert compute_boundary_hash((), entry_with_old_hash) == HASH1
        assert PLACEHOLDER_HASH == "000000000000"


class TestAppendBoundary:
    def test_append_finalizes_hash(self):
        entries = append_boundary_entry((), dict(ENTRY1))
        assert len(entries) == 1
        assert entries[0]["hash"] == HASH1
        assert entries[0]["kind"] == "boundary"

    def test_append_returns_new_tuple_immutably(self):
        original = append_boundary_entry((), dict(ENTRY1))
        extended = append_boundary_entry(original, dict(ENTRY2))
        assert len(original) == 1
        assert len(extended) == 2
        assert extended[1]["hash"] == HASH2

    def test_project_mismatch_rejected(self):
        entries = append_boundary_entry((), dict(ENTRY1))
        mismatch = dict(ENTRY2, project_id="other")
        with pytest.raises(LedgerError):
            append_boundary_entry(entries, mismatch)


class TestResume:
    def test_resume_entry_excluded_from_next_boundary_hash(self):
        # resume 夹在两条边界之间：下一条边界的哈希仍只由前序 boundary 决定。
        entries = append_boundary_entry((), dict(ENTRY1))
        entries = append_resume_entry(entries, **_resume(HASH1))
        chained = append_boundary_entry(entries, dict(ENTRY2))
        assert chained[1]["kind"] == "resume"
        assert chained[2]["kind"] == "boundary"
        assert chained[2]["hash"] == HASH2

    def test_resume_shape(self):
        entries = append_resume_entry(
            append_boundary_entry((), dict(ENTRY1)),
            **_resume(HASH1, user_note="继续写"),
        )
        resume = entries[-1]
        assert resume["kind"] == "resume"
        assert resume["consumes_hash"] == HASH1
        assert resume["user_note"] == "继续写"
        assert "hash" not in resume

    def test_unknown_boundary_rejected(self):
        entries = append_boundary_entry((), dict(ENTRY1))
        with pytest.raises(LedgerError):
            append_resume_entry(entries, **_resume("ffffffffffff"))

    def test_double_resume_rejected(self):
        entries = append_resume_entry(
            append_boundary_entry((), dict(ENTRY1)), **_resume(HASH1)
        )
        with pytest.raises(LedgerError):
            append_resume_entry(entries, **_resume(HASH1))

    def test_resume_of_corrupt_ledger_rejected(self):
        entries = list(append_boundary_entry((), dict(ENTRY1)))
        entries[0] = dict(entries[0], snapshot_digest="c" * 64)  # 篡改
        with pytest.raises(LedgerError):
            append_resume_entry(entries, **_resume(HASH1))


class TestAwaitingAndLookup:
    def test_awaiting_resume_tracks_consumption(self):
        entries = _ledger_two_boundaries()
        assert awaiting_resume(entries) == (HASH1, HASH2)
        assert not is_boundary_consumed(entries, HASH1)
        entries = append_resume_entry(entries, **_resume(HASH1))
        assert awaiting_resume(entries) == (HASH2,)
        assert is_boundary_consumed(entries, HASH1)
        assert not is_boundary_consumed(entries, HASH2)

    def test_find_boundary(self):
        entries = _ledger_two_boundaries()
        found = find_boundary(entries, HASH2)
        assert found is not None
        assert found["stage"] == "writing"
        assert find_boundary(entries, "ffffffffffff") is None


class TestVerifyLedger:
    def test_clean_ledger_has_no_issues(self):
        entries = append_resume_entry(
            _ledger_two_boundaries(), **_resume(HASH1)
        )
        assert verify_ledger(entries) == []

    def test_tampered_boundary_detected(self):
        entries = list(_ledger_two_boundaries())
        entries[0] = dict(entries[0], stage="planning")
        issues = verify_ledger(entries)
        assert issues
        assert any("hash" in issue for issue in issues)

    def test_resume_of_missing_boundary_detected(self):
        entries = _ledger_two_boundaries() + (
            dict(_resume("ffffffffffff"), kind="resume"),
        )
        issues = verify_ledger(entries)
        assert any("consumes_hash" in issue for issue in issues)

    def test_duplicate_consume_detected(self):
        entries = _ledger_two_boundaries()
        entries = append_resume_entry(entries, **_resume(HASH1))
        entries = entries + (
            dict(_resume(HASH1), kind="resume"),
        )
        issues = verify_ledger(entries)
        assert any("重复" in issue for issue in issues)

    def test_unknown_kind_detected(self):
        issues = verify_ledger(({"kind": "mystery"},))
        assert issues

    def test_project_mismatch_detected(self):
        first = append_boundary_entry((), dict(ENTRY1))
        second = append_boundary_entry(first, dict(ENTRY2))[1]
        entries = [first[0], dict(second, project_id="other")]
        issues = verify_ledger(entries)
        assert any("project_id" in issue for issue in issues)
