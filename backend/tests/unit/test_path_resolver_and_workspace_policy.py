# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M5 回归：路径解析单一事实源 + 工区/可写根策略（会话 f62999e2 复盘）。

f62999e2 实测三套沙箱不一致：scout 在空 tmp 工区读也校验（读项目全拒）；
编排 lane 读不设界且相对路径按后端进程 CWD 解析（writer 偶然读通仓库）；
主控 bash 无围栏。修复：相对路径按声明工区根解析、读写统一包含判断、
子代理「读会话工区、写 scratch」（writable_roots）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.domain.tool_policy import ToolPolicy
from backend.orchestration.subagent_runner import build_child_tool_policy
from backend.tools.agent_tool import build_readonly_tool_registry
from backend.tools.file_tool import ListDirTool, ReadFileTool, WriteFileTool
from backend.tools.path_resolver import is_within_roots, resolve_tool_path

pytestmark = pytest.mark.unit


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# demo\n", encoding="utf-8")
    sub = ws / "src"
    sub.mkdir()
    (sub / "a.py").write_text("print('hi')\n", encoding="utf-8")
    return ws


@pytest.fixture()
def scratch(tmp_path: Path) -> Path:
    s = tmp_path / "scratch"
    s.mkdir()
    return s


# ---------------------------------------------------------------------------
# path_resolver
# ---------------------------------------------------------------------------


def test_resolve_tool_path_relative_uses_base(ws):
    resolved = resolve_tool_path("README.md", str(ws))
    assert resolved == str((ws / "README.md").resolve())
    assert resolve_tool_path(str(ws / "src" / "a.py")) == str(
        (ws / "src" / "a.py").resolve()
    )
    # 无 base：回落 CWD（旧行为保留给未绑定工作区的调用方）
    assert resolve_tool_path("x/y.txt") == str(Path("x/y.txt").resolve())


def test_is_within_roots(tmp_path, ws, scratch):
    target = str(ws / "src" / "a.py")
    assert is_within_roots(target, [str(ws)]) is True
    assert is_within_roots(target, [str(scratch)]) is False
    assert is_within_roots(target, [str(scratch), str(ws)]) is True
    # 兄弟目录前缀碰撞不误判（/tmp/ws2 不属于 /tmp/ws）
    sibling = tmp_path / "ws2" / "f.txt"
    assert is_within_roots(str(sibling), [str(ws)]) is False
    # .. 穿越被 resolve 消解
    assert is_within_roots(str(ws / ".." / "scratch" / "x"), [str(ws)]) is False
    assert is_within_roots(target, [None, ""]) is False


# ---------------------------------------------------------------------------
# ReadFileTool / ListDirTool：相对路径按 workspace_root 解析 + 读根校验
# ---------------------------------------------------------------------------


def test_read_file_relative_path_resolves_against_workspace_root(ws):
    tool = ReadFileTool(
        policy=ToolPolicy(workspace_root=str(ws)), enforce_workspace=True
    )
    result = tool.execute(path="README.md")
    assert result.success is True
    assert "# demo" in str(result.content)


def test_read_file_rejects_traversal_outside_workspace(ws, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    tool = ReadFileTool(
        policy=ToolPolicy(workspace_root=str(ws)), enforce_workspace=True
    )
    result = tool.execute(path="../secret.txt")
    assert result.success is False
    assert "path_outside_workspace" in (result.error or "")


def test_read_file_extra_writable_roots_are_readable(ws, scratch):
    (scratch / "notes.md").write_text("scratch note", encoding="utf-8")
    policy = ToolPolicy(workspace_root=str(ws), writable_roots=(str(scratch),))
    tool = ReadFileTool(policy=policy, enforce_workspace=True)
    # workspace 内可读
    assert tool.execute(path="README.md").success is True
    # 可写根（scratch）内也可读
    assert tool.execute(path=str(scratch / "notes.md")).success is True


def test_list_dir_relative_path_resolves_against_workspace_root(ws):
    tool = ListDirTool(
        policy=ToolPolicy(workspace_root=str(ws)), enforce_workspace=True
    )
    result = tool.execute(path="src")
    assert result.success is True
    assert any(item["name"] == "a.py" for item in result.content["items"])


def test_scout_readonly_registry_bound_to_session_workspace(ws):
    """f62999e2 核心回归：scout 只读注册表以会话工区为根时能读仓库文件。"""
    registry = build_readonly_tool_registry(ToolPolicy(workspace_root=str(ws)))
    read_tool = registry.get("read_file")
    assert read_tool is not None
    # 相对路径（scout 此前用绝对路径才踩墙/或相对路径按 CWD 拒）
    assert read_tool.execute(path="README.md").success is True
    # 绝对路径（工区内）同样放行
    assert read_tool.execute(path=str(ws / "src" / "a.py")).success is True
    # 工区外仍被拒
    outside = ws.parent / "escape.txt"
    outside.write_text("x", encoding="utf-8")
    res = read_tool.execute(path=str(outside))
    assert res.success is False
    assert "path_outside_workspace" in (res.error or "")


# ---------------------------------------------------------------------------
# WriteFileTool：writable_roots 写隔离 + 相对路径按可写根解析
# ---------------------------------------------------------------------------


def test_write_file_writable_roots_isolates_writes_to_scratch(ws, scratch):
    policy = ToolPolicy(workspace_root=str(ws), writable_roots=(str(scratch),))
    tool = WriteFileTool(policy=policy)
    # 相对路径落在可写根（scratch）内 → 成功
    res = tool.execute(path="notes.md", content="hello")
    assert res.success is True
    assert (scratch / "notes.md").read_text(encoding="utf-8") == "hello"
    # 写会话工区（读根但不可写）→ 拒绝
    denied = tool.execute(path=str(ws / "README.md"), content="overwrite")
    assert denied.success is False
    assert "path_outside_workspace" in (denied.error or "")


def test_write_file_legacy_workspace_root_still_confines(ws, tmp_path):
    tool = WriteFileTool(policy=ToolPolicy(workspace_root=str(ws)))
    ok = tool.execute(path="out.txt", content="abc")
    assert ok.success is True
    assert (ws / "out.txt").read_text(encoding="utf-8") == "abc"
    denied = tool.execute(path=str(tmp_path / "elsewhere.txt"), content="x")
    assert denied.success is False
    assert "path_outside_workspace" in (denied.error or "")


# ---------------------------------------------------------------------------
# build_child_tool_policy：读会话工区 + 写 scratch
# ---------------------------------------------------------------------------


def test_child_policy_reads_session_workspace_writes_scratch(ws, scratch):
    policy = build_child_tool_policy(
        str(scratch), None, session_workspace=str(ws)
    )
    assert policy is not None
    assert policy.workspace_root == str(ws)
    assert policy.writable_roots == (str(scratch),)


def test_child_policy_without_session_workspace_keeps_legacy_shape(scratch):
    policy = build_child_tool_policy(str(scratch), None)
    assert policy is not None
    assert policy.workspace_root == str(scratch)
    assert policy.writable_roots == ()
    # policy_root 缺失且无收紧要求 → None（旧行为）
    assert build_child_tool_policy(None, None) is None
