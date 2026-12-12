"""
M4 聊天流自动压缩集成测试

/chat/stream producer 在 run_loop 之前检查会话历史：
1. 超阈值 → 先压缩（mock 摘要 LLM + mock SageAgent.run_loop），
   会话最终包含续接标记 + 本轮回复
2. 压缩失败 → 只记日志，聊天照常完成（压缩失败永不阻塞对话）
"""

import asyncio
import contextlib
import time
from typing import Optional
from unittest.mock import patch

import pytest

from backend.chat.event_projection import events_to_history
from backend.chat.history_context import (
    build_request_messages,
    build_request_messages_from_events,
    db_rows_to_history,
)
from backend.core.legacy.agent_state import AgentEvent, AgentState
from backend.data.database import get_database
from backend.data.session_event_repo import (
    EVENT_COMPACTION_PERFORMED,
    EVENT_MESSAGE_APPENDED,
    SessionEventRepository,
)
from backend.data.session_repo import Message as DbMessage, MessageRepository, SessionRepository
from backend.data.settings_repo import SettingsRepository
from backend.main import app

pytestmark = pytest.mark.integration

CHAT_STREAM_PATH = "/api/v1/chat/stream"
SESSIONS_PATH = "/api/v1/sessions"
DIGEST = "## 目标\n自动压缩集成测试\n## 决策\n无\n## 关键事实\n无\n## 待办事项\n无"


def _seed_over_threshold(session_id: str, n: int = 14) -> None:
    repo = MessageRepository()
    base = int(time.time() * 1000) - 10_000_000  # 远早于本轮消息
    for i in range(n):
        repo.save(
            DbMessage(
                id=f"hist-{i}",
                session_id=session_id,
                role="user" if i % 2 == 0 else "assistant",
                content=f"历史消息内容填充 token 阈值 #{i}" * 3,
                created_at=base + i * 10,
            )
        )


def _mock_run_loop_done(reply: str):
    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        yield AgentEvent(state=AgentState.THINKING, iteration=0)
        yield AgentEvent(state=AgentState.DONE, iteration=0, content=reply)

    return mock_run_loop


async def _drive_stream(client, session_id: str, message: str, extra: Optional[dict] = None) -> None:
    """POST /chat/stream → attach → 等待 producer 跑完。

    ``extra`` 合并进请求体（如显式 api_key/api_url，用于测试请求层
    llm_config 分支）。
    """
    payload = {"session_id": session_id, "message": message}
    if extra:
        payload.update(extra)
    create_stream = await client.post(CHAT_STREAM_PATH, json=payload)
    assert create_stream.status_code == 200, create_stream.text
    stream_id = create_stream.json()["streamId"]
    attach = await client.get(f"{CHAT_STREAM_PATH}/{stream_id}")
    assert attach.status_code == 200
    entry = app.state.streams.get(stream_id)
    if entry and entry.task:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await entry.task


@pytest.mark.asyncio()
async def test_auto_compaction_before_chat_run_loop(client, monkeypatch):
    """超阈值会话发消息 → 历史被压缩 + 续接标记 + 本轮 user/assistant 都在。"""
    # P1-A: final admission 的准入线=阈值，须与种子规模匹配（before≈438 tok，
    # 字符串产物≈433、floor≈387；阈值 435 时压缩触发且各级产物可准入）。
    monkeypatch.setenv("SAGE_COMPACT_THRESHOLD", "435")

    create = await client.post(SESSIONS_PATH, json={"title": "自动压缩"})
    session_id = create.json()["id"]
    SettingsRepository().set("auto_topic_detection", "false")
    _seed_over_threshold(session_id, n=14)

    async def fake_summary_llm(prompt: str) -> str:
        return DIGEST

    monkeypatch.setattr(
        "backend.api.chat_session_lifecycle._build_compaction_llm_callable",
        lambda retry_callback=None: fake_summary_llm,
    )

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.run_loop = _mock_run_loop_done("压缩后的新回复")
        await _drive_stream(client, session_id, "压缩后继续聊天")

    rows = MessageRepository().get_by_session(session_id)
    contents = [r.content for r in rows]

    # 2026-11-05 非破坏压缩：14 条历史全部保留（前 8 条标记 compacted_at），
    # 另加 1 条续接摘要；会话页面可见完整记录。
    assert any(c.startswith("[上下文已压缩] 此前对话摘要如下。") for c in contents)
    assert sum(1 for c in contents if c.startswith("历史消息内容")) == 14
    compacted = [r for r in rows if getattr(r, "compacted_at", None) is not None]
    assert len(compacted) == 8
    # 本轮对话正常完成
    assert "压缩后继续聊天" in contents  # user
    assert "压缩后的新回复" in contents  # assistant
    # 总数 = 14 (保留历史) + 1 (续接) + 2 (本轮) = 17
    assert len(rows) == 17

    sess = SessionRepository().get(session_id)
    assert sess.message_count == 17

    # R38 (2026-09-18): 续接行携带 compact_info，重载后前端据此渲染压缩横幅。
    continuation = next(
        r for r in rows if r.content.startswith("[上下文已压缩] 此前对话摘要如下。")
    )
    info = continuation.to_dict()["compact_info"]
    assert info is not None
    assert info["before"] == 14  # 压缩前历史条数
    assert info["removed"] == 8  # 被摘要替代的前缀长度
    assert info["after"] == 7  # 压缩后条数 (含续接行)
    # 三数自洽 —— 续接摘要自身占一行，故 after 比 before 减去 removed 多一
    assert info["before"] - info["removed"] + 1 == info["after"]

    # P2-C: 续接事件携带 surface replace 元数据，遮蔽集合 == deleted_ids
    events = SessionEventRepository().get_by_session(session_id)
    appended = [e for e in events if e.type == EVENT_MESSAGE_APPENDED]
    continuation_event = next(
        e for e in appended if e.payload.get("id") == continuation.id
    )
    op = continuation_event.surface_op
    assert op is not None
    assert op["op"] == "replace"
    assert op["shadowed_seqs"]
    seq_to_id = {e.seq: str(e.payload.get("id")) for e in appended}
    shadowed_ids = {seq_to_id[seq] for seq in op["shadowed_seqs"]}
    compaction_event = next(
        e for e in events if e.type == EVENT_COMPACTION_PERFORMED
    )
    assert shadowed_ids == set(compaction_event.payload["deleted_ids"])

    # v8: 事件投影消费 surface_op —— 续接摘要位于保留尾之前，且与表投影
    # 逐条一致（真实压缩路径的生产时间戳）
    projected = events_to_history(events)
    assert projected == db_rows_to_history(rows)
    assert "上下文已压缩" in projected[0]["content"]


@pytest.mark.asyncio()
async def test_auto_compaction_failure_never_blocks_chat(client, monkeypatch):
    """摘要 LLM 爆炸 → 聊天照常完成；自动压缩降级为确定性底座并落盘。"""
    monkeypatch.setenv("SAGE_COMPACT_THRESHOLD", "435")

    create = await client.post(SESSIONS_PATH, json={"title": "压缩失败不阻塞"})
    session_id = create.json()["id"]
    SettingsRepository().set("auto_topic_detection", "false")
    _seed_over_threshold(session_id, n=14)

    async def exploding_llm(prompt: str) -> str:
        raise RuntimeError("summary upstream down")

    monkeypatch.setattr(
        "backend.api.chat_session_lifecycle._build_compaction_llm_callable",
        lambda retry_callback=None: exploding_llm,
    )

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.run_loop = _mock_run_loop_done("照常回复")
        await _drive_stream(client, session_id, "还要聊")

    rows = MessageRepository().get_by_session(session_id)
    contents = [r.content for r in rows]

    # P1 fail-open: 14 条历史保留（前 8 条标记）+ 1 条确定性底座 + 本轮 2 条
    assert len(rows) == 17
    fallback = [
        c for c in contents if c.startswith("[上下文已压缩（摘要模型不可用")
    ]
    assert len(fallback) == 1
    assert "<compaction-floor>" in fallback[0]
    compacted = [r for r in rows if getattr(r, "compacted_at", None) is not None]
    assert len(compacted) == 8
    assert "照常回复" in contents
    assert "还要聊" in contents


@pytest.mark.asyncio()
async def test_auto_compaction_prefers_request_llm_config(client, monkeypatch):
    """LOW: 请求自带 api_key/api_url → 自动压缩走该配置组装的 LLMClient。

    覆盖 _maybe_auto_compact_session 的 request-llm_config 分支：
    app_settings 回退路径不应被触达（触达即 fail）。
    """
    monkeypatch.setenv("SAGE_COMPACT_THRESHOLD", "435")

    create = await client.post(SESSIONS_PATH, json={"title": "请求配置优先"})
    session_id = create.json()["id"]
    SettingsRepository().set("auto_topic_detection", "false")
    _seed_over_threshold(session_id, n=14)

    captured = {}

    class FakeLLMClient:
        def __init__(self, config):
            captured["config"] = config

        async def complete(self, prompt: str, retry_callback=None) -> str:
            captured["prompt"] = prompt
            return DIGEST

    monkeypatch.setattr("backend.core.legacy.llm_client.LLMClient", FakeLLMClient)
    monkeypatch.setattr(
        "backend.api.chat_session_lifecycle._build_compaction_llm_callable",
        lambda retry_callback=None: pytest.fail("请求带 llm_config 时不应走 app_settings 回退"),
    )

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.run_loop = _mock_run_loop_done("ok")
        await _drive_stream(
            client,
            session_id,
            "继续聊",
            extra={
                "api_key": "sk-request",
                "api_url": "https://api.example.test/v1",
                "model": "gpt-request-model",
            },
        )

    # 压缩确实使用了请求配置组装的客户端，且收到真实压缩 prompt
    assert captured["config"].model == "gpt-request-model"
    assert captured["config"].api_key == "sk-request"
    assert "对话历史" in captured["prompt"]
    rows = MessageRepository().get_by_session(session_id)
    assert any(r.content.startswith("[上下文已压缩]") for r in rows)


@pytest.mark.asyncio()
async def test_rapid_refill_guard_skips_llm_and_falls_back_to_floor(client, monkeypatch):
    """P0: 连续快速回填超限 → 自动压缩跳过 LLM，直接走确定性 floor。"""
    monkeypatch.setenv("SAGE_COMPACT_THRESHOLD", "100")

    create = await client.post(SESSIONS_PATH, json={"title": "守卫拦截"})
    session_id = create.json()["id"]
    SettingsRepository().set("auto_topic_detection", "false")
    _seed_over_threshold(session_id, n=14)

    from backend.api import chat_session_lifecycle as lifecycle

    guard = lifecycle._get_compaction_guard(session_id)
    now = time.time()
    for offset in (40, 30, 20, 10):
        guard.record(now=now - offset)
    assert guard.consecutive_rapid_refills >= 3

    calls = {"llm": 0}

    async def fake_summary_llm(prompt: str) -> str:
        calls["llm"] += 1
        return DIGEST

    monkeypatch.setattr(
        "backend.api.chat_session_lifecycle._build_compaction_llm_callable",
        lambda retry_callback=None: fake_summary_llm,
    )

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.run_loop = _mock_run_loop_done("守卫后的回复")
        await _drive_stream(client, session_id, "继续")

    # LLM 摘要未被调用，压缩仍落盘为确定性 floor
    assert calls["llm"] == 0
    rows = MessageRepository().get_by_session(session_id)
    assert any("[上下文已压缩（摘要模型不可用" in r.content for r in rows)


# ===== P2-D: 压缩前记忆落盘（memory flush）=====

DIGEST_WITH_FACTS = (
    "## 目标\n压缩落盘测试\n"
    "## 决策\n采用方案A\n"
    "## 涉及文件与代码\nbackend/flush_target.py\n"
    "## 关键事实\n阈值是 435\n"
    "## 待办事项\n核对阈值 435"
)


def _episodic_flush_rows(session_id: str):
    """本会话由压缩记忆落盘写入的 episodic 行（按 tags 标记过滤）。"""
    conn = get_database().get_connection()
    return conn.execute(
        "SELECT content, tags, title FROM memories_episodic "
        "WHERE session_id = ? AND tags LIKE ?",
        (session_id, "%compaction_flush%"),
    ).fetchall()


@pytest.mark.asyncio()
async def test_compaction_flushes_facts_to_memory(client, monkeypatch):
    """压缩成功后，摘要的结构化小节写入 episodic 记忆（tags 标记来源）。"""
    monkeypatch.setenv("SAGE_COMPACT_THRESHOLD", "435")

    create = await client.post(SESSIONS_PATH, json={"title": "压缩记忆落盘"})
    session_id = create.json()["id"]
    SettingsRepository().set("auto_topic_detection", "false")
    _seed_over_threshold(session_id, n=14)

    async def fake_summary_llm(prompt: str) -> str:
        return DIGEST_WITH_FACTS

    monkeypatch.setattr(
        "backend.api.chat_session_lifecycle._build_compaction_llm_callable",
        lambda retry_callback=None: fake_summary_llm,
    )

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.run_loop = _mock_run_loop_done("好")
        await _drive_stream(client, session_id, "继续聊")

    rows = _episodic_flush_rows(session_id)
    contents = [row["content"] for row in rows]
    # 四个结构化小节全部落盘（决策 / 涉及文件 / 关键事实 / 待办）
    assert any("采用方案A" in c for c in contents)
    assert any("backend/flush_target.py" in c for c in contents)
    assert any("阈值是 435" in c for c in contents)
    assert any("核对阈值 435" in c for c in contents)
    # 标题带小节名（记忆详情化的可读标题）
    assert any((row["title"] or "").startswith("压缩摘要 · 决策") for row in rows)


@pytest.mark.asyncio()
async def test_compaction_memory_mode_off_skips_flush(client, monkeypatch):
    """临时聊天（memory_mode=off）：照常压缩，但不把摘要写进记忆。"""
    monkeypatch.setenv("SAGE_COMPACT_THRESHOLD", "435")

    create = await client.post(SESSIONS_PATH, json={"title": "临时聊天不落盘"})
    session_id = create.json()["id"]
    SettingsRepository().set("auto_topic_detection", "false")
    _seed_over_threshold(session_id, n=14)

    async def fake_summary_llm(prompt: str) -> str:
        return DIGEST_WITH_FACTS

    monkeypatch.setattr(
        "backend.api.chat_session_lifecycle._build_compaction_llm_callable",
        lambda retry_callback=None: fake_summary_llm,
    )

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.run_loop = _mock_run_loop_done("好")
        await _drive_stream(
            client, session_id, "临时聊", extra={"memory_mode": "off"}
        )

    # 压缩确实发生（续接摘要落库）
    rows = MessageRepository().get_by_session(session_id)
    assert any(r.content.startswith("[上下文已压缩") for r in rows)
    # 但没有记忆落盘
    assert _episodic_flush_rows(session_id) == []


# ===== v8: 事件投影消费 surface_op =====


@pytest.mark.asyncio()
async def test_event_projection_request_parity_after_two_compactions(client):
    """连续两次压缩后：事件/表投影的请求装配逐字节一致，续接按 surface 位置。"""
    create = await client.post(SESSIONS_PATH, json={"title": "两次压缩投影"})
    session_id = create.json()["id"]
    repo = MessageRepository()
    base = int(time.time() * 1000) - 10_000_000

    u1 = DbMessage(id="v8-u1", session_id=session_id, role="user", content="u1", created_at=base + 1)
    a1 = DbMessage(id="v8-a1", session_id=session_id, role="assistant", content="a1", created_at=base + 2)
    u2 = DbMessage(id="v8-u2", session_id=session_id, role="user", content="u2", created_at=base + 3)
    for m in (u1, a1, u2):
        repo.save(m)
    s1 = DbMessage(
        id="v8-s1",
        session_id=session_id,
        role="assistant",
        content="[摘要一]",
        created_at=u2.created_at - 1,
    )
    repo.replace_prefix_with_continuation(session_id, [u1.id, a1.id], s1)

    u3 = DbMessage(id="v8-u3", session_id=session_id, role="user", content="u3", created_at=base + 10)
    a2 = DbMessage(id="v8-a2", session_id=session_id, role="assistant", content="a2", created_at=base + 11)
    repo.save(u3)
    repo.save(a2)
    s2 = DbMessage(
        id="v8-s2",
        session_id=session_id,
        role="assistant",
        content="[摘要二]",
        created_at=u3.created_at - 1,
    )
    repo.replace_prefix_with_continuation(session_id, [s1.id, u2.id], s2)

    events = SessionEventRepository().get_by_session(session_id)
    rows = MessageRepository().get_by_session(session_id)

    req_events, omitted_events = build_request_messages_from_events(
        "SYS", "下一问", events
    )
    req_rows, omitted_rows = build_request_messages("SYS", "下一问", rows)
    assert (req_events, omitted_events) == (req_rows, omitted_rows)

    history = events_to_history(events)
    assert [h["content"] for h in history] == ["[摘要二]", "u3", "a2"]

    # 第二次 replace 按 surface 位置遮蔽（续接 seq 更大，start_seq > end_seq）
    ops = [
        e.surface_op
        for e in events
        if e.type == EVENT_MESSAGE_APPENDED and e.surface_op is not None
    ]
    assert len(ops) == 2
    assert ops[1]["start_seq"] > ops[1]["end_seq"]
