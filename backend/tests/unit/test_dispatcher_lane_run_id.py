"""并发 run lane 隔离（2026-12-05，v30）。

- ``ChatDispatcher._lane_id_for`` 带 run 前缀；
- 两个 run 的同名任务（t1）生成不同 lane id；
- 验收留存查询按 run 前缀命中，不误伤其他 run 的同名任务。
"""

from __future__ import annotations

from backend.orchestration.chat_dispatcher import ChatDispatcher
from backend.orchestration.models import Lane
from backend.tests.unit.test_chat_dispatcher import _make_queue


def _init_tmp_db(tmp_path, monkeypatch):
    from backend.data import database as db_mod

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "lane-runid.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


def _dispatcher(tmp_path, monkeypatch, run_id: str) -> ChatDispatcher:
    _init_tmp_db(tmp_path, monkeypatch)
    return ChatDispatcher(stream_id="s1", entry_queue=_make_queue(), run_id=run_id)


class TestLaneIdRunPrefix:
    def test_lane_id_includes_run_id(self, tmp_path, monkeypatch):
        dispatcher = _dispatcher(tmp_path, monkeypatch, "orch-a")
        assert dispatcher._lane_id_for("t1") == "lane-orch-a-t1"

    def test_same_task_in_two_runs_gets_distinct_lane_ids(self, tmp_path, monkeypatch):
        d1 = _dispatcher(tmp_path, monkeypatch, "orch-a")
        d2 = _dispatcher(tmp_path, monkeypatch, "orch-b")
        assert d1._lane_id_for("t1") != d2._lane_id_for("t1")

    def test_acceptance_pending_scoped_per_run(self, tmp_path, monkeypatch):
        d1 = _dispatcher(tmp_path, monkeypatch, "orch-a")
        d1.lane_registry.create_lane(
            Lane(
                lane_id="lane-orch-a-t1",
                task_id="task-t1",
                run_id="orch-a",
                metadata={"acceptance_pending": True},
            )
        )
        d2 = _dispatcher(tmp_path, monkeypatch, "orch-b")
        d2.lane_registry.create_lane(
            Lane(lane_id="lane-orch-b-t1", task_id="task-t1", run_id="orch-b")
        )

        assert d1._is_lane_acceptance_pending("t1") is True
        assert d2._is_lane_acceptance_pending("t1") is False
