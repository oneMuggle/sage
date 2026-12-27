"""Agent Hive P1：座位命名 room_names + 派活规则 room_scheduler 单测。

覆盖：name_seats 唯一/超池补名/避让 existing；ready_task_ids 依赖就绪与悬空；
idle_seat_ids 排除 busy；suggest_next：for 限定、tried 跳过、offered 递增到
named、named 已点不再点、paused/finished → None、无 idle → None。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from backend.orchestration.hive.room_names import (
    SEAT_NAME_POOL,
    SEAT_THEME_NAME,
    name_seats,
)
from backend.orchestration.hive.room_scheduler import (
    UNREAD_OMIT_THRESHOLD,
    build_wake_text,
    idle_seat_ids,
    no_offer_reason,
    pending_wakes,
    ready_task_ids,
    suggest_next,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# room_names
# ---------------------------------------------------------------------------


def test_name_seats_unique_and_pool_order():
    names = name_seats(3)
    assert len(names) == 3
    assert len(set(names)) == 3
    assert names == list(SEAT_NAME_POOL[:3])
    assert SEAT_THEME_NAME == "蜜源植物"


def test_name_seats_skips_existing_and_overflows_pool():
    existing = list(SEAT_NAME_POOL[:2])
    names = name_seats(2, existing=existing)
    assert names == list(SEAT_NAME_POOL[2:4])

    # 超池补 蜂N（且避让已有 蜂1）
    want = len(SEAT_NAME_POOL) - 2 + 2
    names = name_seats(want, existing=[SEAT_NAME_POOL[0], "蜂1"])
    assert len(names) == want
    assert len(set(names)) == want
    assert "蜂2" in names
    assert "蜂1" not in names

    assert name_seats(0) == []


# ---------------------------------------------------------------------------
# view 构造器（只喂调度需要的字段）
# ---------------------------------------------------------------------------


def _seat(sid: str) -> Dict[str, Any]:
    return {"seat_id": sid, "name": sid, "agent_id": "researcher"}


def _task(
    tid: str,
    state: str = "open",
    needs: List[str] = None,  # type: ignore[assignment]
    assignee: str = None,  # type: ignore[assignment]
    tried: List[str] = None,  # type: ignore[assignment]
    for_seat: str = None,  # type: ignore[assignment]
) -> Dict[str, Any]:
    return {
        "task_id": tid,
        "state": state,
        "needs": list(needs or []),
        "assignee": assignee,
        "tried": list(tried or []),
        "for_seat": for_seat,
    }


def _view(
    seats: List[str],
    tasks: List[Dict[str, Any]],
    paused: bool = False,
    finished: bool = False,
) -> Dict[str, Any]:
    return {
        "seats": {sid: _seat(sid) for sid in seats},
        "seat_order": list(seats),
        "tasks": {t["task_id"]: t for t in tasks},
        "task_order": [t["task_id"] for t in tasks],
        "paused": paused,
        "finished": finished,
    }


# ---------------------------------------------------------------------------
# room_scheduler
# ---------------------------------------------------------------------------


def test_ready_task_ids_respects_needs_and_dangling():
    view = _view(
        ["s1"],
        [
            _task("t1"),
            _task("t2", needs=["t1"]),
            _task("t3", needs=["t1", "t2"]),
            _task("t4", needs=["t404"]),  # 悬空依赖永不就绪
            _task("t5", state="done"),
            _task("t6", state="doing", assignee="s1"),
        ],
    )
    assert ready_task_ids(view) == ["t1"]

    view["tasks"]["t1"]["state"] = "done"
    assert ready_task_ids(view) == ["t2"]

    view["tasks"]["t2"]["state"] = "done"
    assert ready_task_ids(view) == ["t3"]


def test_idle_seat_ids_excludes_busy():
    view = _view(
        ["s1", "s2", "s3"],
        [
            _task("t1", state="doing", assignee="s2"),
            _task("t2", state="done", assignee="s1"),  # done 不占座位
        ],
    )
    assert idle_seat_ids(view) == ["s1", "s3"]


def test_suggest_next_offers_one_seat_then_named():
    view = _view(["s1", "s2"], [_task("t1")])
    # 第一轮：offer 给 s1
    first = suggest_next(view)
    assert first == {"task_id": "t1", "seat_id": "s1", "why": "offer"}
    # s1 看过没接 → 给 s2
    second = suggest_next(view, offered=[("t1", "s1")])
    assert second == {"task_id": "t1", "seat_id": "s2", "why": "offer"}
    # 全员看过 → 点名 s1 一次
    offered = [("t1", "s1"), ("t1", "s2")]
    third = suggest_next(view, offered=offered)
    assert third == {"task_id": "t1", "seat_id": "s1", "why": "named"}
    # 已点名过 → None
    assert suggest_next(view, offered=offered, named=["t1"]) is None


def test_suggest_next_for_seat_only_that_seat():
    view = _view(["s1", "s2"], [_task("t1", for_seat="s2")])
    assert suggest_next(view) == {"task_id": "t1", "seat_id": "s2", "why": "offer"}
    # s2 忙 → 不派给别人（for 只留给指定者）
    view["tasks"]["t1b"] = _task("t1b", state="doing", assignee="s2")
    view["task_order"].append("t1b")
    assert suggest_next(view) is None


def test_suggest_next_skips_tried_seats():
    view = _view(["s1", "s2"], [_task("t1", tried=["s1"])])
    assert suggest_next(view) == {"task_id": "t1", "seat_id": "s2", "why": "offer"}
    # 两个都 tried → 没有候选 → None（留给人）
    view["tasks"]["t1"]["tried"] = ["s1", "s2"]
    assert suggest_next(view) is None


def test_suggest_next_stops_on_paused_finished_or_no_idle():
    assert suggest_next(_view(["s1"], [_task("t1")], paused=True)) is None
    assert suggest_next(_view(["s1"], [_task("t1")], finished=True)) is None
    busy = _view(["s1"], [_task("t1"), _task("t2", state="doing", assignee="s1")])
    assert suggest_next(busy) is None
    assert suggest_next(_view(["s1"], [])) is None


def test_suggest_next_picks_first_ready_task_in_order():
    view = _view(
        ["s1"],
        [
            _task("t1", state="done"),
            _task("t2", needs=["t1"]),
            _task("t3"),
        ],
    )
    assert suggest_next(view) == {"task_id": "t2", "seat_id": "s1", "why": "offer"}


def test_suggest_next_stops_on_round_budget_exhausted():
    view = _view(["s1"], [_task("t1")], )
    view["round_budget_exhausted"] = True
    assert suggest_next(view) is None


def test_no_offer_reason_cases():
    assert no_offer_reason(_view(["s1"], [_task("t1")], finished=True)) == "finished"
    assert no_offer_reason(_view(["s1"], [_task("t1")], paused=True)) == "paused"
    exhausted = _view(["s1"], [_task("t1")])
    exhausted["round_budget_exhausted"] = True
    assert no_offer_reason(exhausted) == "round_budget_exhausted"
    assert no_offer_reason(_view(["s1"], [])) == "no_ready_task"
    busy = _view(["s1"], [_task("t1"), _task("t2", state="doing", assignee="s1")])
    assert no_offer_reason(busy) == "no_idle_seat"
    assert no_offer_reason(_view(["s1"], [_task("t1", tried=["s1"])])) == "exhausted"


# ---------------------------------------------------------------------------
# 唤醒与未读（P1-8）
# ---------------------------------------------------------------------------


def _msg(eid: str, by: str, text: str, to=None) -> Dict[str, Any]:
    return {"event_id": eid, "by": by, "text": text, "to": list(to or []), "time": 1}


def test_pending_wakes_semantics_and_cursor():
    view = _view(["s1", "s2"], [_task("t1")])
    view["title"] = "群"
    view["messages"] = [
        _msg("e2", "conductor", "全员通告"),
        _msg("e3", "user", "开工吧"),
        _msg("e4", "seat:s1", "收到"),
        _msg("e5", "seat:s2", "请 s1 复核", ["s1"]),
    ]
    wakes = {w["seat_id"]: w for w in pending_wakes(view)}
    assert wakes["s1"]["cause"] == "user_say"
    assert wakes["s1"]["unread"] == 3  # e2/e3/e5（自己的 e4 不计）
    assert wakes["s2"]["cause"] == "user_say"
    assert wakes["s2"]["unread"] == 3  # e2/e3/e4（e5 定向 s1 不可见）

    # 游标推进后：s1 仅剩 mention（e5），s2 无未读
    wakes2 = pending_wakes(view, told={"s1": "e3", "s2": "e5"})
    assert len(wakes2) == 1
    assert wakes2[0]["seat_id"] == "s1"
    assert wakes2[0]["cause"] == "mention"
    assert wakes2[0]["unread"] == 1


def test_pending_wakes_agent_broadcast_does_not_wake():
    view = _view(["s1"], [_task("t1")])
    view["messages"] = [_msg("e2", "conductor", "全员通告")]
    assert pending_wakes(view) == []


def test_pending_wakes_user_target_only_and_omission():
    view = _view(["s1", "s2"], [])
    view["messages"] = [_msg("e2", "user", "只看 s2", ["s2"])]
    wakes = {w["seat_id"]: w for w in pending_wakes(view)}
    assert list(wakes) == ["s2"]
    assert wakes["s2"]["cause"] == "user_say"

    big = _view(["s1"], [])
    big["messages"] = [_msg(f"e{i}", "user", f"消息{i}") for i in range(10, 31)]
    wake = pending_wakes(big)[0]
    assert wake["unread"] == 21
    assert wake["omitted"] == 21 - UNREAD_OMIT_THRESHOLD


def test_build_wake_text_latest_state_and_ready_tasks():
    t1 = _task("t1")
    t1["title"] = "结构盘点"
    t2 = _task("t2", for_seat="s2")
    t2["title"] = "写报告"
    view = _view(["s1", "s2"], [t1, t2])
    view["title"] = "分析仓库"
    view["messages"] = [
        _msg("e2", "conductor", "全员通告"),
        _msg("e3", "user", "开工吧"),
    ]
    text = build_wake_text(view, "s1")
    assert "唤醒 · 座位 s1" in text
    assert "未读 2 条：" in text
    assert "- user：开工吧" in text
    assert "当前可认领/指派的任务：" in text
    assert "- t1 结构盘点" in text
    assert "写报告" not in text  # for_seat=s2 的任务不列给 s1

    text2 = build_wake_text(view, "s2", told_event_id="e2")
    assert "未读 1 条：" in text2
    assert "- t1 结构盘点" in text2
    assert "- t2 写报告（for s2）" in text2
