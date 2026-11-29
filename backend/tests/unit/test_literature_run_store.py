# ruff: noqa: UP006, UP007, UP035, UP045
"""运行目录日志扩展（spec §7.4 / §5.5）+ ``list_runs`` 直测。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.literature.run_store import (
    count_downloads,
    create_run,
    list_runs,
    read_json,
    read_jsonl,
    record_download,
    record_query,
    write_json,
)

pytestmark = pytest.mark.unit


def test_record_query_includes_transport_fields(tmp_path: Path) -> None:
    run = create_run(tmp_path, "主题", "demo-site")
    record_query(
        run,
        "关键词",
        "demo-site",
        3,
        transport="http",
        fallback_reason="host_404",
        backend_id="db3",
    )
    rows = read_jsonl(run.run_dir / "query_log.jsonl")
    assert len(rows) == 1
    row = rows[0]
    assert row["transport"] == "http"
    assert row["fallback_reason"] == "host_404"
    assert row["backend_id"] == "db3"
    assert row["query"] == "关键词"
    assert row["at"]


def test_record_query_defaults_to_browser_transport(tmp_path: Path) -> None:
    run = create_run(tmp_path, "主题", "demo-site")
    record_query(run, "关键词", "demo-site", 1)
    rows = read_jsonl(run.run_dir / "query_log.jsonl")
    assert rows[0]["transport"] == "browser"
    assert rows[0]["fallback_reason"] == ""


def test_record_download_appends_to_downloads_log(tmp_path: Path) -> None:
    run = create_run(tmp_path, "主题", "demo-site")
    record_download(run, "demo.example", "https://demo.example/a.pdf", True, "http")
    record_download(run, "demo.example", "https://demo.example/b.pdf", False, "browser", "host_404")
    rows = read_jsonl(run.run_dir / "downloads.jsonl")
    assert len(rows) == 2
    assert rows[0]["domain"] == "demo.example"
    assert rows[0]["ok"] is True
    assert rows[0]["transport"] == "http"
    assert rows[1]["ok"] is False
    assert rows[1]["reason"] == "host_404"
    assert rows[1]["at"]


def test_count_downloads_counts_only_successful(tmp_path: Path) -> None:
    run = create_run(tmp_path, "主题", "demo-site")
    record_download(run, "demo.example", "https://demo.example/a.pdf", True, "http")
    record_download(run, "demo.example", "https://demo.example/b.pdf", False, "http")
    assert count_downloads(run) == 1


def _rewrite_created_at(run_dir: Path, created_at: str) -> None:
    meta_path = run_dir / "meta.json"
    meta = read_json(meta_path)
    meta["created_at"] = created_at
    write_json(meta_path, meta)


def test_list_runs_sorts_created_at_desc_and_skips_corrupt(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    old = create_run(root, topic="旧题", site_id="xueshu789", run_id="r-old")
    new = create_run(root, topic="新题", site_id="xueshu789", run_id="r-new")
    _rewrite_created_at(old.run_dir, "2026-01-01T00:00:00+00:00")
    _rewrite_created_at(new.run_dir, "2026-01-02T00:00:00+00:00")

    # 普通文件不是 run，不计入 skipped；无有效 meta 的目录计入 skipped。
    (root / "notes.txt").write_text("not a run\n", encoding="utf-8")
    (root / "broken").mkdir()

    runs, skipped = list_runs(root)

    assert [run.run_id for run in runs] == ["r-new", "r-old"]
    assert skipped == 1


def test_list_runs_missing_root_returns_empty(tmp_path: Path) -> None:
    runs, skipped = list_runs(tmp_path / "does-not-exist")

    assert runs == []
    assert skipped == 0
