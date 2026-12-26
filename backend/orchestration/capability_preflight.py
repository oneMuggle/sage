"""子任务能力预检（M4，2026-12-26）。

会话 f62999e2 复盘：planner 把本地仓库分析任务派给 ``researcher``（工具集只有
web_search / web_fetch / http_download / memory_search / browser_*），子代理
没有任何文件读取能力 → 7 个任务全部输出"未能核实"。派发前缺少
"任务所需能力 ⊆ 该角色有效工具" 的校验（参考 claw-code
``allowed_tools_for_subagent`` + 派发前拒绝、ZCode spawn 前 ConfigurationError、
hermes 工具集取父集合交集、minimax ``canDelegate``）。

本模块：

- :func:`infer_required_capabilities` —— 由任务 goal/writes 文本推断所需能力
  （file_read / file_write / web / bash）；
- :func:`capabilities_from_tools` / :func:`effective_capabilities` —— 角色
  profile.tools → 能力集（fail-open：角色缺失/DB 不可用时返回 None，不误改派）；
- :func:`preflight_agent_for_task` —— 不满足时按 :data:`FALLBACK_ORDER`
  找具备能力的角色自动改派；
- :func:`adjust_agent_hint` —— planner 层一行的便捷包装。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Set

from backend.agents.profiles import get_enabled_agent

__all__ = [
    "FILE_READ_TOOLS",
    "FILE_WRITE_TOOLS",
    "WEB_TOOLS",
    "EXEC_TOOLS",
    "FALLBACK_ORDER",
    "capabilities_from_tools",
    "effective_capabilities",
    "infer_required_capabilities",
    "preflight_agent_for_task",
    "adjust_agent_hint",
]

#: 只读文件/代码检索工具名（具备任一 → file_read）。
FILE_READ_TOOLS = frozenset(
    {
        "read_file",
        "list_dir",
        "grep_search",
        "glob_search",
        "file_summary",
        "codebase_search",
        "symbol_search",
    }
)
FILE_WRITE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch"})
WEB_TOOLS = frozenset({"web_search", "web_fetch", "http_download"})
EXEC_TOOLS = frozenset({"bash", "repl", "execute_code"})

# 需求推断信号（小写匹配；中英混合）。
_FILE_READ_SIGNALS = (
    "仓库", "源码", "代码", "项目", "文件", "目录", "读取",
    "repo", "file", ".py", ".ts", "package.json", "requirements", "ci.yml",
)
_FILE_WRITE_SIGNALS = (
    "修改代码", "写入文件", "编辑文件", "改代码", "重构", "修复",
    "实现功能", "write_file", "apply_patch",
)
_WEB_SIGNALS = ("web_search", "web_fetch", "联网", "网页", "网上检索", "网上搜索")
_BASH_SIGNALS = ("bash", "命令行", "执行命令", "shell")

#: 能力不足时的改派候选顺序（先只读分析角色，再 coder/primary/researcher）。
FALLBACK_ORDER = ("code-analyst", "coder", "primary", "researcher")


def capabilities_from_tools(tools: Optional[Iterable[Any]]) -> Set[str]:
    """角色工具列表 → 能力集。"""
    tool_set = {str(t) for t in (tools or [])}
    caps: Set[str] = set()
    if tool_set & FILE_READ_TOOLS:
        caps.add("file_read")
    if tool_set & FILE_WRITE_TOOLS:
        caps.add("file_write")
    if tool_set & WEB_TOOLS:
        caps.add("web")
    if tool_set & EXEC_TOOLS:
        caps.add("bash")
    return caps


def effective_capabilities(agent_id: Optional[str]) -> Optional[Set[str]]:
    """角色有效能力集；角色不存在/已禁用/读取失败 → None（fail-open）。"""
    if not agent_id:
        return None
    try:
        profile = get_enabled_agent(agent_id)
    except Exception:  # noqa: BLE001 — DB 不可用时不误改派
        return None
    if profile is None:
        return None
    return capabilities_from_tools(profile.get("tools") or [])


def infer_required_capabilities(
    goal: Any, writes: Optional[Iterable[Any]] = None
) -> Set[str]:
    """由任务 goal 文本（+ 写范围）推断所需能力。"""
    text = str(goal or "").lower()
    required: Set[str] = set()
    if any(sig in text for sig in _FILE_READ_SIGNALS):
        required.add("file_read")
    if any(sig in text for sig in _FILE_WRITE_SIGNALS) or (writes):
        required.add("file_write")
    if any(sig in text for sig in _WEB_SIGNALS):
        required.add("web")
    if any(sig in text for sig in _BASH_SIGNALS):
        required.add("bash")
    return required


def preflight_agent_for_task(
    agent_id: str,
    goal: Any,
    writes: Optional[Iterable[Any]] = None,
) -> Dict[str, Any]:
    """能力预检：不满足时返回改派建议。

    Returns:
        ``{"agent_id": final_agent, "changed": bool, "missing": [...], "reason": str}``
    """
    required = infer_required_capabilities(goal, writes)
    if not required:
        return {"agent_id": agent_id, "changed": False, "missing": [], "reason": ""}
    current = effective_capabilities(agent_id)
    if current is not None and required <= current:
        return {"agent_id": agent_id, "changed": False, "missing": [], "reason": ""}
    missing = sorted(required - (current or set()))
    for candidate in FALLBACK_ORDER:
        if candidate == agent_id:
            continue
        caps = effective_capabilities(candidate)
        if caps is not None and required <= caps:
            return {
                "agent_id": candidate,
                "changed": True,
                "missing": missing,
                "reason": f"{agent_id} 缺少能力 {missing}，改派 {candidate}",
            }
    return {
        "agent_id": agent_id,
        "changed": False,
        "missing": missing,
        "reason": f"无具备能力 {missing} 的可派发角色，保持 {agent_id}",
    }


def adjust_agent_hint(
    agent_id: str,
    goal: Any,
    writes: Optional[Iterable[Any]] = None,
) -> str:
    """planner 便捷包装：返回（可能改派后的）agent_id。"""
    return str(preflight_agent_for_task(agent_id, goal, writes)["agent_id"])
