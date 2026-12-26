"""内置只读代码分析角色 ``code-analyst``（M4，2026-12-26）。

会话 f62999e2 复盘：planner 把本地仓库分析任务派给 ``researcher``（只有
web/memory 工具），子代理无任何文件读取能力 → 7 个任务全部"未能核实"。
本角色提供只读文件/搜索工具，供本地代码质量、结构、依赖治理类分析任务使用。
构造器独立成模块 —— ``profiles.py`` 已在 1329 行架构棘轮基线上，新增逻辑
必须落新模块。
"""

from __future__ import annotations

from typing import Any

from backend.domain.tool_names import CODE_SEARCH_TOOLS, SYMBOL_TOOLS

CODE_ANALYST_SYSTEM_PROMPT = (
    "你是一个只读代码分析 Agent（code-analyst）。用 read_file / list_dir / "
    "grep_search / glob_search / file_summary / symbol_search 只读工具分析本地"
    "仓库：先列目录与关键文件，再抽读核心模块，每条结论给出文件路径证据；"
    "不得修改任何文件（无写工具），无证据的结论标注「未核实」。"
)

#: code-analyst 工具面：只读文件 + 代码检索 + 符号检索 + 记忆检索（无写/执行/出网）。
CODE_ANALYST_TOOLS = (
    "read_file",
    "list_dir",
    *CODE_SEARCH_TOOLS,
    *SYMBOL_TOOLS,
    "memory_search",
)


def code_analyst_profile() -> Any:
    """构造 code-analyst AgentProfile（惰性 import 避免 profiles 循环）。"""
    from backend.agents.profiles import AgentModelConfig, AgentProfile

    return AgentProfile(
        id="code-analyst",
        name="代码分析 Agent",
        role="researcher",
        description="本地仓库只读分析（文件读取/搜索取证），用于代码质量、结构、依赖治理等分析任务",
        system_prompt=CODE_ANALYST_SYSTEM_PROMPT,
        tools=list(CODE_ANALYST_TOOLS),
        memory_access=["episodic", "semantic"],
        model_config=AgentModelConfig(model="gpt-4", temperature=0.3),
        max_iterations=12,
        source="builtin",
    )
