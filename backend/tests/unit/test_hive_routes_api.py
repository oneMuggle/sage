"""Agent Hive P1：/api/v1/hive/rooms REST 端点测试。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

BASE = "/api/v1/hive/rooms"


def _init_tmp_db(tmp_path, monkeypatch):
    from backend.data import database as db_mod

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "hive.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


def _client():
    import httpx
    from httpx import ASGITransport

    from backend.main import app

    return httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    )


@pytest.mark.asyncio()
async def test_open_room_get_and_list(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    async with _client() as client:
        resp = await client.post(
            BASE,
            json={
                "title": "分析仓库",
                "seats": [
                    {"agent_id": "researcher"},
                    {"agent_id": "writer"},
                ],
                "cwd": "/repo",
            },
        )
        assert resp.status_code == 200
        view = resp.json()
        room_id = view["room_id"]
        assert view["title"] == "分析仓库"
        assert view["seat_order"] == ["s1", "s2"]
        assert view["seats"]["s1"]["agent_id"] == "researcher"

        got = await client.get(f"{BASE}/{room_id}")
        assert got.status_code == 200
        assert got.json()["room_id"] == room_id

        listed = await client.get(BASE)
        assert listed.status_code == 200
        assert any(r["room_id"] == room_id for r in listed.json()["rooms"])

        missing = await client.get(f"{BASE}/room-nope")
        assert missing.status_code == 404

        bad = await client.post(BASE, json={"title": "空", "seats": []})
        assert bad.status_code == 400


@pytest.mark.asyncio()
async def test_task_lifecycle_and_errors(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    async with _client() as client:
        room_id = (
            await client.post(
                BASE,
                json={"title": "群", "seats": [{"agent_id": "researcher"}]},
            )
        ).json()["room_id"]

        resp = await client.post(
            f"{BASE}/{room_id}/tasks", json={"title": "结构盘点"}
        )
        assert resp.status_code == 200
        view = resp.json()
        assert view["task_order"] == ["t1"]
        rev = view["tasks"]["t1"]["rev"]

        doing = await client.post(
            f"{BASE}/{room_id}/tasks/t1/change",
            json={"change": "doing", "on_rev": rev, "by": "seat:s1"},
        )
        assert doing.status_code == 200
        assert doing.json()["tasks"]["t1"]["assignee"] == "s1"

        done = await client.post(
            f"{BASE}/{room_id}/tasks/t1/change",
            json={
                "change": "done",
                "by": "seat:s1",
                "report": {"summary": "盘完了"},
                "made": ["report.md"],
            },
        )
        assert done.status_code == 200
        task = done.json()["tasks"]["t1"]
        assert task["state"] == "done"
        assert task["report"]["summary"] == "盘完了"

        # 非法 change → 400；未知任务 → 400；未知房间 → 404
        bad = await client.post(
            f"{BASE}/{room_id}/tasks/t1/change", json={"change": "bogus"}
        )
        assert bad.status_code == 400
        no_task = await client.post(
            f"{BASE}/{room_id}/tasks/t404/change", json={"change": "done"}
        )
        assert no_task.status_code == 400
        no_room = await client.post(
            f"{BASE}/room-nope/tasks", json={"title": "x"}
        )
        assert no_room.status_code == 404

        # 未知依赖 → 400
        bad_need = await client.post(
            f"{BASE}/{room_id}/tasks", json={"title": "x", "needs": ["t404"]}
        )
        assert bad_need.status_code == 400


@pytest.mark.asyncio()
async def test_say_pause_trouble_finish_and_next_offer(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    async with _client() as client:
        room_id = (
            await client.post(
                BASE,
                json={
                    "title": "群",
                    "seats": [
                        {"agent_id": "researcher"},
                        {"agent_id": "writer"},
                    ],
                },
            )
        ).json()["room_id"]
        await client.post(f"{BASE}/{room_id}/tasks", json={"title": "盘点"})

        offer = await client.get(f"{BASE}/{room_id}/next-offer")
        assert offer.status_code == 200
        assert offer.json()["offer"] == {
            "task_id": "t1",
            "seat_id": "s1",
            "why": "offer",
        }
        offer2 = await client.get(
            f"{BASE}/{room_id}/next-offer", params={"offered": "t1:s1"}
        )
        assert offer2.json()["offer"]["seat_id"] == "s2"

        said = await client.post(
            f"{BASE}/{room_id}/say", json={"text": "开干", "to": ["s1"]}
        )
        assert said.status_code == 200
        assert said.json()["messages"][-1]["text"] == "开干"

        paused = await client.post(
            f"{BASE}/{room_id}/pause", json={"paused": True}
        )
        assert paused.status_code == 200
        assert paused.json()["paused"] is True

        trouble = await client.post(
            f"{BASE}/{room_id}/trouble",
            json={"reason": "读不到", "seat_id": "s1", "task_id": "t1"},
        )
        assert trouble.status_code == 200
        assert trouble.json()["tasks"]["t1"]["tried"] == ["s1"]

        await client.post(
            f"{BASE}/{room_id}/tasks/t1/change", json={"change": "done"}
        )
        await client.post(f"{BASE}/{room_id}/pause", json={"paused": False})
        # 未复核 → finish 被忽略
        not_yet = await client.post(f"{BASE}/{room_id}/finish")
        assert not_yet.status_code == 200
        assert not_yet.json()["finished"] is False

        reviewed = await client.post(
            f"{BASE}/{room_id}/review",
            json={"seat_id": "s1", "summary": "复核通过"},
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["review_complete"] is True

        finished = await client.post(f"{BASE}/{room_id}/finish")
        assert finished.status_code == 200
        assert finished.json()["finished"] is True


@pytest.mark.asyncio()
async def test_afresh_endpoint(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    async with _client() as client:
        room_id = (
            await client.post(
                BASE,
                json={"title": "群", "seats": [{"agent_id": "researcher"}]},
            )
        ).json()["room_id"]
        resp = await client.post(
            f"{BASE}/{room_id}/afresh",
            json={"seat_id": "s1", "reason": "会话丢失"},
        )
        assert resp.status_code == 200
        assert resp.json()["seats"]["s1"]["afresh_event"]
        bad = await client.post(
            f"{BASE}/{room_id}/afresh", json={"seat_id": "s9"}
        )
        assert bad.status_code == 400
        no_room = await client.post(
            f"{BASE}/room-nope/afresh", json={"seat_id": "s1"}
        )
        assert no_room.status_code == 404


@pytest.mark.asyncio()
async def test_wakes_endpoint_and_ack(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    async with _client() as client:
        room_id = (
            await client.post(
                BASE,
                json={
                    "title": "群",
                    "seats": [
                        {"agent_id": "researcher"},
                        {"agent_id": "writer"},
                    ],
                },
            )
        ).json()["room_id"]
        await client.post(f"{BASE}/{room_id}/say", json={"text": "开工吧"})

        wakes = await client.get(f"{BASE}/{room_id}/wakes")
        assert wakes.status_code == 200
        assert {w["seat_id"] for w in wakes.json()["wakes"]} == {"s1", "s2"}

        ack = await client.post(f"{BASE}/{room_id}/wakes/s1/ack")
        assert ack.status_code == 200
        after = await client.get(f"{BASE}/{room_id}/wakes")
        assert {w["seat_id"] for w in after.json()["wakes"]} == {"s2"}

        bad = await client.post(f"{BASE}/{room_id}/wakes/s9/ack")
        assert bad.status_code == 400


@pytest.mark.asyncio()
async def test_events_endpoint_incremental(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    async with _client() as client:
        room_id = (
            await client.post(
                BASE,
                json={"title": "群", "seats": [{"agent_id": "researcher"}]},
            )
        ).json()["room_id"]
        await client.post(f"{BASE}/{room_id}/tasks", json={"title": "任务一"})

        full = await client.get(f"{BASE}/{room_id}/events")
        assert full.status_code == 200
        assert [e["kind"] for e in full.json()["events"]] == [
            "open",
            "seat",
            "add",
        ]

        inc = await client.get(
            f"{BASE}/{room_id}/events", params={"after_event_id": "e2"}
        )
        assert [e["event_id"] for e in inc.json()["events"]] == ["e3"]
        assert inc.json()["count"] == 1

        missing = await client.get(f"{BASE}/room-nope/events")
        assert missing.status_code == 404
