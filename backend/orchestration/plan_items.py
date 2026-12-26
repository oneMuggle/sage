"""计划项（plan_items）构造与收口（M2，2026-12-26）。

从 ``api/legacy_routes.py`` 抽出（架构棘轮：legacy_routes 已在 3900+ 行基线
上，新逻辑必须落新模块）。职责：

- override 路径：客户端自带 task_id 的计划项 → 透传 + 依赖/写范围/验收归一；
- decompose 路径：Planner Task 列表 → ``t1..tN`` 计划项 —— ``depends_on``
  必须经 ``task_id → tN`` 索引映射（f62999e2 会话故障：直接把内部
  ``task-<uuid12>`` id 写进 depends_on，8 个任务依赖全悬空）；
- finalize：层级归一 → 依赖图归一 + 严格校验（非法边 fail-open 剪除并
  告警）→ 波内写范围重叠注解。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.orchestration.plan_graph import (
    coerce_depends_on,
    normalize_plan_items,
    sanitize_plan_graph,
    validate_plan_graph,
)
from backend.orchestration.planner import normalize_plan_acceptance
from backend.orchestration.write_scope import (
    annotate_plan_write_overlaps,
    normalize_write_scopes,
)

__all__ = [
    "build_override_plan_items",
    "build_decomposed_plan_items",
    "finalize_plan_items",
    "build_plan_items",
]


def build_override_plan_items(
    plan_override: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """override 路径：客户端计划项 → 规范化计划项列表（透传自带 task_id）。"""
    return [
        {
            "task_id": str(it["task_id"]),
            "agent_id": str(it.get("agent_id", "primary")),
            "goal": str(it.get("goal", "")),
            # M2: 容错归一（字符串化列表等）。
            "depends_on": coerce_depends_on(it.get("depends_on")),
            # 层级透传（override 可带 parent；depth 由下方归一化统一重算，
            # 客户端值不作权威）。
            "parent_task_id": it.get("parent_task_id"),
            # M3.3: 预估字段透传（缺省 None，前端可选展示）。
            "estimated_iterations": it.get("estimated_iterations"),
            "complexity": it.get("complexity"),
            # P1-5（2026-12-11）：写范围（告警用，不做硬锁）。
            "writes": normalize_write_scopes(it.get("writes")),
            # P2（2026-12-18）：验收标准透传（override 可选）。
            "acceptance": normalize_plan_acceptance(it.get("acceptance")),
        }
        for it in plan_override
    ]


def build_decomposed_plan_items(plan_tasks: List[Any]) -> List[Dict[str, Any]]:
    """decompose 路径：Planner Task 列表 → ``t1..tN`` 计划项。

    ``Task.blocked_by`` / ``parent_task_id`` 存的是内部 ``task-<uuid12>`` id，
    计划项编号是 ``t1..tN`` —— 两者都必须经 ``_index_by_task_id`` 映射，
    否则依赖边全部悬空（f62999e2 会话 8 任务全断链，波次调度 / 级联失败 /
    上游产出注入全部失效）。
    """
    index_by_task_id = {t.task_id: f"t{i}" for i, t in enumerate(plan_tasks, 1)}
    return [
        {
            "task_id": f"t{i}",
            "agent_id": t.parameters.get("agent_hint", "primary"),
            "goal": t.description or t.name,
            "depends_on": [
                index_by_task_id[dep]
                for dep in list(t.blocked_by or [])
                if dep in index_by_task_id
            ],
            "parent_task_id": (
                index_by_task_id.get(t.parent_task_id)
                if getattr(t, "parent_task_id", None)
                else None
            ),
            "depth": int(getattr(t, "depth", 0) or 0),
            # M3.3: Planner 预估（缺省 None，前端可选展示）。
            "estimated_iterations": t.parameters.get("estimated_iterations"),
            "complexity": t.parameters.get("complexity"),
            # P1-5（2026-12-11）：写范围（planner 可选声明）。
            "writes": list(t.parameters.get("writes") or []),
            # P2（2026-12-18）：模板验收标准透传（可选）。
            "acceptance": normalize_plan_acceptance(t.parameters.get("acceptance")),
        }
        for i, t in enumerate(plan_tasks, 1)
    ]


def finalize_plan_items(
    plan_items: List[Dict[str, Any]],
    logger: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """层级归一 → 依赖图归一 + 校验（fail-open 剪边）→ 写范围重叠注解。"""
    items = normalize_plan_items(plan_items)

    # 层级归一化（spec 2026-09-19）：depth 以后端计算为准，override 传入值
    # 不采信；坏引用/超深 fail-open 剪枝为根。
    try:
        from backend.orchestration.plan_hierarchy import normalize_task_hierarchy

        items = normalize_task_hierarchy(items)
    except Exception as hierarchy_err:  # noqa: BLE001 — 降级铁律
        if logger is not None:
            logger.warning("计划层级归一化失败，回落无层级: %s", hierarchy_err)
        items = [
            {k: v for k, v in item.items() if k not in {"depth", "parent_task_id"}}
            for item in items
        ]

    # M2: 依赖图严格校验 + fail-open 清理 —— 悬空依赖 / 自依赖 / 成环在
    # 入口层暴露并剪边，合法计划零改动。
    errors = validate_plan_graph(items)
    if errors:
        if logger is not None:
            logger.warning(
                "计划依赖图校验未通过（%d 项），已剪除非法边: %s",
                len(errors),
                "; ".join(errors[:5]),
            )
        items, warnings = sanitize_plan_graph(items)
        if warnings and logger is not None:
            logger.warning(
                "计划依赖图清理明细（%d 处）: %s",
                len(warnings),
                "; ".join(warnings[:5]),
            )

    # P1-5（2026-12-11）：波内写范围重叠注解 —— 计划卡在派发前即可见徽章。
    # 仅告警（不改调度/不加依赖），失败降级跳过。
    try:
        annotate_plan_write_overlaps(items)
    except Exception as scope_err:  # noqa: BLE001 — 告警增强
        if logger is not None:
            logger.warning("写范围重叠检测失败，跳过: %s", scope_err)
    return items


def build_plan_items(
    *,
    plan_override: Optional[List[Dict[str, Any]]],
    plan_tasks: List[Any],
    logger: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """多任务编排的 plan_items 统一入口（override 优先，否则 decompose）。"""
    if plan_override:
        items = build_override_plan_items(plan_override)
    else:
        items = build_decomposed_plan_items(plan_tasks)
    return finalize_plan_items(items, logger=logger)
