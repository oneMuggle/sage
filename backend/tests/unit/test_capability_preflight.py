# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M4 回归：子任务能力预检 + code-analyst 角色（会话 f62999e2 复盘）。

f62999e2 实测：planner 把本地仓库分析派给 researcher（只有 web/memory 工具），
7 个任务全部 "未能核实"。修复：code-analyst 只读角色 + planner/运行期能力预检改派。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import pytest

from backend.orchestration import capability_preflight as cp

pytestmark = pytest.mark.unit


def test_capabilities_from_tools():
    assert cp.capabilities_from_tools(["web_search", "memory_search"]) == {"web"}
    assert cp.capabilities_from_tools(["read_file", "grep_search"]) == {"file_read"}
    assert cp.capabilities_from_tools(["read_file", "write_file"]) == {
        "file_read",
        "file_write",
    }
    assert cp.capabilities_from_tools(["bash"]) == {"bash"}
    assert cp.capabilities_from_tools([]) == set()
    assert cp.capabilities_from_tools(None) == set()


def test_infer_required_capabilities():
    assert "file_read" in cp.infer_required_capabilities("分析本地仓库的代码质量")
    assert "file_write" in cp.infer_required_capabilities("修复 backend 的 bug")
    assert "file_write" in cp.infer_required_capabilities("随便", writes=["src/x.py"])
    assert "web" in cp.infer_required_capabilities("web_search 调研最新资料")
    assert "bash" in cp.infer_required_capabilities("用 bash 跑一遍测试")
    assert cp.infer_required_capabilities("写一首关于秋天的诗") == set()


_FAKE_PROFILES: Dict[str, Dict[str, Any]] = {
    "researcher": {"id": "researcher", "tools": ["web_search", "memory_search"]},
    "code-analyst": {
        "id": "code-analyst",
        "tools": ["read_file", "list_dir", "grep_search", "glob_search", "memory_search"],
    },
    "coder": {
        "id": "coder",
        "tools": ["read_file", "write_file", "edit_file", "bash"],
    },
    "primary": {"id": "primary", "tools": ["read_file", "write_file", "bash", "web_fetch"]},
    "writer": {"id": "writer", "tools": ["read_file", "write_file"]},
}


def _fake_get_enabled(agent_id: str) -> Optional[Dict[str, Any]]:
    return _FAKE_PROFILES.get(agent_id)


@pytest.fixture(autouse=True)
def _patch_profiles(monkeypatch):
    monkeypatch.setattr(cp, "get_enabled_agent", _fake_get_enabled)


def test_preflight_reroutes_researcher_to_code_analyst():
    """f62999e2 核心回归：本地仓库分析派给 researcher → 改派 code-analyst。"""
    verdict = cp.preflight_agent_for_task("researcher", "分析本地仓库的代码质量")
    assert verdict["changed"] is True
    assert verdict["agent_id"] == "code-analyst"
    assert "file_read" in verdict["missing"]


def test_preflight_keeps_capable_agent():
    verdict = cp.preflight_agent_for_task("code-analyst", "分析本地仓库的代码质量")
    assert verdict["changed"] is False
    assert verdict["agent_id"] == "code-analyst"
    # web 任务给 researcher 不需要改派
    web = cp.preflight_agent_for_task("researcher", "web_search 调研最新资料")
    assert web["changed"] is False
    # 无能力信号的任务不动
    none = cp.preflight_agent_for_task("researcher", "写一首关于秋天的诗")
    assert none["changed"] is False


def test_preflight_reroutes_write_task_to_coder():
    verdict = cp.preflight_agent_for_task("researcher", "实现新功能并修复测试")
    assert verdict["changed"] is True
    assert verdict["agent_id"] == "coder"


def test_preflight_fail_open_when_agent_unknown():
    """角色不存在/DB 不可用 → 能力视为 None，但不无端改派到别的角色。"""
    # 占位角色不在 _FAKE_PROFILES → effective None → 候选里 primary/coder 满足 →
    # 会改派（有可用角色时）。校验改派目标具备所需能力：
    verdict = cp.preflight_agent_for_task("ghost-agent", "分析仓库文件")
    assert verdict["agent_id"] in {"code-analyst", "coder", "primary"}
    # 无任何候选满足（web 需求且 researcher 不可用）→ 原样返回
    saved = dict(_FAKE_PROFILES)
    try:
        _FAKE_PROFILES.clear()
        _FAKE_PROFILES["ghost-agent"] = {"id": "ghost-agent", "tools": []}
        no_cand = cp.preflight_agent_for_task("ghost-agent", "web_search 联网检索")
        assert no_cand["changed"] is False
        assert no_cand["agent_id"] == "ghost-agent"
    finally:
        _FAKE_PROFILES.clear()
        _FAKE_PROFILES.update(saved)


def test_adjust_agent_hint_wrapper():
    assert cp.adjust_agent_hint("researcher", "分析本地仓库") == "code-analyst"
    assert cp.adjust_agent_hint("writer", "写报告") == "writer"


def test_code_analyst_default_agent_seed_shape():
    from backend.agents.profiles import create_default_agents

    analyst = next(a for a in create_default_agents() if a.id == "code-analyst")
    assert "read_file" in analyst.tools
    assert "list_dir" in analyst.tools
    assert "grep_search" in analyst.tools
    assert "glob_search" in analyst.tools
    # 只读角色：无写/执行/出网工具
    for forbidden in ("write_file", "edit_file", "apply_patch", "bash", "web_search"):
        assert forbidden not in analyst.tools


def test_planner_sanitize_applies_capability_preflight():
    from backend.orchestration.planner import sanitize_llm_plan_tasks

    tasks = sanitize_llm_plan_tasks(
        [
            {
                "id": "t1",
                "title": "代码质量分析",
                "description": "分析本地仓库 core 模块的代码质量，给出文件路径证据",
                "agent_hint": "researcher",
            },
            {
                "id": "t2",
                "title": "联网调研",
                "description": "web_search 调研业界实践并总结",
                "agent_hint": "researcher",
            },
        ]
    )
    assert tasks[0]["parameters"]["agent_hint"] == "code-analyst"
    assert tasks[1]["parameters"]["agent_hint"] == "researcher"
