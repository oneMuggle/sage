"""P0: 压缩续接消息携带"运行中的后台工作"清单。

对标 opencode 的 ``<subagents>/<background-work>``：压缩后模型要知道
还有哪些后台 job / 子代理在跑，避免重复派发或漏收结果。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.chat import running_work


def _job(
    job_id: str = "j1",
    kind: str = "agent",
    label: str = "调研",
    status: str = "running",
    started: float = 0.0,
):
    return SimpleNamespace(
        job_id=job_id,
        kind=kind,
        label=label,
        status=status,
        started_at=started,
    )


def _patch_jobs(monkeypatch, jobs):
    monkeypatch.setattr(running_work, "_list_jobs", lambda owner: list(jobs))


# ── 渲染 ─────────────────────────────────────────────────────────────────────


def test_renders_running_jobs_block(monkeypatch):
    _patch_jobs(
        monkeypatch,
        [
            _job("j1", "agent", "调研 xxx", "running", 2),
            _job("j2", "bash", "pytest", "pending", 1),
        ],
    )
    note = running_work.render_running_work("s1")
    assert note.startswith("<running-work>")
    assert note.endswith("</running-work>")
    assert "agent: 调研 xxx（running）" in note
    assert "bash: pytest（pending）" in note


def test_filters_terminal_jobs(monkeypatch):
    _patch_jobs(
        monkeypatch,
        [
            _job("j1", "agent", "done", "completed"),
            _job("j2", "agent", "live", "running"),
            _job("j3", "agent", "dead", "failed"),
        ],
    )
    note = running_work.render_running_work("s1")
    assert "live" in note
    assert "done" not in note
    assert "dead" not in note


def test_empty_jobs_returns_empty(monkeypatch):
    _patch_jobs(monkeypatch, [])
    assert running_work.render_running_work("s1") == ""


def test_registry_error_returns_empty(monkeypatch):
    def boom(owner):
        raise RuntimeError("db down")

    monkeypatch.setattr(running_work, "_list_jobs", boom)
    assert running_work.render_running_work("s1") == ""


def test_none_owner_returns_empty():
    assert running_work.render_running_work(None) == ""


def test_limit_and_omission_note(monkeypatch):
    jobs = [_job(f"j{i}", "agent", f"task {i}", "running", i) for i in range(12)]
    _patch_jobs(monkeypatch, jobs)
    note = running_work.render_running_work("s1")
    assert note.count("- agent:") == running_work.RUNNING_WORK_MAX_ITEMS
    assert "另有 4 条未列出" in note


def test_long_label_truncated(monkeypatch):
    _patch_jobs(monkeypatch, [_job("j1", "agent", "x" * 200, "running")])
    note = running_work.render_running_work("s1")
    assert "x" * 81 not in note
    assert "…" in note


def test_newest_first_ordering(monkeypatch):
    _patch_jobs(
        monkeypatch,
        [
            _job("old", "agent", "task old", "running", 1),
            _job("new", "agent", "task new", "running", 2),
        ],
    )
    note = running_work.render_running_work("s1")
    assert note.index("task new") < note.index("task old")


# ── 落盘注入 ─────────────────────────────────────────────────────────────────


def test_persist_compaction_appends_running_work_note(monkeypatch):
    import backend.api.chat_session_lifecycle as lifecycle

    captured = {}

    class FakeRepo:
        def replace_prefix_with_continuation(self, session_id, stale_ids, continuation):
            captured["content"] = continuation.content

    monkeypatch.setattr(lifecycle, "MessageRepository", lambda: FakeRepo())

    messages = [SimpleNamespace(id="m1", created_at=1000, segment_id=1)]
    new_messages = [{"role": "assistant", "content": "摘要正文"}]
    lifecycle._persist_compaction(
        "s1",
        messages,
        new_messages,
        1,
        running_work_note="<running-work>note</running-work>",
    )
    assert captured["content"] == (
        "摘要正文\n\n<running-work>note</running-work>"
    )
