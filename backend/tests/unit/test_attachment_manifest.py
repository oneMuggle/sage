"""会话历史附件清单（2026-12-25 M2.3）单测。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.chat.attachment_manifest import build_session_attachment_block

pytestmark = pytest.mark.unit


class _FakeStore:
    def __init__(self, paths=None, fail=False):
        self._paths = paths or {}
        self._fail = fail

    def resolve_path(self, media_id):
        if self._fail:
            raise OSError("boom")
        p = self._paths.get(media_id)
        return Path(p) if p else None


def _user_msg(media_id, filename="粘贴文本.txt", chars=100, status="ok"):
    meta = {
        "attachments_status": [
            {
                "media_id": media_id,
                "filename": filename,
                "status": status,
                "chars": chars,
            }
        ]
    }
    return SimpleNamespace(role="user", client_meta=json.dumps(meta, ensure_ascii=False))


def _assistant_msg():
    return SimpleNamespace(role="assistant", client_meta=None)


def test_returns_none_without_attachments():
    msgs = [_assistant_msg(), SimpleNamespace(role="user", client_meta=None)]
    assert build_session_attachment_block("s1", messages=msgs, store=_FakeStore()) is None


def test_renders_block_with_path_and_chars():
    msgs = [
        _user_msg("aaa111", filename="粘贴文本.txt", chars=59928),
        _assistant_msg(),
    ]
    store = _FakeStore({"aaa111": "/data/media/2026/12/25/aaa111.txt"})
    block = build_session_attachment_block("s1", messages=msgs, store=store)

    assert block is not None
    assert block.startswith("<session_attachments>")
    assert block.rstrip().endswith("</session_attachments>")
    assert (
        "- 粘贴文本.txt id=aaa111 chars=59928 path=/data/media/2026/12/25/aaa111.txt"
        in block
    )
    assert "read_file" in block


def test_excludes_current_turn_ids():
    msgs = [_user_msg("aaa111")]
    store = _FakeStore({"aaa111": "/x/aaa111.txt"})
    assert (
        build_session_attachment_block(
            "s1", messages=msgs, store=store, exclude_ids={"aaa111"}
        )
        is None
    )


def test_dedupes_keeping_newest_and_skips_non_ok():
    msgs = [
        _user_msg("old111", filename="first"),
        _user_msg("bad222", status="skipped"),
        _user_msg("new333", filename="latest"),
    ]
    store = _FakeStore({"new333": "/x/new333.txt"})
    block = build_session_attachment_block("s1", messages=msgs, store=store)
    assert block is not None
    assert "new333" in block
    assert "bad222" not in block
    # 旧条目（未被排除时）也会列出
    assert "old111" in block


def test_store_failure_falls_back_to_entry_without_path():
    msgs = [_user_msg("aaa111", chars=10)]
    block = build_session_attachment_block(
        "s1", messages=msgs, store=_FakeStore(fail=True)
    )
    assert block is not None
    assert "id=aaa111" in block
    assert "path=" not in block


def test_env_switch_disables_injection(monkeypatch):
    monkeypatch.setenv("SAGE_SESSION_ATTACHMENTS", "0")
    msgs = [_user_msg("aaa111")]
    assert (
        build_session_attachment_block(
            "s1", messages=msgs, store=_FakeStore({"aaa111": "/x.txt"})
        )
        is None
    )


def test_max_items_cap_and_max_chars_truncation():
    msgs = [_user_msg(f"id{i:04d}") for i in range(5)]
    store = _FakeStore({f"id{i:04d}": f"/x/{i}.txt" for i in range(5)})
    block = build_session_attachment_block(
        "s1", messages=msgs, store=store, max_items=2
    )
    assert block is not None
    assert block.count("id=id") == 2

    small = build_session_attachment_block(
        "s1", messages=msgs, store=store, max_items=5, max_chars=120
    )
    assert small is not None
    assert len(small) <= 120
    assert small.endswith("…</session_attachments>")


def test_malformed_client_meta_is_ignored():
    msgs = [SimpleNamespace(role="user", client_meta="{not json")]
    assert (
        build_session_attachment_block("s1", messages=msgs, store=_FakeStore()) is None
    )
