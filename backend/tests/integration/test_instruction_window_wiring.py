"""P2-D 接线回归：项目指令冻结窗口 + 尾部指令更新公告（真实 /chat/stream）。

被测路径（backend/api/legacy_routes.py）：

1. 项目指令块（SAGE.md 等）在「会话首轮 → 下一次 LLM 压缩」窗口内**逐字节
   冻结**：文件在磁盘上变化时头部 system 不变（prompt cache 前缀不失效）；
2. 变化以 ``<project-instructions-update>`` 公告追加到尾部易变区，携带
   变化文件的新内容；用户消息不被改写；
3. LLM 压缩（``SUMMARY`` COMMITTED）结束窗口 —— 下一轮重新冻结，新内容
   并入头部本体、公告消失；``MECHANICAL`` 不结束窗口；
4. 作用域切换（换工作区）以活体重冻，防跨工作区沿用旧指令。

指令文件写在真实 ``tmp_path`` 工作区里；``get_workspace_binding`` 打桩为
该目录，``_user_level_entries`` 打桩为空（防开发机 ``~/.sage/SAGE.md`` 污染）。
尾部分块断言基于 ``build_request_messages`` 的产出结构：
``[system, attachments?, *history, trailing_system?, user]``。
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.chat.compaction_events import (
    CompactionEvent,
    CompactionEventKind,
    CompactionOutcome,
    CompactionTrigger,
    safe_record_compaction_event,
)
from backend.chat.instruction_window import reset_instruction_windows
from backend.chat.prefix_stability import reset_prefix_stability
from backend.chat.skill_catalog_window import reset_skill_catalog_windows
from backend.core.legacy.agent_state import AgentEvent, AgentState
from backend.main import app

pytestmark = pytest.mark.integration

CHAT_STREAM_PATH = "/api/v1/chat/stream"
SESSIONS_PATH = "/api/v1/sessions"
NOTICE_TAG = "<project-instructions-update>"


class _PlainSkillAdapter:
    """无 auto_activate 的端口形状（R38 激活结构性探测降级为空）。"""


@pytest.fixture(autouse=True)
def _reset_p2d_singletons():
    """冻结窗口 / 前缀指纹单例是进程级状态，逐测试重置。"""
    reset_instruction_windows()
    reset_skill_catalog_windows()
    reset_prefix_stability()
    yield
    reset_instruction_windows()
    reset_skill_catalog_windows()
    reset_prefix_stability()


def _mock_run_loop_done(reply: str, captured: dict):
    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        captured["messages"] = messages
        yield AgentEvent(state=AgentState.THINKING, iteration=0)
        yield AgentEvent(state=AgentState.DONE, iteration=0, content=reply)

    return mock_run_loop


async def _drive_stream(client, session_id: str, message: str) -> None:
    """POST /chat/stream → attach → 等 producer 跑完。"""
    create = await client.post(
        CHAT_STREAM_PATH, json={"session_id": session_id, "message": message}
    )
    assert create.status_code == 200, create.text
    stream_id = create.json()["streamId"]
    attach = await client.get(f"{CHAT_STREAM_PATH}/{stream_id}")
    assert attach.status_code == 200
    entry = app.state.streams.get(stream_id)
    if entry and entry.task:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await entry.task


async def _drive_turn(client, session_id: str, workspace, message: str, captured: dict):
    """驱动一轮聊天：工作区绑定 / 指令发现打桩，SageAgent 只捕获消息。"""
    fake_binding = SimpleNamespace(workspace_path=str(workspace))
    with patch(
        "backend.api.legacy_routes._get_skill_adapter",
        return_value=_PlainSkillAdapter(),
    ), patch(
        "backend.office.session_workspace.get_workspace_binding",
        return_value=fake_binding,
    ), patch(
        "backend.chat.project_context._user_level_entries",
        return_value=([], 0),
    ), patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        # profile=None：MagicMock 的 repr 带内存地址，混入头部会破坏逐字节比对
        MockAgent.return_value.profile = None
        MockAgent.return_value.get_available_tools.return_value = [
            {"name": "read_file", "description": "读文件"}
        ]
        MockAgent.return_value.run_loop = _mock_run_loop_done("好", captured)
        await _drive_stream(client, session_id, message)


def _split(messages) -> dict:
    """把请求消息拆为头部 system / 尾部 system 列表 / 末条 user。"""
    assert messages, "run_loop 未收到消息"
    system_texts = [
        str(m.get("content") or "")
        for m in messages
        if isinstance(m, dict) and m.get("role") == "system"
    ]
    assert system_texts, f"请求中无 system 消息: {messages}"
    last = messages[-1]
    assert isinstance(last, dict)
    assert last.get("role") == "user"
    return {
        "head": system_texts[0],
        "tail_joined": "\n\n".join(system_texts[1:]),
        "user": str(last.get("content") or ""),
    }


async def _create_session(client, title: str) -> str:
    create = await client.post(SESSIONS_PATH, json={"title": title})
    assert create.status_code == 200, create.text
    return create.json()["id"]


def _write_instructions(workspace, text: str) -> None:
    (workspace / "SAGE.md").write_text(text, encoding="utf-8")


@pytest.mark.asyncio()
async def test_instruction_frozen_across_turns_with_tail_notice(client, tmp_path):
    """文件变化不重写头部指令块；新内容以尾部公告陈述。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_instructions(workspace, "规则A：使用 ruff")
    session_id = await _create_session(client, "P2-D 指令冻结")

    captured1: dict = {}
    await _drive_turn(client, session_id, workspace, "第一轮", captured1)
    turn1 = _split(captured1["messages"])
    assert "规则A：使用 ruff" in turn1["head"]
    assert NOTICE_TAG not in turn1["tail_joined"]

    # 两轮之间用户编辑指令文件
    _write_instructions(workspace, "规则B：使用 mypy")

    captured2: dict = {}
    await _drive_turn(client, session_id, workspace, "第二轮", captured2)
    turn2 = _split(captured2["messages"])
    # 头部指令块逐字节冻结：新内容不进入头部
    assert turn2["head"] == turn1["head"]
    # 变化以尾部公告陈述，携带新内容
    assert NOTICE_TAG in turn2["tail_joined"]
    assert "已更新" in turn2["tail_joined"]
    assert "规则B：使用 mypy" in turn2["tail_joined"]
    assert "SAGE.md" in turn2["tail_joined"]
    # 用户消息保持原文
    assert turn2["user"] == "第二轮"


@pytest.mark.asyncio()
async def test_summary_compaction_ends_window_and_refreezes(client, tmp_path):
    """LLM 压缩后窗口结束：下一轮头部并入新内容、公告消失。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_instructions(workspace, "规则A")
    session_id = await _create_session(client, "P2-D 压缩重冻")

    captured1: dict = {}
    await _drive_turn(client, session_id, workspace, "第一轮", captured1)
    head1 = _split(captured1["messages"])["head"]
    assert "规则A" in head1

    _write_instructions(workspace, "规则B")

    # 生产压缩路径的记录入口：COMMITTED + SUMMARY 结束窗口
    safe_record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.SUMMARY,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.COMMITTED,
            session_id=session_id,
        )
    )

    captured2: dict = {}
    await _drive_turn(client, session_id, workspace, "第二轮", captured2)
    turn2 = _split(captured2["messages"])
    # 窗口已结束 → 以活体重冻：新内容进入头部本体
    assert "规则B" in turn2["head"]
    assert "规则A" not in turn2["head"]
    # 新冻结基线 == 活体 → 无偏差公告
    assert NOTICE_TAG not in turn2["tail_joined"]


@pytest.mark.asyncio()
async def test_mechanical_compaction_does_not_end_window(client, tmp_path):
    """MECHANICAL 只剪历史、头部仍逐轮重发 → 不结束窗口。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_instructions(workspace, "规则A")
    session_id = await _create_session(client, "P2-D 机械不重冻")

    captured1: dict = {}
    await _drive_turn(client, session_id, workspace, "第一轮", captured1)
    head1 = _split(captured1["messages"])["head"]

    _write_instructions(workspace, "规则B")
    safe_record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.MECHANICAL,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.COMMITTED,
            session_id=session_id,
        )
    )

    captured2: dict = {}
    await _drive_turn(client, session_id, workspace, "第二轮", captured2)
    turn2 = _split(captured2["messages"])
    assert turn2["head"] == head1  # 仍冻结
    assert NOTICE_TAG in turn2["tail_joined"]
    assert "规则B" in turn2["tail_joined"]


@pytest.mark.asyncio()
async def test_workspace_switch_refreezes(client, tmp_path):
    """切换工作区（作用域变化）→ 以新工作区的活体重冻。"""
    ws1 = tmp_path / "ws1"
    ws1.mkdir()
    _write_instructions(ws1, "规则一")
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    _write_instructions(ws2, "规则二")

    session_id = await _create_session(client, "P2-D 作用域切换")
    captured1: dict = {}
    await _drive_turn(client, session_id, ws1, "第一轮", captured1)
    assert "规则一" in _split(captured1["messages"])["head"]

    captured2: dict = {}
    await _drive_turn(client, session_id, ws2, "第二轮", captured2)
    turn2 = _split(captured2["messages"])
    assert "规则二" in turn2["head"]
    assert "规则一" not in turn2["head"]
    # 新基线 == 活体 → 无偏差公告
    assert NOTICE_TAG not in turn2["tail_joined"]
