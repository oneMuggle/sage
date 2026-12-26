# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M6 回归：会话工作区绑定守卫（消息点名路径与绑定失配 → 自动重绑）。"""

from __future__ import annotations

import time

import pytest

from backend.office.workspace_binding_guard import (
    extract_mentioned_paths,
    pick_rebind_target,
    sync_session_workspace_with_message,
)

pytestmark = pytest.mark.unit


@pytest.fixture()
def dirs(tmp_path):
    a = tmp_path / "proj_a"
    b = tmp_path / "proj_b"
    a.mkdir()
    b.mkdir()
    (a / "sub").mkdir()
    return a, b


def _init_db(tmp_path, monkeypatch):
    from backend.data import database as db_mod

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "wbg.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db = db_mod.get_database()
    db.init_db()
    return db.get_connection()


def test_extract_mentioned_paths_only_existing_dirs(dirs):
    a, b = dirs
    msg = f"分析这个项目 {a}，给出优化建议（忽略 /no/such/dir 和 {b / 'nope'}）。"
    paths = extract_mentioned_paths(msg)
    assert str(a.resolve()) in paths
    assert all("/no/such" not in p and "nope" not in p for p in paths)


def test_extract_mentioned_paths_empty_and_non_str():
    assert extract_mentioned_paths("") == []
    assert extract_mentioned_paths(None) == []
    assert extract_mentioned_paths("无路径提及") == []


def test_pick_rebind_target_mismatch(dirs):
    a, b = dirs
    # 绑定 a，消息点名 b → 重绑到 b（f62999e2：绑定校对稿工区、任务在仓库）
    assert pick_rebind_target(f"分析 {b}", str(a)) == str(b.resolve())


def test_pick_rebind_target_related_or_same_no_rebind(dirs):
    a, _b = dirs
    # 同名 / 子目录 / 父目录 → 不重绑
    assert pick_rebind_target(f"继续 {a}", str(a)) is None
    assert pick_rebind_target(f"看 {a / 'sub'}", str(a)) is None
    assert pick_rebind_target(f"在 {a}", str(a / "sub")) is None
    # 无路径提及 → None
    assert pick_rebind_target("写一首诗", str(a)) is None


def test_sync_rebinds_session_workspace(tmp_path, monkeypatch, dirs):
    a, b = dirs
    conn = _init_db(tmp_path, monkeypatch)
    now = int(time.time() * 1000)
    conn.execute(
        "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        ("s-wbg", "t", now, now),
    )
    conn.commit()
    from backend.office.session_workspace import (
        bind_session_workspace,
        get_workspace_binding,
    )

    bind_session_workspace(conn, "s-wbg", str(a))
    result = sync_session_workspace_with_message(conn, "s-wbg", f"分析 {b} 给出建议")
    assert result is not None
    assert result["rebound"] is True
    assert result["from"] == str(a.resolve())
    assert result["to"] == str(b.resolve())
    assert result["generation"] >= 2
    # projects 表无 b 行 → project_registered=False（可行动告警依据）
    assert result["project_registered"] is False
    binding = get_workspace_binding(conn, "s-wbg")
    assert binding.workspace_path == str(b.resolve())


def test_sync_noop_when_no_mention_or_no_session(tmp_path, monkeypatch, dirs):
    a, _b = dirs
    conn = _init_db(tmp_path, monkeypatch)
    now = int(time.time() * 1000)
    conn.execute(
        "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        ("s-wbg2", "t", now, now),
    )
    conn.commit()
    from backend.office.session_workspace import bind_session_workspace

    bind_session_workspace(conn, "s-wbg2", str(a))
    assert sync_session_workspace_with_message(conn, "s-wbg2", "普通问题") is None
    assert sync_session_workspace_with_message(conn, None, f"分析 {a}") is None
