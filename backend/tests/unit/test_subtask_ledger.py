"""聊天子任务 ledger 桥测试（编排闭环 M15）。"""

from __future__ import annotations

from backend.orchestration import subtask_ledger as sl


class _FakeLedger:
    def __init__(self):
        self.begins = []
        self.finishes = []
        self.failures = []

    def begin(self, kind, name, session_id=None):
        self.begins.append((kind, name, session_id))
        return "lr-1"

    def finish(self, run_id, state, tokens_used=None, seconds_used=None):
        self.finishes.append((run_id, state, tokens_used, seconds_used))
        return True

    def fail(self, run_id, error, tokens_used=None, seconds_used=None):
        self.failures.append((run_id, error, tokens_used, seconds_used))
        return True


def test_begin_and_finish_success(monkeypatch):
    fake = _FakeLedger()
    monkeypatch.setattr(sl, "_ledger", lambda: fake)
    rid = sl.begin_subtask_ledger("orch-1", "t1", "s-1")
    assert rid == "lr-1"
    assert fake.begins[0][0].value == "chat_subtask"
    assert fake.begins[0][1] == "chat:orch-1:t1"
    sl.finish_subtask_ledger(rid, error=None, cancelled=False, seconds_used=1.5)
    assert fake.finishes
    assert fake.finishes[0][1].value == "completed"


def test_finish_failure(monkeypatch):
    fake = _FakeLedger()
    monkeypatch.setattr(sl, "_ledger", lambda: fake)
    rid = sl.begin_subtask_ledger("orch-1", "t1", "s-1")
    sl.finish_subtask_ledger(rid, error="boom", cancelled=False, seconds_used=0.2)
    assert fake.failures
    assert fake.failures[0][1] == "boom"


def test_finish_cancelled(monkeypatch):
    fake = _FakeLedger()
    monkeypatch.setattr(sl, "_ledger", lambda: fake)
    rid = sl.begin_subtask_ledger("orch-1", "t1", "s-1")
    sl.finish_subtask_ledger(rid, error=None, cancelled=True)
    assert fake.finishes
    assert fake.finishes[0][1].value == "cancelled"


def test_ledger_failure_is_fail_open(monkeypatch):
    def boom():
        raise RuntimeError("ledger down")

    monkeypatch.setattr(sl, "_ledger", boom)
    assert sl.begin_subtask_ledger("orch-1", "t1", "s-1") is None
    sl.finish_subtask_ledger("lr-1", error=None, cancelled=False)  # 不抛


def test_task_tokens_fail_open(monkeypatch):
    class Boom:
        def task_usage_since(self, *a, **k):
            raise RuntimeError("usage db down")

    monkeypatch.setattr(sl, "_usage_tracker", lambda: Boom())
    assert sl.task_tokens("s-1", "t1", 0.0) is None
