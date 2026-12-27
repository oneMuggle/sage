"""Agent Hive P1：群事件确定性投影 project_room 单测。

覆盖：基本折叠与视图形状；乱序输入投影一致；add 重复忽略；CAS 接受/落选
others 保留（done 胜、done 不被回退、同态后到胜）；done report/made；
finished 仅全 done 生效且后续变更作废；trouble 放回+tried；paused 开合。
"""

from __future__ import annotations

import json
import random
from typing import Any, Dict, List, Optional

import pytest

from backend.orchestration.hive.room_projection import project_room

pytestmark = pytest.mark.unit

ROOM = "room-test"


def _ev(
    n: int,
    kind: str,
    payload: Dict[str, Any],
    by: str = "user",
    on_rev: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "room_id": ROOM,
        "event_id": f"e{n}",
        "clock": n,
        "time": 1_700_000_000_000 + n,
        "by": by,
        "on_rev": on_rev,
        "kind": kind,
        "payload": payload,
    }


def _base_events() -> List[Dict[str, Any]]:
    return [
        _ev(1, "open", {"title": "分析仓库", "cwd": "/repo", "each": False}),
        _ev(2, "seat", {"seat_id": "s1", "name": "苜蓿", "agent_id": "researcher"}),
        _ev(3, "seat", {"seat_id": "s2", "name": "洋槐", "agent_id": "writer"}),
        _ev(4, "add", {"task_id": "t1", "title": "结构盘点", "details": "看目录"}),
        _ev(5, "add", {"task_id": "t2", "title": "写报告", "needs": ["t1"]}),
        _ev(6, "say", {"text": "开干", "to": []}, by="user"),
    ]


def test_basic_fold_and_view_shape():
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t1", "change": "doing"}, by="seat:s1", on_rev="e4"),
        _ev(
            8,
            "task",
            {
                "task_id": "t1",
                "change": "done",
                "report": {"summary": "盘完了", "checks": []},
                "made": ["report.md"],
            },
            by="seat:s1",
            on_rev="e7",
        ),
        _ev(9, "task", {"task_id": "t2", "change": "doing"}, by="seat:s2", on_rev="e5"),
        _ev(10, "task", {"task_id": "t2", "change": "done"}, by="seat:s2", on_rev="e9"),
        _ev(11, "review", {"seat_id": "s1", "summary": "整体复核通过"}),
        _ev(12, "finished", {}),
    ]
    view = project_room(events)

    assert view["room_id"] == ROOM
    assert view["title"] == "分析仓库"
    assert view["cwd"] == "/repo"
    assert view["each"] is False
    assert view["seat_order"] == ["s1", "s2"]
    assert view["seats"]["s1"] == {
        "seat_id": "s1",
        "name": "苜蓿",
        "agent_id": "researcher",
        "last_dispatch_id": None,
        "afresh_event": None,
    }
    assert view["task_order"] == ["t1", "t2"]
    t1 = view["tasks"]["t1"]
    assert t1["state"] == "done"
    assert t1["assignee"] == "s1"
    assert t1["rev"] == "e8"
    assert t1["report"] == {"summary": "盘完了", "checks": []}
    assert t1["made"] == ["report.md"]
    assert [h["change"] for h in t1["history"]] == ["doing", "done"]
    assert view["tasks"]["t2"]["needs"] == ["t1"]
    assert view["tasks"]["t2"]["assignee"] == "s2"
    assert view["messages"][0]["text"] == "开干"
    assert view["review_complete"] is True
    assert view["review_event"] == "e11"
    assert view["reviews"][-1]["seat_id"] == "s1"
    assert view["rounds"] == 2
    assert view["round_budget_exhausted"] is False
    assert view["finished"] is True
    assert view["finished_event"] == "e12"
    assert view["rev"] == "e12"
    assert view["paused"] is False


def test_projection_is_order_independent():
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t1", "change": "doing"}, by="seat:s1", on_rev="e4"),
        _ev(8, "task", {"task_id": "t1", "change": "done"}, by="seat:s1", on_rev="e7"),
        _ev(9, "trouble", {"reason": "超时", "seat_id": "s2", "task_id": "t2"}),
    ]
    expected = json.dumps(project_room(events), ensure_ascii=False, sort_keys=True)
    rng = random.Random(42)
    for _ in range(5):
        shuffled = list(events)
        rng.shuffle(shuffled)
        assert (
            json.dumps(project_room(shuffled), ensure_ascii=False, sort_keys=True)
            == expected
        )


def test_add_duplicate_task_id_ignored():
    events = _base_events() + [
        _ev(7, "add", {"task_id": "t1", "title": "改名尝试"}),
    ]
    view = project_room(events)
    assert view["tasks"]["t1"]["title"] == "结构盘点"
    assert view["task_order"].count("t1") == 1


def test_cas_loser_kept_in_others_and_done_wins():
    events = _base_events() + [
        # e4 是 t1 的初始 rev
        _ev(7, "task", {"task_id": "t1", "change": "done"}, by="seat:s1", on_rev="e4"),
        # 基于旧 rev e4 的回退（open）—— done 不接受回退 → 落选保留
        _ev(8, "task", {"task_id": "t1", "change": "open"}, by="seat:s2", on_rev="e4"),
    ]
    view = project_room(events)
    t1 = view["tasks"]["t1"]
    assert t1["state"] == "done"
    assert t1["rev"] == "e7"
    assert len(t1["others"]) == 1
    assert t1["others"][0]["event_id"] == "e8"
    assert t1["others"][0]["change"] == "open"


def test_cas_done_beats_inflight_doing():
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t1", "change": "doing"}, by="seat:s1", on_rev="e4"),
        _ev(8, "task", {"task_id": "t1", "change": "need"}, by="seat:s2", on_rev="e4"),
        # e8 同为进度 1 且后到 → 胜（state=need, rev=e8）
        _ev(9, "task", {"task_id": "t1", "change": "done"}, by="seat:s1", on_rev="e4"),
    ]
    view = project_room(events)
    t1 = view["tasks"]["t1"]
    assert t1["state"] == "done"
    assert t1["rev"] == "e9"
    assert [o["event_id"] for o in t1["others"]] == []


def test_cas_stale_open_loses_to_doing():
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t1", "change": "doing"}, by="seat:s1", on_rev="e4"),
        _ev(8, "task", {"task_id": "t1", "change": "open"}, by="seat:s2", on_rev="e4"),
    ]
    view = project_room(events)
    t1 = view["tasks"]["t1"]
    assert t1["state"] == "doing"
    assert t1["assignee"] == "s1"
    assert [o["event_id"] for o in t1["others"]] == ["e8"]


def test_finished_requires_all_done_and_is_invalidated_by_new_task():
    events = _base_events()
    # 有任务未完成 → finished 被忽略
    view = project_room(events + [_ev(7, "finished", {})])
    assert view["finished"] is False
    assert view["finished_event"] is None

    # 全部 done 但无整体复核 → finished 仍被忽略
    done_no_review = events + [
        _ev(7, "task", {"task_id": "t1", "change": "done"}, by="seat:s1"),
        _ev(8, "task", {"task_id": "t2", "change": "done"}, by="seat:s2"),
        _ev(9, "finished", {}),
    ]
    view_nr = project_room(done_no_review)
    assert view_nr["finished"] is False
    assert view_nr["review_complete"] is False

    # 全部 done + 整体复核后 finished 生效
    done_events = events + [
        _ev(7, "task", {"task_id": "t1", "change": "done"}, by="seat:s1"),
        _ev(8, "task", {"task_id": "t2", "change": "done"}, by="seat:s2"),
        _ev(9, "review", {"seat_id": "s1", "summary": "复核通过"}),
        _ev(10, "finished", {}),
    ]
    view = project_room(done_events)
    assert view["finished"] is True
    assert view["finished_event"] == "e10"

    # finished 之后新增任务 → 旧复核作废
    view2 = project_room(
        done_events + [_ev(11, "add", {"task_id": "t3", "title": "补漏"})]
    )
    assert view2["finished"] is False
    assert view2["finished_event"] is None
    assert view2["review_complete"] is False

    # 空任务群不能 finish
    empty_view = project_room(
        [_ev(1, "open", {"title": "空群"}), _ev(2, "finished", {})]
    )
    assert empty_view["finished"] is False


def test_trouble_releases_task_and_records_tried():
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t1", "change": "doing"}, by="seat:s1", on_rev="e4"),
        _ev(8, "trouble", {"reason": "读不到仓库", "seat_id": "s1", "task_id": "t1"}),
    ]
    view = project_room(events)
    t1 = view["tasks"]["t1"]
    assert t1["state"] == "open"
    assert t1["assignee"] is None
    assert t1["tried"] == ["s1"]
    assert view["troubles"][0]["reason"] == "读不到仓库"
    assert view["troubles"][0]["seat_id"] == "s1"


def test_paused_toggle():
    events = _base_events() + [
        _ev(7, "paused", {"paused": True}),
        _ev(8, "paused", {"paused": False}),
    ]
    view = project_room(events)
    assert view["paused"] is False
    view2 = project_room(events[:-1])
    assert view2["paused"] is True


def test_unknown_kind_and_bad_payloads_ignored():
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t404", "change": "done"}),
        _ev(8, "task", {"task_id": "t1", "change": "bogus"}),
        _ev(9, "mystery", {"x": 1}),
        {"room_id": ROOM, "event_id": "e10", "kind": "say", "payload": "not-a-dict"},
        {"room_id": ROOM, "event_id": "weird", "kind": "say", "payload": {"text": "x"}},
    ]
    view = project_room(events)
    assert "t404" not in view["tasks"]
    assert view["tasks"]["t1"]["state"] == "open"
    # 非法 event_id 序号按 0 折叠（稳定排序最前）；payload 非 dict 按空文本保留
    assert view["messages"][0]["text"] == "x"
    assert view["messages"][-1]["text"] == ""


def test_empty_events():
    view = project_room([])
    assert view["room_id"] is None
    assert view["tasks"] == {}
    assert view["rev"] is None


def test_rounds_budget_and_user_say_reset():
    events = _base_events()  # e1 open/e2 s1/e3 s2/e4 t1/e5 t2/e6 say(user)
    for i in range(7, 7 + 60):
        events.append(
            _ev(i, "task", {"task_id": "t1", "change": "doing"}, by="seat:s1")
        )
    view = project_room(events)
    assert view["rounds"] == 60
    assert view["round_budget"] == 60
    assert view["round_budget_exhausted"] is True

    # 人说话清零
    view2 = project_room(
        events + [_ev(80, "say", {"text": "继续"}, by="user")]
    )
    assert view2["rounds"] == 0
    assert view2["round_budget_exhausted"] is False

    # 非 user 发言不清零
    view3 = project_room(
        events + [_ev(80, "say", {"text": "收到"}, by="conductor")]
    )
    assert view3["rounds"] == 60
    assert view3["round_budget_exhausted"] is True


def test_review_invalidated_by_later_task_change():
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t1", "change": "done"}, by="seat:s1"),
        _ev(8, "task", {"task_id": "t2", "change": "done"}, by="seat:s2"),
        _ev(9, "review", {"seat_id": "s1", "summary": "复核通过"}),
    ]
    view = project_room(events)
    assert view["review_complete"] is True
    assert view["review_event"] == "e9"

    # 复核后再改任务 → 复核作废
    view2 = project_room(
        events + [_ev(10, "task", {"task_id": "t1", "change": "need"}, by="seat:s1")]
    )
    assert view2["review_complete"] is False
    assert view2["review_event"] is None

    # 非法 review（未知座位/空摘要）忽略
    view3 = project_room(
        events
        + [
            _ev(10, "task", {"task_id": "t1", "change": "need"}, by="seat:s1"),
            _ev(11, "review", {"seat_id": "s9", "summary": "x"}),
            _ev(12, "review", {"seat_id": "s1", "summary": "  "}),
        ]
    )
    assert view3["review_complete"] is False
    assert len(view3["reviews"]) == 1


def test_dispatch_id_recorded_on_seat_last_dispatch():
    events = _base_events() + [
        _ev(
            7,
            "task",
            {"task_id": "t1", "change": "doing", "dispatch_id": "room-t1-e4"},
            by="seat:s1",
            on_rev="e4",
        ),
    ]
    view = project_room(events)
    assert view["seats"]["s1"]["last_dispatch_id"] == "room-t1-e4"
    assert view["seats"]["s2"]["last_dispatch_id"] is None


def test_afresh_resets_seat_dispatch_and_marks_event():
    events = _base_events() + [
        _ev(
            7,
            "task",
            {"task_id": "t1", "change": "doing", "dispatch_id": "room-t1-e4"},
            by="seat:s1",
            on_rev="e4",
        ),
        _ev(8, "afresh", {"seat_id": "s1", "reason": "会话丢失"}),
    ]
    view = project_room(events)
    assert view["seats"]["s1"]["last_dispatch_id"] is None
    assert view["seats"]["s1"]["afresh_event"] == "e8"

    # 未知座位 afresh 忽略
    view2 = project_room(events + [_ev(9, "afresh", {"seat_id": "s9"})])
    assert view2["seats"]["s1"]["afresh_event"] == "e8"


def test_cas_same_rank_tie_break_numeric_across_digit_boundary():
    # e9(done? no) doing 与 e10 need 同进度：后到者按数值序 e10 > e9 应胜
    events = _base_events() + [
        _ev(7, "task", {"task_id": "t1", "change": "doing"}, by="seat:s1", on_rev="e4"),
        _ev(9, "task", {"task_id": "t1", "change": "doing"}, by="seat:s2", on_rev="e4"),
        _ev(10, "task", {"task_id": "t1", "change": "need"}, by="seat:s1", on_rev="e4"),
    ]
    view = project_room(events)
    t1 = view["tasks"]["t1"]
    assert t1["state"] == "need"
    assert t1["rev"] == "e10"
    assert t1["others"] == []
