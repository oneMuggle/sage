# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M10 回归：确定性路径前置探测（无 LLM）。"""

from __future__ import annotations

import pytest

from backend.orchestration.path_probe import probe_message_paths, probe_path

pytestmark = pytest.mark.unit


def test_probe_path_directory_with_git(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "README.md").write_text("# x", encoding="utf-8")
    (repo / "src").mkdir()
    entry = probe_path(str(repo))
    assert entry["exists"] is True
    assert entry["is_dir"] is True
    assert entry["readable"] is True
    assert entry["git_repo"] is True
    assert entry["entry_count"] == 3
    assert "README.md" in entry["entries_sample"]


def test_probe_path_missing(tmp_path):
    entry = probe_path(str(tmp_path / "nope"))
    assert entry["exists"] is False
    assert entry["is_dir"] is False
    assert entry["readable"] is False


def test_probe_message_paths_includes_workspace_and_mentioned(tmp_path):
    mentioned = tmp_path / "proj"
    mentioned.mkdir()
    (mentioned / "a.py").write_text("pass", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    result = probe_message_paths(f"分析这个项目 {mentioned}，给出建议", str(ws))
    paths = {item["path"]: item for item in result["paths"]}
    assert str(mentioned.resolve()) in paths
    assert str(ws.resolve()) in paths
    assert paths[str(mentioned.resolve())]["readable"] is True
    assert "可读目录" in result["summary"]


def test_probe_message_paths_empty_message_with_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    result = probe_message_paths("普通问题", str(ws))
    assert len(result["paths"]) == 1
    assert result["paths"][0]["path"] == str(ws.resolve())
    assert "可读目录" in result["summary"]
