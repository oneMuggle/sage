"""Agent Hive P1：群存储 + 服务（HiveRoomService）单测。

覆盖：open_room 座位命名；add_task 依赖校验/成环拒绝/重复 id/for_seat；
say；change_task（doing/done 带 report、CAS 落选进 others）；trouble 放回 +
tried；paused/finish 状态列同步与 finished 作废；未知房间；list_rooms；
suggest_next 包装。
"""

from __future__ import annotations

import pytest

from backend.orchestration.hive.room_service import HiveRoomService
from backend.orchestration.hive.room_store import HiveRoomStore

pytestmark = pytest.mark.unit


def _open_two_seat_room(svc: HiveRoomService):
    return svc.open_room(
        "分析仓库",
        [
            {"agent_id": "researcher"},
            {"agent_id": "writer"},
        ],
        cwd="/repo",
    )


def test_open_room_creates_named_seats():
    svc = HiveRoomService()
    view = _open_two_seat_room(svc)
    assert view["title"] == "分析仓库"
    assert view["cwd"] == "/repo"
    assert view["each"] is False
    assert view["seat_order"] == ["s1", "s2"]
    s1 = view["seats"]["s1"]
    assert s1["agent_id"] == "researcher"
    assert s1["name"]
    assert view["seats"]["s2"]["agent_id"] == "writer"
    assert s1["name"] != view["seats"]["s2"]["name"]
    assert view["rev"] == "e3"

    # 显式名字优先 + 生成名避让
    view2 = svc.open_room(
        "带名", [{"agent_id": "researcher", "name": "苜蓿"}, {"agent_id": "writer"}]
    )
    assert view2["seats"]["s1"]["name"] == "苜蓿"
    assert view2["seats"]["s2"]["name"] != "苜蓿"

    with pytest.raises(ValueError, match="至少需要一名成员"):
        svc.open_room("空成员", [])
    with pytest.raises(ValueError, match="成员数量上限"):
        svc.open_room("超员", [{"agent_id": "x"}] * 9)


def test_add_task_defaults_needs_and_validations():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]

    view = svc.add_task(room_id, "结构盘点", details="看目录")
    assert view["task_order"] == ["t1"]
    assert view["tasks"]["t1"]["title"] == "结构盘点"
    view = svc.add_task(room_id, "写报告", needs=["t1"], for_seat="s2")
    assert view["task_order"] == ["t1", "t2"]
    assert view["tasks"]["t2"]["needs"] == ["t1"]
    assert view["tasks"]["t2"]["for_seat"] == "s2"

    with pytest.raises(ValueError, match="unknown_needs"):
        svc.add_task(room_id, "x", needs=["t404"])
    with pytest.raises(ValueError, match="task_exists"):
        svc.add_task(room_id, "重复", task_id="t1")
    with pytest.raises(ValueError, match="unknown_seat"):
        svc.add_task(room_id, "y", for_seat="s9")
    with pytest.raises(ValueError, match="title"):
        svc.add_task(room_id, "  ")


def test_add_task_cycle_rejected():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    svc.add_task(room_id, "a", task_id="a")
    svc.add_task(room_id, "b", task_id="b", needs=["a"])
    # 自依赖：新任务尚不存在 → 走未知依赖分支拦截
    with pytest.raises(ValueError, match="unknown_needs"):
        svc.add_task(room_id, "c", task_id="c", needs=["c"])
    # 成环检测器直测（正常 add 流程引入不了既有任务间的环，防御分支用合成视图验证）
    view = {
        "tasks": {
            "a": {"needs": ["b"]},
            "b": {"needs": ["a"]},
        }
    }
    with pytest.raises(ValueError, match="成环"):
        svc._check_deps_acyclic(view, "c", ["a"])


def test_say_and_to():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    view = svc.say(room_id, "开干", to=["s1"])
    msg = view["messages"][-1]
    assert msg["text"] == "开干"
    assert msg["to"] == ["s1"]
    view = svc.say(room_id, "长" * 5000)
    assert len(view["messages"][-1]["text"]) == 4000
    with pytest.raises(ValueError, match="不可为空"):
        svc.say(room_id, "   ")


def test_change_task_flow_and_report():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    v1 = svc.add_task(room_id, "结构盘点")
    rev = v1["tasks"]["t1"]["rev"]

    view = svc.change_task(room_id, "t1", "doing", by="seat:s1", on_rev=rev)
    task = view["tasks"]["t1"]
    assert task["state"] == "doing"
    assert task["assignee"] == "s1"

    view = svc.change_task(
        room_id,
        "t1",
        "done",
        by="seat:s1",
        on_rev=task["rev"],
        report={"summary": "盘完了", "checks": ["目录列出"], "remaining": []},
        made=["report.md"],
    )
    task = view["tasks"]["t1"]
    assert task["state"] == "done"
    assert task["report"]["summary"] == "盘完了"
    assert task["report"]["checks"] == ["目录列出"]
    assert task["made"] == ["report.md"]

    with pytest.raises(ValueError, match="invalid_change"):
        svc.change_task(room_id, "t1", "bogus")
    with pytest.raises(ValueError, match="task_not_found"):
        svc.change_task(room_id, "t404", "done")


def test_change_task_cas_loser_kept_in_others():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    v1 = svc.add_task(room_id, "结构盘点")
    stale_rev = v1["tasks"]["t1"]["rev"]

    # 先基于 stale_rev 写 done（接受）
    v2 = svc.change_task(room_id, "t1", "done", by="seat:s1", on_rev=stale_rev)
    assert v2["tasks"]["t1"]["state"] == "done"
    # 再拿同一个旧 rev 写 open —— done 不接受回退 → 落选进 others
    v3 = svc.change_task(room_id, "t1", "open", by="seat:s2", on_rev=stale_rev)
    t1 = v3["tasks"]["t1"]
    assert t1["state"] == "done"
    assert len(t1["others"]) == 1
    assert t1["others"][0]["change"] == "open"


def test_trouble_releases_task_and_marks_tried():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    v1 = svc.add_task(room_id, "结构盘点")
    svc.change_task(
        room_id, "t1", "doing", by="seat:s1", on_rev=v1["tasks"]["t1"]["rev"]
    )

    view = svc.trouble(room_id, "读不到仓库", seat_id="s1", task_id="t1")
    t1 = view["tasks"]["t1"]
    assert t1["state"] == "open"
    assert t1["assignee"] is None
    assert t1["tried"] == ["s1"]
    assert view["troubles"][-1]["reason"] == "读不到仓库"
    with pytest.raises(ValueError, match="不可为空"):
        svc.trouble(room_id, "  ")


def test_pause_and_finish_flags_sync_and_invalidation():
    svc = HiveRoomService()
    store = svc._store
    room_id = _open_two_seat_room(svc)["room_id"]
    svc.add_task(room_id, "唯一任务")

    view = svc.set_paused(room_id, True)
    assert view["paused"] is True
    assert store.get_room(room_id)["paused"] == 1
    view = svc.set_paused(room_id, False)
    assert view["paused"] is False
    assert store.get_room(room_id)["paused"] == 0

    # 未全 done 时 finish 被忽略，状态列不变
    view = svc.finish(room_id)
    assert view["finished"] is False
    assert store.get_room(room_id)["status"] == "open"

    svc.change_task(room_id, "t1", "done", by="seat:s1")
    # 全 done 但无整体复核 → finish 仍被忽略
    view = svc.finish(room_id)
    assert view["finished"] is False
    assert store.get_room(room_id)["status"] == "open"

    review_view = svc.review(room_id, "s1", "整体复核通过")
    assert review_view["review_complete"] is True
    view = svc.finish(room_id)
    assert view["finished"] is True
    row = store.get_room(room_id)
    assert row["status"] == "finished"
    assert row["finished_at"] is not None

    # finished 后新增任务 → 旧复核作废，状态列回 open
    view = svc.add_task(room_id, "补漏任务")
    assert view["finished"] is False
    row = store.get_room(room_id)
    assert row["status"] == "open"
    assert row["finished_at"] is None


def test_unknown_room_and_list_rooms():
    svc = HiveRoomService()
    assert svc.view("room-nope") is None
    with pytest.raises(ValueError, match="room_not_found"):
        svc.say("room-nope", "hi")
    with pytest.raises(ValueError, match="room_not_found"):
        svc.suggest_next("room-nope")

    room_id = _open_two_seat_room(svc)["room_id"]
    rooms = svc.list_rooms()
    assert any(r["room_id"] == room_id for r in rooms)


def test_suggest_next_wrapper_and_offered_flow():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    svc.add_task(room_id, "结构盘点")

    offer = svc.suggest_next(room_id)
    assert offer == {"task_id": "t1", "seat_id": "s1", "why": "offer"}
    second = svc.suggest_next(room_id, offered=[("t1", "s1")])
    assert second == {"task_id": "t1", "seat_id": "s2", "why": "offer"}
    named = svc.suggest_next(room_id, offered=[("t1", "s1"), ("t1", "s2")])
    assert named == {"task_id": "t1", "seat_id": "s1", "why": "named"}


def test_store_list_events_after_event_id():
    store = HiveRoomStore()
    svc = HiveRoomService(store=store)
    room_id = _open_two_seat_room(svc)["room_id"]
    all_events = store.list_events(room_id)
    assert [e["event_id"] for e in all_events] == ["e1", "e2", "e3"]
    after = store.list_events(room_id, after_event_id="e1")
    assert [e["event_id"] for e in after] == ["e2", "e3"]
    # 未知房间 append 返回 None
    assert store.append_event("room-nope", "say", "user", {"text": "x"}) is None


def test_review_validations_and_gating():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    with pytest.raises(ValueError, match="unknown_seat"):
        svc.review(room_id, "s9", "x")
    with pytest.raises(ValueError, match="不可为空"):
        svc.review(room_id, "s1", "  ")

    svc.add_task(room_id, "唯一任务")
    svc.change_task(room_id, "t1", "done", by="seat:s1")
    view = svc.review(room_id, "s1", "复核通过")
    assert view["review_complete"] is True
    assert view["reviews"][-1]["summary"] == "复核通过"

    # 复核后再改任务 → 复核作废，finish 被忽略
    svc.change_task(room_id, "t1", "need", by="seat:s1")
    view = svc.finish(room_id)
    assert view["finished"] is False
    assert view["review_complete"] is False


def test_rounds_budget_exhausted_and_user_say_resets():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    svc.add_task(room_id, "唯一任务")
    for _ in range(60):
        svc.change_task(room_id, "t1", "doing", by="seat:s1")
    view = svc.view(room_id)
    assert view["rounds"] == 60
    assert view["round_budget_exhausted"] is True
    assert svc.suggest_next(room_id) is None

    # 人说话清零 → 可继续派活（补一个新任务，空闲座位 s2 接）
    view = svc.say(room_id, "继续", by="user")
    assert view["rounds"] == 0
    assert view["round_budget_exhausted"] is False
    svc.add_task(room_id, "第二任务")
    assert svc.suggest_next(room_id) == {
        "task_id": "t2",
        "seat_id": "s2",
        "why": "offer",
    }


def test_change_task_dispatch_id_recorded_on_seat():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    v1 = svc.add_task(room_id, "结构盘点")
    view = svc.change_task(
        room_id,
        "t1",
        "doing",
        by="seat:s1",
        on_rev=v1["tasks"]["t1"]["rev"],
        dispatch_id="room-t1-e4",
    )
    assert view["seats"]["s1"]["last_dispatch_id"] == "room-t1-e4"
    assert view["seats"]["s2"]["last_dispatch_id"] is None


def test_each_mode_add_task_expands_copies_and_synthesis():
    svc = HiveRoomService()
    room_id = svc.open_room(
        "各想各的",
        [{"agent_id": "researcher"}, {"agent_id": "writer"}],
        each=True,
    )["room_id"]
    view = svc.add_task(room_id, "方案建议", details="给出方案")
    assert view["each"] is True
    assert view["task_order"] == ["t1-s1", "t1-s2", "t1"]
    copies = [view["tasks"]["t1-s1"], view["tasks"]["t1-s2"]]
    assert copies[0]["for_seat"] == "s1"
    assert copies[1]["for_seat"] == "s2"
    assert copies[0]["title"] == "方案建议"
    assert copies[0]["needs"] == []
    assert copies[1]["needs"] == []
    syn = view["tasks"]["t1"]
    assert syn["title"] == "合成：方案建议"
    assert syn["needs"] == ["t1-s1", "t1-s2"]
    assert syn["for_seat"] == "s1"

    with pytest.raises(ValueError, match="each 模式不支持 for_seat"):
        svc.add_task(room_id, "x", for_seat="s1")

    from backend.orchestration.hive.room_scheduler import ready_task_ids

    assert ready_task_ids(svc.view(room_id)) == ["t1-s1", "t1-s2"]
    svc.change_task(room_id, "t1-s1", "done", by="seat:s1")
    svc.change_task(room_id, "t1-s2", "done", by="seat:s2")
    assert ready_task_ids(svc.view(room_id)) == ["t1"]


def test_afresh_validation_and_semantics():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    with pytest.raises(ValueError, match="unknown_seat"):
        svc.afresh(room_id, "s9")

    v1 = svc.add_task(room_id, "结构盘点")
    svc.change_task(
        room_id,
        "t1",
        "doing",
        by="seat:s1",
        on_rev=v1["tasks"]["t1"]["rev"],
        dispatch_id="room-t1-e4",
    )
    assert svc.view(room_id)["seats"]["s1"]["last_dispatch_id"] == "room-t1-e4"
    view = svc.afresh(room_id, "s1", reason="会话丢失")
    assert view["seats"]["s1"]["last_dispatch_id"] is None
    assert view["seats"]["s1"]["afresh_event"]


def test_wakes_and_ack_cursor_flow():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    assert svc.wakes(room_id)["wakes"] == []

    svc.say(room_id, "开工吧", by="user")
    data = svc.wakes(room_id)
    assert {w["seat_id"] for w in data["wakes"]} == {"s1", "s2"}
    assert all(w["cause"] == "user_say" for w in data["wakes"])
    assert "未读 1 条" in data["wakes"][0]["wake_text"]

    ack = svc.ack_wake(room_id, "s1")
    assert ack["told_event_id"]
    assert {w["seat_id"] for w in svc.wakes(room_id)["wakes"]} == {"s2"}

    with pytest.raises(ValueError, match="unknown_seat"):
        svc.ack_wake(room_id, "s9")


def test_add_task_rejects_unsafe_task_id():
    svc = HiveRoomService()
    room_id = _open_two_seat_room(svc)["room_id"]
    with pytest.raises(ValueError, match="invalid_task_id"):
        svc.add_task(room_id, "坏 id", task_id="我的任务")
    with pytest.raises(ValueError, match="invalid_task_id"):
        svc.add_task(room_id, "坏 id", task_id="a b")
    with pytest.raises(ValueError, match="invalid_task_id"):
        svc.add_task(room_id, "过长", task_id="x" * 61)
    # 合法形状（含短横线/下划线）照常
    view = svc.add_task(room_id, "正常", task_id="task_1-ok")
    assert "task_1-ok" in view["tasks"]
