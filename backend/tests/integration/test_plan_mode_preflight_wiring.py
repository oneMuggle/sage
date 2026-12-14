"""P2-M 接线集成测试：plan mode 只读预检（真实 /chat/stream）。

验证 plan_mode=True 的请求经过 ``run_plan_mode_preflight`` 后：
1. 澄清/侦察小节进入尾部易变区（trailing_system），不污染头部 system 前缀；
2. ``scout_facts_detail`` → ``messages.client_meta.scout_facts`` 落库
   （single 终稿行首写语义），刷新后 FactReconBlock 可见。
"""

from __future__ import annotations

import contextlib
import json
from unittest.mock import patch

import pytest

from backend.main import app

pytestmark = pytest.mark.integration

CHAT_STREAM_PATH = "/api/v1/chat/stream"
SESSIONS_PATH = "/api/v1/sessions"

SCOUT_DETAIL = {
    "facts": [
        {"text": "计划模式侦察事实甲", "source": "文档 A"},
        {"text": "计划模式侦察事实乙", "source": ""},
    ],
    "fact_count": 2,
    "truncated": False,
}


def _split(messages) -> dict:
    """把请求消息拆为头部 system / 尾部 system 列表 / 末条 user。"""
    system_texts = [
        str(m.get("content") or "")
        for m in messages
        if isinstance(m, dict) and m.get("role") == "system"
    ]
    assert system_texts, f"请求中无 system 消息: {messages}"
    return {
        "head": system_texts[0],
        "tail_joined": "\n\n".join(system_texts[1:]),
    }


async def _drive_stream(client, session_id: str, message: str, extra=None) -> None:
    payload = {"session_id": session_id, "message": message}
    if extra:
        payload.update(extra)
    create = await client.post(CHAT_STREAM_PATH, json=payload)
    assert create.status_code == 200, create.text
    stream_id = create.json()["streamId"]
    attach = await client.get(f"{CHAT_STREAM_PATH}/{stream_id}")
    assert attach.status_code == 200
    entry = app.state.streams.get(stream_id)
    if entry and entry.task:
        with contextlib.suppress(Exception):
            await entry.task


@pytest.mark.asyncio()
async def test_plan_mode_preflight_tail_and_client_meta(client):
    """plan_mode 请求：预检小节进尾部 + scout_facts 落终稿行 client_meta。"""
    create = await client.post(SESSIONS_PATH, json={"title": "plan 预检接线"})
    assert create.status_code == 200, create.text
    session_id = create.json()["id"]

    captured: dict = {}

    async def fake_preflight(message, emit=None, session_id=None):
        return {
            "clarifications": ["问: 交付格式？\n答: Markdown"],
            "scout_facts": "- 侦察到模块 A",
            "scout_facts_detail": dict(SCOUT_DETAIL),
        }

    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        captured["messages"] = messages
        yield AgentEvent(state=AgentState.DONE, iteration=0, content="计划如下")

    with patch("backend.api.legacy_routes.SageAgent") as mock_agent:
        instance = mock_agent.return_value
        instance.profile = None
        instance.get_available_tools.return_value = []
        instance.run_loop = mock_run_loop
        with patch(
            "backend.orchestration.plan_preflight.run_plan_preflight",
            fake_preflight,
        ):
            await _drive_stream(
                client,
                session_id,
                "帮我规划一次重构",
                extra={"plan_mode": True},
            )

    turn = _split(captured.get("messages"))
    assert "## 需求澄清（用户确认）" in turn["tail_joined"]
    assert "## 事实侦察（只读预研）" in turn["tail_joined"]
    assert "侦察到模块 A" in turn["tail_joined"]
    assert "## 事实侦察（只读预研）" not in turn["head"]

    from backend.data.database import get_database

    cursor = get_database().get_connection().cursor()
    cursor.execute(
        "SELECT client_meta FROM messages "
        "WHERE session_id = ? AND role = 'assistant' ORDER BY created_at, rowid",
        (session_id,),
    )
    rows = cursor.fetchall()
    assert rows, "应至少落一条 assistant 行"
    assert rows[0]["client_meta"], "终稿 assistant 行应挂 client_meta"
    payload = json.loads(rows[0]["client_meta"])
    assert payload["scout_facts"]["fact_count"] == 2
    assert payload["scout_facts"]["facts"] == SCOUT_DETAIL["facts"]
