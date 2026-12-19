"""P1-7 接线回归：技能目录冻结窗口 + 尾部易变块迁移（真实 /chat/stream）。

被测路径（backend/api/legacy_routes.py）：

1. ``<available-skills>`` 清单在会话窗口内**逐字节冻结**：注册表在两轮之间
   变化时，头部 system 的清单块不变（prompt cache 前缀不失效）；
2. 注册表变化以 ``<skill-availability-update>`` 偏差公告追加到**尾部**
   易变区（trailing_system），且不改写用户消息本体；
3. M3 约束/语义资料块（依赖当前消息，每轮不同）迁到尾部，头部只留
   跨轮稳定的元数据/里程碑块；计划模式事实账本同样走尾部；
4. LLM 压缩（``CompactionEventKind.SUMMARY``）结束冻结窗口 —— 下一轮
   重新冻结，新技能并入清单本体。

注册表通过 ``backend.adapters.out.skill.inproc.get_singleton`` 打桩控制；
尾部分块断言基于 ``build_request_messages`` 的产出结构：
``[system, attachments?, *history, trailing_system?, user]``。
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace
from typing import Optional
from unittest.mock import patch

import pytest

from backend.chat.compaction_events import (
    CompactionEvent,
    CompactionEventKind,
    CompactionOutcome,
    CompactionTrigger,
    safe_record_compaction_event,
)
from backend.chat.prefix_stability import (
    prefix_stability_tracker,
    reset_prefix_stability,
)
from backend.chat.skill_catalog_window import reset_skill_catalog_windows
from backend.core.legacy.agent_state import AgentEvent, AgentState
from backend.main import app

pytestmark = pytest.mark.integration

CHAT_STREAM_PATH = "/api/v1/chat/stream"
SESSIONS_PATH = "/api/v1/sessions"


class _FakeRegistry:
    """可控的技能注册表（list_skills 每次调用返回当前 specs）。"""

    def __init__(self, specs: Optional[list] = None) -> None:
        self.specs = list(specs or [])

    def list_skills(self, allowed=None):
        if allowed is None:
            return list(self.specs)
        return [s for s in self.specs if s.name in allowed]


class _PlainSkillAdapter:
    """无 auto_activate 的端口形状（R38 激活结构性探测降级为空）。"""


class _ScopedSkillAdapter:
    """带 ``list_skills`` 的端口形状（专家作用域解析需要读全量技能名）。

    没有 ``auto_activate`` 等方法 → R38 激活结构性探测降级为空（与
    ``_PlainSkillAdapter`` 同效），但作用域解析能拿到技能名。
    """

    def __init__(self, registry: _FakeRegistry) -> None:
        self._registry = registry

    def list_skills(self, allowed=None):
        return self._registry.list_skills(allowed=allowed)


#: 稳定工具 schema（MagicMock 默认返回值带地址，会让前缀指纹每次不同）
_STABLE_TOOLS = [{"name": "read_file", "description": "读文件"}]


@pytest.fixture(autouse=True)
def _reset_p17_singletons():
    """冻结窗口 / 前缀指纹单例是进程级状态，逐测试重置。"""
    reset_skill_catalog_windows()
    reset_prefix_stability()
    yield
    reset_skill_catalog_windows()
    reset_prefix_stability()


def _spec(name: str, description: str = "") -> SimpleNamespace:
    return SimpleNamespace(name=name, description=description)


def _mock_run_loop_done(reply: str, captured: dict):
    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        captured["messages"] = messages
        yield AgentEvent(state=AgentState.THINKING, iteration=0)
        yield AgentEvent(state=AgentState.DONE, iteration=0, content=reply)

    return mock_run_loop


async def _drive_stream(client, session_id: str, message: str, extra=None) -> None:
    """POST /chat/stream → attach → 等 producer 跑完。"""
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
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await entry.task


async def _drive_with_registry(
    client,
    session_id: str,
    message: str,
    registry: _FakeRegistry,
    captured: dict,
    *,
    profile=None,
    skill_adapter=None,
) -> None:
    """驱动一轮聊天：技能注册表打桩 + SageAgent 只捕获消息。

    Args:
        profile: 注入给 agent 的专家档案（``None`` = 主助手，不受限）。
            非 None 时 ``{"skills": [...]}`` 会走专家作用域解析。
        skill_adapter: 覆盖 ``_get_skill_adapter`` 的返回值（作用域解析与
            R38 激活共用该端口）。
    """
    adapter = (
        skill_adapter if skill_adapter is not None else _PlainSkillAdapter()
    )
    with patch(
        "backend.api.legacy_routes._get_skill_adapter",
        return_value=adapter,
    ), patch(
        "backend.adapters.out.skill.inproc.get_singleton",
        return_value=registry,
    ), patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        # profile=None：MagicMock 的 repr 带内存地址，混入头部后会破坏逐字节比对
        MockAgent.return_value.profile = profile
        MockAgent.return_value.get_available_tools.return_value = list(_STABLE_TOOLS)
        MockAgent.return_value.run_loop = _mock_run_loop_done("好", captured)
        await _drive_stream(client, session_id, message)


async def _drive_with_broken_scope(
    client, session_id: str, message: str, registry: _FakeRegistry, captured: dict
) -> None:
    """驱动一轮聊天：技能端口整体抛错 → 专家作用域解析失败（fail-closed）。"""
    with patch(
        "backend.api.legacy_routes._get_skill_adapter",
        side_effect=RuntimeError("scope boom"),
    ), patch(
        "backend.adapters.out.skill.inproc.get_singleton",
        return_value=registry,
    ), patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.profile = {"skills": ["alpha"]}
        MockAgent.return_value.get_available_tools.return_value = list(_STABLE_TOOLS)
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


def _skills_block(head: str) -> str:
    start = head.find("<available-skills>")
    assert start >= 0, f"头部无技能清单块: {head}"
    end = head.find("</available-skills>", start)
    assert end >= 0
    return head[start : end + len("</available-skills>")]


async def _create_session(client, title: str) -> str:
    create = await client.post(SESSIONS_PATH, json={"title": title})
    assert create.status_code == 200, create.text
    return create.json()["id"]


@pytest.mark.asyncio()
async def test_catalog_frozen_across_turns_with_tail_deviation_notice(client):
    """注册表变化不重写头部清单；偏差以尾部公告陈述（用户消息不被改写）。"""
    session_id = await _create_session(client, "P1-7 冻结")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured1: dict = {}
    await _drive_with_registry(client, session_id, "第一轮", registry, captured1)
    turn1 = _split(captured1.get("messages"))
    block1 = _skills_block(turn1["head"])
    assert "- /alpha：技能A" in block1
    assert "skill-availability-update" not in turn1["head"]
    assert "skill-availability-update" not in turn1["tail_joined"]

    # 两轮之间注册表新增 beta
    registry.specs.append(_spec("beta", "技能B"))

    captured2: dict = {}
    await _drive_with_registry(client, session_id, "第二轮", registry, captured2)
    turn2 = _split(captured2.get("messages"))
    # 头部清单逐字节冻结：beta 不进入清单本体
    assert _skills_block(turn2["head"]) == block1
    assert "- /beta" not in turn2["head"]
    # 偏差公告在尾部：陈述新增技能、按数据处理
    assert "<skill-availability-update>" in turn2["tail_joined"]
    assert "`beta`" in turn2["tail_joined"]
    assert "新增技能" in turn2["tail_joined"]
    # 用户消息保持原文（公告不塞进用户消息）
    assert turn2["user"] == "第二轮"


@pytest.mark.asyncio()
async def test_summary_compaction_ends_window_and_refreezes(client):
    """LLM 压缩后窗口结束：下一轮头部清单并入注册表新技能、公告消失。

    走**生产压缩路径的记录入口**（``safe_record_compaction_event`` —— 生产
    的 ``backend/api/chat_session_lifecycle.py`` 与 pipeline 都经它）：窗口
    结束钩子挂在调用点上会漏掉其中一条，挂在这里才覆盖全部路径。
    """
    session_id = await _create_session(client, "P1-7 压缩重冻")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured1: dict = {}
    await _drive_with_registry(client, session_id, "第一轮", registry, captured1)
    assert "- /alpha" in _skills_block(_split(captured1["messages"])["head"])

    registry.specs.append(_spec("beta", "技能B"))

    safe_record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.SUMMARY,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.COMMITTED,
            session_id=session_id,
        )
    )

    captured2: dict = {}
    await _drive_with_registry(client, session_id, "第二轮", registry, captured2)
    turn2 = _split(captured2["messages"])
    # 窗口已结束 → 重新冻结为当前注册表：beta 进入清单本体
    assert "- /beta" in _skills_block(turn2["head"])
    # 新冻结基线 == 活体 → 无偏差公告
    assert "skill-availability-update" not in turn2["tail_joined"]


@pytest.mark.asyncio()
async def test_m3_blocks_and_plan_fact_ledger_go_to_tail(client):
    """M3 约束/语义资料与计划事实账本在尾部；元数据/里程碑留在头部。"""
    session_id = await _create_session(client, "P1-7 尾部迁移")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured: dict = {}
    fake_binding = SimpleNamespace(workspace_path="/tmp/p17-fake-ws")
    from backend.data.database import get_database

    conn = get_database().get_connection()
    conn.execute(
        "INSERT OR REPLACE INTO projects (id, path, name, created_at, last_opened_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("p1", "/tmp/p17-fake-ws", "P1", 1, 1),
    )
    conn.execute("UPDATE sessions SET project_id = ? WHERE id = ?", ("p1", session_id))
    conn.commit()
    with patch(
        "backend.api.legacy_routes._get_skill_adapter",
        return_value=_PlainSkillAdapter(),
    ), patch(
        "backend.adapters.out.skill.inproc.get_singleton",
        return_value=registry,
    ), patch(
        "backend.office.session_workspace.get_workspace_binding",
        return_value=fake_binding,
    ), patch(
        "backend.chat.project_context.build_project_metadata_block",
        return_value="META-HEAD-BLOCK",
    ), patch(
        "backend.chat.project_context.build_project_stage_milestones_block",
        return_value="STAGE-HEAD-BLOCK",
    ), patch(
        "backend.chat.project_context.build_constraints_block",
        return_value="CONSTRAINTS-TAIL-BLOCK",
    ), patch(
        "backend.chat.project_context.build_project_materials_block_semantic",
        return_value="MATERIALS-TAIL-BLOCK",
    ), patch(
        "backend.orchestration.fact_context.load_fact_context",
        return_value="FACT-TAIL-BLOCK",
    ), patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        MockAgent.return_value.profile = None
        MockAgent.return_value.run_loop = _mock_run_loop_done("好", captured)
        await _drive_stream(
            client, session_id, "看下 @a.py", extra={"plan_mode": True}
        )

    turn = _split(captured.get("messages"))
    assert "META-HEAD-BLOCK" in turn["head"]
    assert "STAGE-HEAD-BLOCK" in turn["head"]
    assert "CONSTRAINTS-TAIL-BLOCK" in turn["tail_joined"]
    assert "MATERIALS-TAIL-BLOCK" in turn["tail_joined"]
    assert "FACT-TAIL-BLOCK" in turn["tail_joined"]
    for block in (
        "CONSTRAINTS-TAIL-BLOCK",
        "MATERIALS-TAIL-BLOCK",
        "FACT-TAIL-BLOCK",
    ):
        assert block not in turn["head"], f"{block} 不应进入头部前缀"


@pytest.mark.asyncio()
async def test_prefix_fingerprint_stable_across_frozen_turns(client):
    """窗口内清单冻结 → 头部 system 逐字节不变 → 前缀指纹不漂移。

    两轮之间**注册表新增技能**：若冻结失效，头部清单会变（head2 != head1）
    且指纹漂移 —— 所以本用例真正验证的是"冻结"，而不是"注册表恰好没变"。
    """
    session_id = await _create_session(client, "P1-7 前缀指纹")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured1: dict = {}
    await _drive_with_registry(client, session_id, "第一轮", registry, captured1)
    head1 = _split(captured1.get("messages"))["head"]
    # 首轮建立基线，不算漂移
    assert prefix_stability_tracker().last_drifted(session_id) is False
    assert prefix_stability_tracker().observation_count(session_id) == 1

    registry.specs.append(_spec("beta", "技能B"))  # 注册表变了

    captured2: dict = {}
    await _drive_with_registry(client, session_id, "第二轮", registry, captured2)
    head2 = _split(captured2.get("messages"))["head"]
    # 两轮头部 system 逐字节一致（清单冻结 + 其余头部块稳定）
    assert head2 == head1
    assert prefix_stability_tracker().last_drifted(session_id) is False
    # 观测确实落到了该会话（否则上面的 last_drifted=False 是"没观测到"的假绿）
    assert prefix_stability_tracker().observation_count(session_id) == 2
    assert prefix_stability_tracker().has_session(session_id) is True


@pytest.mark.asyncio()
async def test_prefix_drift_detected_after_window_reset(client):
    """窗口结束（LLM 压缩）后清单并入新技能 → 头部变化 → 指纹漂移被记录。

    这是漂移检测的**正向**用例：与"窗口内不漂移"配对，证明检测器不是恒
    False（否则归因会把所有缓存断裂都推给 unknown）。
    """
    session_id = await _create_session(client, "P1-7 漂移检出")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured1: dict = {}
    await _drive_with_registry(client, session_id, "第一轮", registry, captured1)
    head1 = _split(captured1.get("messages"))["head"]
    assert prefix_stability_tracker().last_drifted(session_id) is False

    registry.specs.append(_spec("beta", "技能B"))
    safe_record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.SUMMARY,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.COMMITTED,
            session_id=session_id,
        )
    )

    t_before = int(time.time() * 1000) - 1
    captured2: dict = {}
    await _drive_with_registry(client, session_id, "第二轮", registry, captured2)
    t_after = int(time.time() * 1000) + 1000

    head2 = _split(captured2.get("messages"))["head"]
    assert head2 != head1
    assert "- /beta" in _skills_block(head2)
    assert prefix_stability_tracker().last_drifted(session_id) is True
    # 归因用的时间窗查询同样能看到这次漂移
    assert (
        prefix_stability_tracker().drifted_between(session_id, t_before, t_after)
        is True
    )


@pytest.mark.asyncio()
async def test_mechanical_compaction_keeps_window_frozen(client):
    """机械压缩（floor 回退）不结束窗口 → 清单继续冻结，偏差走公告。"""
    session_id = await _create_session(client, "P1-7 机械压缩")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured1: dict = {}
    await _drive_with_registry(client, session_id, "第一轮", registry, captured1)
    block1 = _skills_block(_split(captured1.get("messages"))["head"])

    registry.specs.append(_spec("beta", "技能B"))
    safe_record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.MECHANICAL,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.COMMITTED,
            session_id=session_id,
        )
    )

    captured2: dict = {}
    await _drive_with_registry(client, session_id, "第二轮", registry, captured2)
    turn2 = _split(captured2.get("messages"))
    # 窗口未结束 → 头部清单仍冻结
    assert _skills_block(turn2["head"]) == block1
    assert "- /beta" not in turn2["head"]
    # 偏差以公告形式进尾部
    assert "<skill-availability-update>" in turn2["tail_joined"]


@pytest.mark.asyncio()
async def test_wildcard_scope_does_not_refreeze_on_registry_change(client):
    """专家声明通配作用域时，注册表变化**不得**被误判成作用域变化。

    窗口身份必须是**静态声明**（``frozenset({"*"})``），不是展开后的允许集：
    通配符按当前注册表展开，注册表一变化允许集就变 → 若拿允许集当窗口
    身份，本轮就会重冻 → 头部清单被重写 → 冻结窗口的核心目的失效。
    """
    session_id = await _create_session(client, "P1-7 通配作用域")
    registry = _FakeRegistry([_spec("alpha", "技能A")])
    profile = {"skills": ["*"]}

    captured1: dict = {}
    await _drive_with_registry(
        client,
        session_id,
        "第一轮",
        registry,
        captured1,
        profile=profile,
        skill_adapter=_ScopedSkillAdapter(registry),
    )
    turn1 = _split(captured1.get("messages"))
    block1 = _skills_block(turn1["head"])
    assert "- /alpha：技能A" in block1

    registry.specs.append(_spec("beta", "技能B"))

    captured2: dict = {}
    await _drive_with_registry(
        client,
        session_id,
        "第二轮",
        registry,
        captured2,
        profile=profile,
        skill_adapter=_ScopedSkillAdapter(registry),
    )
    turn2 = _split(captured2.get("messages"))
    # 头部清单逐字节冻结（作用域键未变）
    assert _skills_block(turn2["head"]) == block1
    assert "- /beta" not in turn2["head"]
    # 新技能以尾部公告告知
    assert "<skill-availability-update>" in turn2["tail_joined"]
    assert "`beta`" in turn2["tail_joined"]


@pytest.mark.asyncio()
async def test_scope_failure_keeps_frozen_catalog(client):
    """作用域解析失败（fail-closed）→ 沿用既有冻结清单，头部字节不变。

    作用域键（专家静态声明）必须与窗口一致才允许沿用 —— 否则 peek 返回
    None → 空清单（不跨专家泄漏技能名）。
    """
    session_id = await _create_session(client, "P1-7 作用域失败")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured1: dict = {}
    await _drive_with_registry(
        client,
        session_id,
        "第一轮",
        registry,
        captured1,
        profile={"skills": ["alpha"]},
        skill_adapter=_ScopedSkillAdapter(registry),
    )
    turn1 = _split(captured1.get("messages"))
    block1 = _skills_block(turn1["head"])
    assert "- /alpha：技能A" in block1

    # 第二轮：技能端口整体抛错 → 作用域解析失败 → fail-closed
    captured2: dict = {}
    await _drive_with_broken_scope(client, session_id, "第二轮", registry, captured2)
    turn2 = _split(captured2.get("messages"))
    # 沿用冻结清单（同一作用域键）→ 头部字节不变
    assert _skills_block(turn2["head"]) == block1
    # 活体状态未知 → 不生成偏差公告（不猜）
    assert "skill-availability-update" not in turn2["tail_joined"]


@pytest.mark.asyncio()
async def test_scope_failure_without_window_yields_no_catalog(client):
    """作用域解析失败且无既有窗口 → 空清单（不广告任何技能），不泄漏。"""
    session_id = await _create_session(client, "P1-7 作用域失败无窗口")
    registry = _FakeRegistry([_spec("alpha", "技能A")])

    captured: dict = {}
    await _drive_with_broken_scope(client, session_id, "第一轮", registry, captured)
    turn = _split(captured.get("messages"))
    assert "<available-skills>" not in turn["head"]
