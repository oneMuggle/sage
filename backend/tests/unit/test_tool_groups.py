"""重型工具组延迟加载（2026-12-25 M10）单测。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.domain.network_policy import NetworkPolicy
from backend.domain.tool_policy import ToolPolicy
from backend.tools import ToolRegistry, register_all_tools
from backend.tools.tool_groups import (
    DEFAULT_DEFERRED_GROUPS,
    ENV_DEFERRED_GROUPS,
    activate_chat_deferred_groups,
    get_deferred_group_manager,
    get_session_groups,
    groups_for_text,
    groups_for_tool_names,
    resolve_deferred_groups,
)

pytestmark = pytest.mark.unit


def _default_registry():
    registry = ToolRegistry()
    register_all_tools(registry, policy=ToolPolicy(), network_policy=NetworkPolicy())
    return registry


def test_default_deferred_groups(monkeypatch):
    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    assert resolve_deferred_groups() == DEFAULT_DEFERRED_GROUPS
    assert DEFAULT_DEFERRED_GROUPS == (
        "office",
        "design",
        "browser",
        "multimodal",
        "schedule",
        "sage_config",
        "literature_research",
        "document_parse",
        "self_status",
        "worklog",
    )


def test_env_override_and_unknown_ignored(monkeypatch):
    monkeypatch.setenv(ENV_DEFERRED_GROUPS, "browser, no_such_group")
    assert resolve_deferred_groups() == ("browser",)
    monkeypatch.setenv(ENV_DEFERRED_GROUPS, "none")
    assert resolve_deferred_groups() == ()
    monkeypatch.setenv(ENV_DEFERRED_GROUPS, "")
    assert resolve_deferred_groups() == ()


def test_groups_for_tool_names():
    assert groups_for_tool_names(
        ["office_list", "design_generate", "bash", "read_file"]
    ) == ("office", "design")
    assert groups_for_tool_names(["browser_navigate"]) == ("browser",)
    assert groups_for_tool_names(["bash"]) == ()
    # P1-2：前缀不可表达的组走精确名反查
    assert groups_for_tool_names(["generate_image"]) == ("multimodal",)
    assert groups_for_tool_names(["parse_document"]) == ("document_parse",)
    assert groups_for_tool_names(["sage_doctor"]) == ("self_status",)


def test_groups_for_text_keywords():
    assert groups_for_text("把这份内容整理成 Word 文档并导出 .docx") == ("office",)
    assert groups_for_text("帮我建 word 到桌面") == ("office",)
    assert groups_for_text("把这个 pdf 转成图片") == ("office",)
    assert groups_for_text("帮我做个 landing page 原型设计") == ("design",)
    assert groups_for_text("用浏览器登录那个网站") == ("browser",)
    assert groups_for_text("你好，今天天气怎么样") == ()
    assert groups_for_text("") == ()


def test_groups_for_text_new_groups():
    """P1-2 新增组的关键词激活（保守匹配）。"""
    assert groups_for_text("帮我截图看看这个网页") == ("browser",)
    assert groups_for_text("生成一张图片") == ("multimodal",)
    assert groups_for_text("把这段语音转文字") == ("multimodal",)
    assert groups_for_text("每天提醒我喝水") == ("schedule",)
    assert groups_for_text("查一下 sage_doctor 状态") == ("self_status",)
    assert groups_for_text("帮我记一条工作日志") == ("worklog",)
    assert groups_for_text("跑一下科研流水线") == ("literature_research",)
    assert groups_for_text("解析这个文档给我摘要") == ("document_parse",)
    assert groups_for_text("修改 sage 配置") == ("sage_config",)


def test_groups_for_text_review_m2_regressions():
    """review M2：误触发收紧 + 中文边界漏触补齐。"""
    # 误触发（收紧后不再命中）
    assert groups_for_text("修改 nginx 配置") == ()
    assert groups_for_text("我每天都要上班，帮我跑一下测试") == ()
    assert groups_for_text("整理一下每周例会纪要") == ()
    assert groups_for_text("看看 worklog_service.py 的实现") == ()
    # 漏触（补足自然表达 / 中文相邻 OCR）
    assert groups_for_text("帮我ocr一下这张图") == ("multimodal",)
    assert groups_for_text("帮我打开这个网页看看") == ("browser",)
    assert groups_for_text("帮我看看这个网页的内容") == ("browser",)
    assert groups_for_text("访问这个网站") == ("browser",)
    assert groups_for_text("帮我跑一下自检") == ("self_status",)


def test_default_install_defers_heavy_groups(monkeypatch):
    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    registry = _default_registry()
    names = set(registry.list_names())
    # 延迟族不在 eager 面里（P1-2 扩容：browser/multimodal/schedule/... 共 10 组）
    assert "office_list" not in names
    assert "office_create" not in names
    assert "design_generate" not in names
    assert "browser_navigate" not in names
    assert "generate_image" not in names
    assert "schedule_task" not in names
    # 非延迟族仍在
    assert "read_file" in names
    assert "bash" in names
    assert "web_search" in names
    # 元工具在场
    assert "load_tool_group" in names
    mgr = get_deferred_group_manager(registry)
    assert mgr is not None
    assert set(mgr.available_groups()) == {
        "office",
        "design",
        "browser",
        "multimodal",
        "schedule",
        "sage_config",
        "literature_research",
        "document_parse",
        "self_status",
        "worklog",
    }
    assert mgr.loaded_groups() == ()
    # 显式加载后延迟族工具出现
    assert mgr.load("browser")[1] == "loaded"
    assert "browser_navigate" in registry.list_names()


def test_env_none_restores_full_registration(monkeypatch):
    monkeypatch.setenv(ENV_DEFERRED_GROUPS, "none")
    registry = _default_registry()
    names = set(registry.list_names())
    assert "office_list" in names
    assert "design_generate" in names
    assert "load_tool_group" not in names
    assert get_deferred_group_manager(registry) is None


def test_manager_load_is_idempotent(monkeypatch):
    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    registry = _default_registry()
    mgr = get_deferred_group_manager(registry)

    installed, status = mgr.load("office")
    assert status == "loaded"
    assert "office_list" in installed
    assert "office_list" in registry.list_names()

    again, status2 = mgr.load("office")
    assert again == []
    assert status2 == "already_loaded"
    assert mgr.loaded_groups() == ("office",)

    missing, status3 = mgr.load("nope")
    assert missing == []
    assert status3 == "unknown"


def test_load_tool_group_tool_execute(monkeypatch):
    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    registry = _default_registry()
    tool = registry.get("load_tool_group")

    result = tool.execute(group="design")
    assert result.success is True
    assert result.content["status"] == "loaded"
    assert "design_generate" in result.content["loaded"]
    assert "design_generate" in registry.list_names()

    again = tool.execute(group="design")
    assert again.success is True
    assert again.content["status"] == "already_loaded"

    bad = tool.execute(group="ghost")
    assert bad.success is False
    assert "unknown_tool_group" in (bad.error or "")


def _patch_session_store(monkeypatch, session_id: str):
    """内存会话元数据替身：SessionRepository.get/update。"""
    from backend.data.session_repo import SessionRepository

    state = {"metadata": None}
    monkeypatch.setattr(
        SessionRepository,
        "get",
        lambda self, sid: (
            SimpleNamespace(metadata=state["metadata"]) if sid == session_id else None
        ),
    )

    def _update(self, sid, **kwargs):
        if "metadata" in kwargs:
            state["metadata"] = kwargs["metadata"]
        return True

    monkeypatch.setattr(SessionRepository, "update", _update)
    return state


def test_activate_chat_deferred_groups_persists_and_replays(monkeypatch):
    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    state = _patch_session_store(monkeypatch, "s-m10")

    registry = _default_registry()
    activated = activate_chat_deferred_groups(
        registry, "s-m10", text="请把内容导出为 .docx"
    )
    assert activated == ["office"]
    assert "office_list" in registry.list_names()
    assert get_session_groups("s-m10") == ("office",)
    meta = json.loads(state["metadata"])
    assert meta["tool_groups"] == ["office"]

    # 新回合（新注册表）：即使本轮没有关键词，持久化清单也会重放
    fresh = _default_registry()
    assert "office_list" not in fresh.list_names()
    activate_chat_deferred_groups(fresh, "s-m10")
    assert "office_list" in fresh.list_names()


def test_activate_chat_deferred_groups_office_scope_and_tool_names(monkeypatch):
    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    _patch_session_store(monkeypatch, "s-grp")

    registry = _default_registry()
    activated = activate_chat_deferred_groups(registry, "s-grp", office_scope=True)
    assert activated == ["office"]

    registry2 = _default_registry()
    activate_chat_deferred_groups(
        registry2, "s-grp", tool_names=["design_generate", "bash"]
    )
    # office 来自持久化重放；design 来自 tool_names 反查
    assert "design_generate" in registry2.list_names()
    assert set(get_session_groups("s-grp")) == {"office", "design"}


def test_eager_plus_deferred_equals_all_builtin_names(monkeypatch):
    """eager 面 + 全部延迟组补装 == 关闭延迟时的全量注册面。"""
    from backend.domain.tool_names import ALL_BUILTIN_TOOL_NAMES

    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    registry = _default_registry()
    mgr = get_deferred_group_manager(registry)
    for group in mgr.available_groups():
        assert mgr.load(group)[1] == "loaded"
    assert set(registry.list_names()) == set(ALL_BUILTIN_TOOL_NAMES)


def test_ensure_group_loaded_for_tool(monkeypatch):
    """P2-T1：延迟组按需补装兜底——返回「调用结束时该工具是否可解析」（review H1/H2）。"""
    from backend.tools.tool_groups import ensure_group_loaded_for_tool

    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    registry = _default_registry()
    assert "browser_navigate" not in registry.list_names()

    assert ensure_group_loaded_for_tool(registry, "browser_navigate") is True
    assert "browser_navigate" in registry.list_names()
    # 已在表内 / 非延迟内置工具 → 已可用，仍返回 True（幂等语义）
    assert ensure_group_loaded_for_tool(registry, "browser_navigate") is True
    assert ensure_group_loaded_for_tool(registry, "bash") is True
    assert ensure_group_loaded_for_tool(registry, "") is False
    # review H2：前缀伪工具名不得加载整组、不得虚报 True
    fresh = _default_registry()
    assert ensure_group_loaded_for_tool(fresh, "browser_nonexistent") is False
    assert "browser_launch" not in fresh.list_names()


def test_ensure_group_cold_paths(monkeypatch):
    """review M6：无管理器 / 无 get 的 registry / mgr.load 抛异常 → fail-open False。"""
    from backend.tools.tool_groups import ensure_group_loaded_for_tool

    class _NoMgrRegistry:
        def get(self, name):
            return None

        def list_names(self):
            return []

    # 真走到「无延迟组管理器」分支（工具缺失且 registry 无 deferred_tool_groups）
    assert ensure_group_loaded_for_tool(_NoMgrRegistry(), "browser_navigate") is False
    # registry 无 get → 异常兜底 False
    assert ensure_group_loaded_for_tool(object(), "browser_navigate") is False

    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    registry = _default_registry()
    mgr = get_deferred_group_manager(registry)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(type(mgr), "load", _boom)
    assert ensure_group_loaded_for_tool(registry, "browser_navigate") is False


def test_ensure_group_persists_current_session(monkeypatch):
    """review M3：按需补装的组记入当前会话元数据（跨轮重放，与 load_tool_group 同语义）。"""
    from backend.tools import context as tool_context
    from backend.tools.tool_groups import ensure_group_loaded_for_tool

    monkeypatch.delenv(ENV_DEFERRED_GROUPS, raising=False)
    state = _patch_session_store(monkeypatch, "s-ensure")
    monkeypatch.setattr(
        tool_context,
        "current_tool_context",
        lambda: SimpleNamespace(session_id="s-ensure"),
    )

    registry = _default_registry()
    assert ensure_group_loaded_for_tool(registry, "browser_navigate") is True
    meta = json.loads(state["metadata"])
    assert meta["tool_groups"] == ["browser"]


def test_record_session_groups_serialized(monkeypatch):
    """P2-T1（§257 review L1）：并发首轮激活不同组不得互相覆盖（读改写加锁）。"""
    import threading
    import time as time_module

    from backend.data.session_repo import SessionRepository
    from backend.tools.tool_groups import record_session_groups

    state = {"metadata": None}
    active = {"n": 0, "overlap": False}

    def fake_get(self, sid):
        active["n"] += 1
        if active["n"] > 1:
            active["overlap"] = True
        # 拉长临界区：无锁实现下第二个线程会读到旧 metadata → 合并覆盖丢组
        time_module.sleep(0.05)
        row = SimpleNamespace(metadata=state["metadata"])
        active["n"] -= 1
        return row

    def fake_update(self, sid, **kwargs):
        if "metadata" in kwargs:
            state["metadata"] = kwargs["metadata"]
        return True

    monkeypatch.setattr(SessionRepository, "get", fake_get)
    monkeypatch.setattr(SessionRepository, "update", fake_update)

    t1 = threading.Thread(target=record_session_groups, args=("s-race", ["office"]))
    t2 = threading.Thread(target=record_session_groups, args=("s-race", ["browser"]))
    t1.start()
    t2.start()
    t1.join(5)
    t2.join(5)

    assert not t1.is_alive()
    assert not t2.is_alive()
    assert active["overlap"] is False, "读改写在锁内串行，不得并发进入 get"
    meta = json.loads(state["metadata"])
    assert set(meta["tool_groups"]) == {"office", "browser"}


def test_record_session_groups_parse_failure_no_overwrite(monkeypatch):
    """review M5：metadata 解析失败时不回写（避免整列覆盖清空既有元数据）。"""
    from backend.data.session_repo import SessionRepository
    from backend.tools.tool_groups import record_session_groups

    state = {"metadata": "{not-json", "updates": 0}

    monkeypatch.setattr(
        SessionRepository,
        "get",
        lambda self, sid: SimpleNamespace(metadata=state["metadata"]),
    )

    def fake_update(self, sid, **kwargs):
        state["updates"] += 1
        return True

    monkeypatch.setattr(SessionRepository, "update", fake_update)

    record_session_groups("s-bad", ["office"])
    assert state["updates"] == 0
    assert state["metadata"] == "{not-json"


def test_record_session_groups_holds_write_txn_during_merge(setup_test_db, monkeypatch):
    """P4-T3：读-改-写在 BEGIN IMMEDIATE 写事务内——读取与写回之间并发写者必须
    等待（多进程/多 worker 下不得穿插提交造成丢组）。"""
    import sqlite3

    from backend.data.database import get_database
    from backend.data.session_repo import SessionRepository
    from backend.tools.tool_groups import record_session_groups

    session = SessionRepository().create("s-txn")
    db_path = get_database().db_path
    real_get = SessionRepository.get
    unlocked = {"seen": False}

    def spy_get(self, session_id):
        row = real_get(self, session_id)
        # 模拟另一进程在「本进程读取之后、写回之前」尝试写入：写锁已被
        # BEGIN IMMEDIATE 持有 → 第二连接拿不到写锁（旧实现下能拿到）。
        other = sqlite3.connect(db_path, timeout=0.05)
        try:
            try:
                other.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                pass  # 期望：写锁被我方事务持有，拿不到
            else:
                unlocked["seen"] = True
        finally:
            other.close()
        return row

    monkeypatch.setattr(SessionRepository, "get", spy_get)
    record_session_groups(session.id, ["office"])
    monkeypatch.setattr(SessionRepository, "get", real_get)

    assert unlocked["seen"] is False
    row = SessionRepository().get(session.id)
    assert json.loads(row.metadata)["tool_groups"] == ["office"]
