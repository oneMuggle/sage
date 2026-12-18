"""可派发 agent 校验（从 planner.py 外提以遵守 800 行架构棘轮，行为不变）。"""

from __future__ import annotations


def is_dispatchable_agent(agent_id: str) -> bool:
    """agent_id 当前是否可被 ChatDispatcher 派发（存在且启用）。

    F4 (2026-08-12): LLM 可能产出已下线/不存在的角色（如 content_writer、
    editor），若照单全收，ChatDispatcher._run_subagent 会因
    ``get_enabled_agent()`` 返回 None 而快速失败（spec §5.1），整批子任务
    failed。这里在 planner 源头静默丢弃非法 hint，conductor 后续以默认
    角色执行。

    判定用与 _run_subagent 完全相同的 ``get_enabled_agent()``（读 SQLite
    运行时状态），保证 planner 放行的 hint 一定能成功派发：
    - 内存注册表 ``get_agent_registry()`` 不反映 SQLite enabled 状态
      （toggle_agent 禁用后仍残留，用它校验会漏掉"已注册但禁用"一半）
    - 自定义 agent 只存 SQLite 不在内存注册表，必须走 SQLite 查询

    延迟 import 避免任何循环引用；每任务一次 SQLite 查询（≤8 任务，
    开销可忽略）。
    """
    from backend.agents.profiles import get_enabled_agent

    return get_enabled_agent(agent_id) is not None
