"""Agent Hive P1-2：conductor 群协作工具（hive_tools）单测。

覆盖：format_room_summary 形状；open→add→offer→doing→done→say→finish 全链路；
错误映射（未知房 / 非法参数）；register_hive_tools 幂等与防御；风险声明。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from backend.domain.risk import RiskClass
from backend.orchestration.hive.room_service import HiveRoomService
from backend.tools.hive_tools import (
    HIVE_DISPATCH_TOOL_NAME,
    HIVE_ROOM_TOOL_NAMES,
    HiveRoomAddTaskTool,
    HiveRoomDispatchNextTool,
    HiveRoomFinishTool,
    HiveRoomNextOfferTool,
    HiveRoomOpenTool,
    HiveRoomReviewTool,
    HiveRoomSayTool,
    HiveRoomTaskChangeTool,
    HiveRoomViewTool,
    HiveRoomWakesTool,
    format_room_summary,
    register_hive_tools,
)

pytestmark = pytest.mark.unit


def _open_room() -> str:
    res = HiveRoomOpenTool().execute(
        title="分析仓库",
        seats=[{"agent_id": "researcher"}, {"agent_id": "writer"}],
    )
    assert res.success is True
    room_id = res.content["room_id"]
    assert "成员：" in res.content["summary"]
    assert "状态：进行中" in res.content["summary"]
    return room_id


def test_format_room_summary_shape():
    view = {
        "room_id": "room-x",
        "title": "分析仓库",
        "each": True,
        "paused": False,
        "finished": False,
        "seats": {
            "s1": {"seat_id": "s1", "name": "苜蓿", "agent_id": "researcher"}
        },
        "seat_order": ["s1"],
        "tasks": {
            "t1": {
                "task_id": "t1",
                "title": "结构盘点",
                "state": "doing",
                "assignee": "s1",
                "needs": [],
                "tried": [],
                "rev": "e5",
            }
        },
        "task_order": ["t1"],
        "messages": [
            {"by": "user", "text": "开干", "to": []},
            {"by": "conductor", "text": "注意边界", "to": ["s1"]},
        ],
        "troubles": [
            {"seat_id": "s1", "reason": "读不到仓库", "task_id": "t1"}
        ],
    }
    text = format_room_summary(view)
    assert text.startswith("群「分析仓库」(room_id=room-x｜状态：进行中｜each 模式)")
    assert "- s1 苜蓿（researcher）" in text
    assert "任务板（1 个：doing 1）：" in text
    assert "- [doing] t1 结构盘点（assigned s1｜rev e5）" in text
    assert "- conductor（to s1）：注意边界" in text
    assert "最近 trouble：s1：读不到仓库" in text

    paused = dict(view, paused=True, each=False)
    assert "状态：已暂停" in format_room_summary(paused)
    finished = dict(view, finished=True)
    assert "状态：已收口" in format_room_summary(finished)


def test_tool_flow_open_add_offer_change_say_finish():
    room_id = _open_room()

    add = HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    assert add.success is True
    assert "[open] t1 结构盘点" in add.content["summary"]

    view = HiveRoomViewTool().execute(room_id=room_id)
    assert view.success is True
    assert view.content["room_id"] == room_id

    offer = HiveRoomNextOfferTool().execute(room_id=room_id)
    assert offer.content["offer"] == {
        "task_id": "t1",
        "seat_id": "s1",
        "why": "offer",
    }
    offer2 = HiveRoomNextOfferTool().execute(room_id=room_id, offered=["t1:s1"])
    assert offer2.content["offer"]["seat_id"] == "s2"
    named = HiveRoomNextOfferTool().execute(
        room_id=room_id, offered=["t1:s1", "t1:s2"]
    )
    assert named.content["offer"]["why"] == "named"

    doing = HiveRoomTaskChangeTool().execute(
        room_id=room_id, task_id="t1", change="doing", by="seat:s1"
    )
    assert doing.success is True
    assert "[doing] t1" in doing.content["summary"]
    assert "assigned s1" in doing.content["summary"]

    done = HiveRoomTaskChangeTool().execute(
        room_id=room_id,
        task_id="t1",
        change="done",
        by="seat:s1",
        report_summary="盘完了",
        made=["report.md"],
    )
    assert done.success is True
    assert "[done] t1" in done.content["summary"]

    said = HiveRoomSayTool().execute(room_id=room_id, text="收尾前再核对")
    assert said.success is True
    assert "conductor：收尾前再核对" in said.content["summary"]

    review = HiveRoomReviewTool().execute(
        room_id=room_id, seat_id="s1", summary="复核通过"
    )
    assert review.success is True
    assert "已复核" in review.content["summary"]

    fin = HiveRoomFinishTool().execute(room_id=room_id)
    assert fin.success is True
    assert fin.content["finished"] is True
    assert "状态：已收口" in fin.content["summary"]


def test_error_mapping_unknown_room_and_bad_args():
    open_bad = HiveRoomOpenTool().execute(title="x", seats=[])
    assert open_bad.success is False
    assert "至少需要一名成员" in open_bad.error

    room_id = _open_room()
    for res in (
        HiveRoomViewTool().execute(room_id="room-nope"),
        HiveRoomAddTaskTool().execute(room_id="room-nope", title="x"),
        HiveRoomTaskChangeTool().execute(
            room_id="room-nope", task_id="t1", change="done"
        ),
        HiveRoomNextOfferTool().execute(room_id="room-nope"),
        HiveRoomSayTool().execute(room_id="room-nope", text="x"),
        HiveRoomFinishTool().execute(room_id="room-nope"),
    ):
        assert res.success is False
        assert "room_not_found" in res.error

    HiveRoomAddTaskTool().execute(room_id=room_id, title="占位任务")
    bad_change = HiveRoomTaskChangeTool().execute(
        room_id=room_id, task_id="t1", change="bogus"
    )
    assert bad_change.success is False
    assert "invalid_change" in bad_change.error

    missing = HiveRoomViewTool().execute(room_id="  ")
    assert missing.success is False


def test_schemas_and_risk_declarations():
    assert HiveRoomOpenTool().name == "hive_room_open"
    assert HiveRoomTaskChangeTool().schema.parameters["properties"]["change"][
        "enum"
    ] == ["open", "doing", "need", "done"]

    assert HiveRoomOpenTool().risk is RiskClass.WRITE_LOCAL
    assert HiveRoomAddTaskTool().risk is RiskClass.WRITE_LOCAL
    assert HiveRoomTaskChangeTool().risk is RiskClass.WRITE_LOCAL
    assert HiveRoomSayTool().risk is RiskClass.WRITE_LOCAL
    assert HiveRoomFinishTool().risk is RiskClass.WRITE_LOCAL
    assert HiveRoomViewTool().risk is RiskClass.READ
    assert HiveRoomNextOfferTool().risk is RiskClass.READ


class _FakeRegistry:
    def __init__(self, raise_on_register: bool = False) -> None:
        self.names: List[str] = []
        self.raise_on_register = raise_on_register

    def register(self, tool: Any) -> None:
        if self.raise_on_register:
            raise RuntimeError("boom")
        self.names.append(tool.name)


class _FakeAgent:
    def __init__(self, registry: Any = None, tools: Any = ("read_file",)) -> None:
        if registry is not None:
            self.tool_registry = registry
        self.profile: Dict[str, Any] = {
            "tools": list(tools) if tools is not None else None
        }


def test_register_hive_tools_idempotent_and_defensive():
    registry = _FakeRegistry()
    agent = _FakeAgent(registry=registry)
    assert register_hive_tools(agent) is True
    assert registry.names == list(HIVE_ROOM_TOOL_NAMES)
    assert "hive_room_open" in agent.profile["tools"]
    assert len(agent.profile["tools"]) == 1 + len(HIVE_ROOM_TOOL_NAMES)

    # 幂等：再调一次不重复追加白名单
    assert register_hive_tools(agent) is True
    for name in HIVE_ROOM_TOOL_NAMES:
        assert agent.profile["tools"].count(name) == 1

    # registry 缺失 → False
    assert register_hive_tools(_FakeAgent()) is False
    # register 抛错 → False（不冒泡）
    assert (
        register_hive_tools(
            _FakeAgent(registry=_FakeRegistry(raise_on_register=True))
        )
        is False
    )
    # profile.tools 为 None（无白名单）→ 仍注册成功
    agent_none = _FakeAgent(registry=_FakeRegistry(), tools=None)
    assert register_hive_tools(agent_none) is True


# ---------------------------------------------------------------------------
# P1-3: hive_room_dispatch_next
# ---------------------------------------------------------------------------


class _DispState:
    def __init__(self, status, output="", error=None, reports=None):
        self.status = status
        self.output = output
        self.error = error
        self.reports = reports


class _FakeDispatcher:
    def __init__(self, outcome="done"):
        self.outcome = outcome
        self.calls = []
        self._states = {}

    async def dispatch(self, tasks):
        self.calls.append(tasks)
        tid = tasks[0]["task_id"]
        if self.outcome == "done":
            self._states[tid] = _DispState(
                "done",
                output="盘完了：共 42 个文件",
                reports=[{"summary": "结构盘点完成", "status": "success"}],
            )
            return "aggregated"
        if self.outcome == "failed":
            self._states[tid] = _DispState("failed", error="boom: 子代理失败")
            return "aggregated"
        raise RuntimeError("budget_exceeded")


@pytest.mark.asyncio()
async def test_dispatch_next_done_writes_back_report_summary():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(
        room_id=room_id, title="结构盘点", details="看目录"
    )
    dispatcher = _FakeDispatcher("done")
    res = await HiveRoomDispatchNextTool(dispatcher).execute(room_id=room_id)
    assert res.success is True
    assert res.content["outcome"] == "done"
    assert res.content["output_summary"] == "结构盘点完成"
    assert res.content["offer"] == {
        "task_id": "t1",
        "seat_id": "s1",
        "why": "offer",
    }
    call = dispatcher.calls[0][0]
    assert call["task_id"] == "room-t1-e4"
    assert call["agent_id"] == "researcher"
    assert "「分析仓库」" in call["goal"]
    assert "结构盘点" in call["goal"]
    view = HiveRoomService().view(room_id)
    task = view["tasks"]["t1"]
    assert task["state"] == "done"
    assert task["assignee"] == "s1"
    assert task["report"]["summary"] == "结构盘点完成"


@pytest.mark.asyncio()
async def test_dispatch_next_trouble_releases_and_failover_to_next_seat():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    failed = _FakeDispatcher("failed")
    res = await HiveRoomDispatchNextTool(failed).execute(room_id=room_id)
    assert res.content["outcome"] == "trouble"
    view = HiveRoomService().view(room_id)
    task = view["tasks"]["t1"]
    assert task["state"] == "open"
    assert task["tried"] == ["s1"]

    # 下一次派活自动换座（s1 已 tried → s2）
    ok = _FakeDispatcher("done")
    res2 = await HiveRoomDispatchNextTool(ok).execute(room_id=room_id)
    assert res2.content["offer"]["seat_id"] == "s2"
    assert ok.calls[0][0]["agent_id"] == "writer"
    assert res2.content["outcome"] == "done"


@pytest.mark.asyncio()
async def test_dispatch_next_none_when_no_ready():
    room_id = _open_room()
    res = await HiveRoomDispatchNextTool(_FakeDispatcher("done")).execute(
        room_id=room_id
    )
    assert res.success is True
    assert res.content["offer"] is None
    assert res.content["outcome"] == "none"
    assert res.content["reason"] == "no_ready_task"


@pytest.mark.asyncio()
async def test_dispatch_next_exception_marks_trouble():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    boom = _FakeDispatcher("raise")
    res = await HiveRoomDispatchNextTool(boom).execute(room_id=room_id)
    assert res.content["outcome"] == "error"
    assert "budget_exceeded" in res.content["error"]
    task = HiveRoomService().view(room_id)["tasks"]["t1"]
    assert task["state"] == "open"
    assert task["tried"] == ["s1"]


@pytest.mark.asyncio()
async def test_dispatch_next_conflict_when_cas_loses():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")

    class _StaleService(HiveRoomService):
        def change_task(self, room_id, task_id, change, **kwargs):
            # 模拟 CAS 落选：返回原 view（任务仍是 open，非 doing）
            return self.view(room_id)

    svc = _StaleService()
    res = await HiveRoomDispatchNextTool(
        _FakeDispatcher("done"), service=svc
    ).execute(room_id=room_id)
    assert res.content["outcome"] == "conflict"
    assert res.content["offer"]["task_id"] == "t1"


def test_register_hive_tools_with_dispatcher_adds_dispatch_tool():
    registry = _FakeRegistry()
    agent = _FakeAgent(registry=registry)
    assert register_hive_tools(agent, _FakeDispatcher()) is True
    assert HIVE_DISPATCH_TOOL_NAME in registry.names
    assert HIVE_DISPATCH_TOOL_NAME in agent.profile["tools"]
    assert len(registry.names) == len(HIVE_ROOM_TOOL_NAMES) + 1
    # 无 dispatch 能力的 dispatcher → 不注册派发工具
    registry2 = _FakeRegistry()
    agent2 = _FakeAgent(registry=registry2)
    assert register_hive_tools(agent2, object()) is True
    assert HIVE_DISPATCH_TOOL_NAME not in registry2.names


@pytest.mark.asyncio()
async def test_dispatch_next_seat_followup_continuity():
    # 单座位房间：同一座位连续两任务 → 第二次派发带 followup_of 继承会话
    res = HiveRoomOpenTool().execute(
        title="独座群", seats=[{"agent_id": "researcher"}]
    )
    room_id = res.content["room_id"]
    HiveRoomAddTaskTool().execute(room_id=room_id, title="任务一")
    d = _FakeDispatcher("done")
    r1 = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r1.content["outcome"] == "done"
    first_id = d.calls[0][0]["task_id"]

    HiveRoomAddTaskTool().execute(room_id=room_id, title="任务二")
    r2 = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r2.content["outcome"] == "done"
    second_call = d.calls[1][0]
    assert second_call["followup_of"] == first_id


def test_finish_tool_note_when_not_finished():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="任务")
    fin = HiveRoomFinishTool().execute(room_id=room_id)
    assert fin.success is True
    assert fin.content["finished"] is False
    assert "整体复核" in fin.content["note"]


@pytest.mark.asyncio()
async def test_each_mode_copies_then_synthesis_gets_upstream_summaries():
    res = HiveRoomOpenTool().execute(
        title="各想各的",
        seats=[{"agent_id": "researcher"}, {"agent_id": "writer"}],
        each=True,
    )
    room_id = res.content["room_id"]
    HiveRoomAddTaskTool().execute(room_id=room_id, title="方案建议")
    d = _FakeDispatcher("done")

    # 副本各自派发（for_seat 锁定），互不可见（副本 goal 无上游块）
    r1 = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r1.content["outcome"] == "done"
    assert r1.content["offer"] == {
        "task_id": "t1-s1",
        "seat_id": "s1",
        "why": "offer",
    }
    assert d.calls[0][0]["agent_id"] == "researcher"
    assert "上游任务结果" not in d.calls[0][0]["goal"]

    r2 = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r2.content["offer"]["task_id"] == "t1-s2"
    assert d.calls[1][0]["agent_id"] == "writer"

    # 两份副本 done → 合成任务就绪，goal 带上游摘要（各成员结论）
    r3 = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r3.content["outcome"] == "done"
    assert r3.content["offer"]["task_id"] == "t1"
    assert d.calls[2][0]["agent_id"] == "researcher"
    goal = d.calls[2][0]["goal"]
    assert "上游任务结果" in goal
    assert "- t1-s1（座位 s1）：结构盘点完成" in goal
    assert "- t1-s2（座位 s2）：结构盘点完成" in goal


@pytest.mark.asyncio()
async def test_needs_upstream_results_injected_into_goal():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    d = _FakeDispatcher("done")
    await HiveRoomDispatchNextTool(d).execute(room_id=room_id)  # t1 done by s1

    add2 = HiveRoomAddTaskTool().execute(
        room_id=room_id, title="写报告", needs=["t1"]
    )
    assert add2.success is True
    r = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r.content["outcome"] == "done"
    goal = d.calls[-1][0]["goal"]
    assert "上游任务结果" in goal
    assert "结构盘点完成" in goal


@pytest.mark.asyncio()
async def test_seat_prior_outputs_injected_into_goal():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    d = _FakeDispatcher("done")
    await HiveRoomDispatchNextTool(d).execute(room_id=room_id)  # t1 done by s1

    HiveRoomAddTaskTool().execute(room_id=room_id, title="写报告")
    r = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r.content["outcome"] == "done"
    goal = d.calls[-1][0]["goal"]
    assert "在本群此前的产出" in goal
    assert "- t1：结构盘点完成" in goal


@pytest.mark.asyncio()
async def test_afresh_goal_rebuilds_context_and_breaks_followup_chain():
    res = HiveRoomOpenTool().execute(
        title="重启群", seats=[{"agent_id": "researcher"}]
    )
    room_id = res.content["room_id"]
    HiveRoomSayTool().execute(room_id=room_id, text="先盘点目录", by="user")
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    d = _FakeDispatcher("done")
    r1 = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r1.content["outcome"] == "done"

    HiveRoomService().afresh(room_id, "s1", reason="会话丢失")

    HiveRoomAddTaskTool().execute(room_id=room_id, title="写报告")
    r2 = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r2.content["outcome"] == "done"
    second = d.calls[1][0]
    assert "followup_of" not in second
    goal = second["goal"]
    assert "【座位重启（afresh）】" in goal
    assert "先盘点目录" in goal


def test_wakes_tool_lists_pending_and_ack_flow():
    room_id = _open_room()
    HiveRoomSayTool().execute(room_id=room_id, text="开工吧", by="user")
    res = HiveRoomWakesTool().execute(room_id=room_id)
    assert res.success is True
    assert res.content["count"] == 2
    assert {w["seat_id"] for w in res.content["wakes"]} == {"s1", "s2"}
    assert all(w["cause"] == "user_say" for w in res.content["wakes"])

    err = HiveRoomWakesTool().execute(room_id="room-nope")
    assert err.success is False
    assert "room_not_found" in err.error


@pytest.mark.asyncio()
async def test_dispatch_acks_on_success_and_keeps_unread_on_failure():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    HiveRoomSayTool().execute(room_id=room_id, text="开工吧", by="user")

    # 失败派发：trouble 不推进游标 → s1 仍待唤醒
    failed = _FakeDispatcher("failed")
    r_fail = await HiveRoomDispatchNextTool(failed).execute(room_id=room_id)
    assert r_fail.content["outcome"] == "trouble"
    names = {
        w["seat_id"]
        for w in HiveRoomWakesTool().execute(room_id=room_id).content["wakes"]
    }
    assert "s1" in names

    # 成功派发（tried s1 → 换 s2）：done 后自动 ack s2
    ok = _FakeDispatcher("done")
    r_ok = await HiveRoomDispatchNextTool(ok).execute(room_id=room_id)
    assert r_ok.content["outcome"] == "done"
    assert r_ok.content["offer"]["seat_id"] == "s2"
    names2 = {
        w["seat_id"]
        for w in HiveRoomWakesTool().execute(room_id=room_id).content["wakes"]
    }
    assert names2 == {"s1"}  # s2 已 ack，s1 未 ack 仍待唤醒


@pytest.mark.asyncio()
async def test_dispatch_ack_does_not_swallow_midrun_messages():
    room_id = _open_room()
    HiveRoomAddTaskTool().execute(room_id=room_id, title="结构盘点")
    HiveRoomSayTool().execute(room_id=room_id, text="开工吧", by="user")

    class _MidSayDispatcher(_FakeDispatcher):
        async def dispatch(self, tasks):
            # 子代理运行期间用户又说话了 → done 后 ack 不应把它标已读
            HiveRoomService().say(room_id, "运行中补充", by="user")
            return await super().dispatch(tasks)

    d = _MidSayDispatcher("done")
    r = await HiveRoomDispatchNextTool(d).execute(room_id=room_id)
    assert r.content["outcome"] == "done"
    wakes = {
        w["seat_id"]: w
        for w in HiveRoomWakesTool().execute(room_id=room_id).content["wakes"]
    }
    assert "s1" in wakes  # 运行期间新发言仍待唤醒
    assert "运行中补充" in wakes["s1"]["wake_text"]
