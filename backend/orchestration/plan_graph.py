"""计划依赖图规范化与校验（M2，2026-12-26）。

会话 f62999e2 复盘暴露的故障链：

1. ``api/legacy_routes.py`` decompose 路径把 ``Task.blocked_by``（内部
   ``task-<uuid12>`` id）直接塞进计划项的 ``depends_on``，而计划任务编号是
   ``t1..tN`` → 所有依赖边悬空；调度波次、级联失败、上游产出注入全部失效。
2. 计划 JSON 往返后 ``depends_on`` 还退化成了字符串 ``"['task-…']"``，
   消费端 ``for d in item["depends_on"]`` 逐字符迭代后过滤为空。

本模块提供单一事实源：

- :func:`coerce_depends_on` —— 把任意形状的 depends_on 归一成 ``list[str]``
  （含字符串化列表的容错解析，读侧迁移用）；
- :func:`normalize_plan_items` —— 浅拷贝计划项列表并归一 depends_on；
- :func:`validate_plan_graph` —— 严格校验（缺失/重复 id、悬空依赖、自依赖、
  环），返回错误消息列表（空 = 合法），入口层据此 422 或告警；
- :func:`sanitize_plan_graph` —— 归一 + 剪掉非法边（fail-open 清理，返回
  cleaned items 与告警），用于无法拒绝的存量数据/读侧。

设计参考：deepseek-harness ``task-graph.ts assertTaskGraphCandidate``
（三色 DFS 检环）、hermes ``kanban_db_graph._validate_children_graph``
（Kahn 拓扑 + 成环拒绝）、hermes ``initial_task_state``（unknown parent
直接抛错）。
"""

from __future__ import annotations

import ast
from typing import Any, Dict, Iterable, List, Tuple

__all__ = [
    "coerce_depends_on",
    "normalize_plan_items",
    "validate_plan_graph",
    "sanitize_plan_graph",
    "sanitize_plan_tasks",
]


def _as_str_list(values: Iterable[Any]) -> List[str]:
    """可迭代 → 非空字符串列表（None / 空白项跳过）。"""
    return [
        str(item)
        for item in values
        if item is not None and str(item).strip()
    ]


def coerce_depends_on(raw: Any) -> List[str]:
    """把任意形状的 ``depends_on`` 归一为 ``list[str]``（永不抛异常）。

    - ``None`` → ``[]``
    - ``list`` / ``tuple`` / ``set`` → 逐元素 ``str()``，跳过空值
    - ``str``：尝试 ``ast.literal_eval`` 解析字符串化的列表
      （如 ``"['t1', 't2']"``）；解析失败时把非空字符串当作单条依赖，
      避免把垃圾文本静默吞掉（交给下游校验暴露）。
    - 其它 → ``[]``
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return [text]
        raw = parsed
    if isinstance(raw, (list, tuple, set)):  # noqa: UP038 - Py3.8 LTS
        return _as_str_list(raw)
    if isinstance(raw, str):
        return _as_str_list([raw])
    return []


def normalize_plan_items(items: Iterable[Any]) -> List[Dict[str, Any]]:
    """浅拷贝计划项列表；``depends_on`` 存在时归一为 ``list[str]``。

    原项没有 ``depends_on`` 键时不注入（保持用户/上游 JSON 逐字不变；
    校验与消费端都把缺失视为空列表）。
    """
    normalized: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if "depends_on" in item:
            normalized.append(
                {**item, "depends_on": coerce_depends_on(item.get("depends_on"))}
            )
        else:
            normalized.append(dict(item))
    return normalized


def _find_cycles(edges: Dict[str, List[str]]) -> List[List[str]]:
    """三色 DFS 找环；返回发现的环路径列表（每环首尾相同 task_id）。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color: Dict[str, int] = {node: WHITE for node in edges}
    cycles: List[List[str]] = []
    stack: List[str] = []

    def _visit(node: str) -> None:
        color[node] = GRAY
        stack.append(node)
        for dep in edges.get(node, []):
            if dep not in color:
                # 悬空依赖不属于本图，交给 dangling 校验
                continue
            if color[dep] == GRAY:
                start = stack.index(dep)
                cycles.append(stack[start:] + [dep])
            elif color[dep] == WHITE:
                _visit(dep)
        stack.pop()
        color[node] = BLACK

    for node in edges:
        if color[node] == WHITE:
            _visit(node)
    return cycles


def validate_plan_graph(items: List[Dict[str, Any]]) -> List[str]:
    """严格校验计划依赖图；返回错误消息列表（空 = 合法）。

    校验项：
    - 每条目必须是 dict 且有非空 ``task_id``；``task_id`` 不得重复；
    - ``depends_on`` 必须是 ``list[str]``（调用方应先 :func:`normalize_plan_items`）；
    - 禁止自依赖；
    - 禁止悬空依赖（引用不存在的 task_id）；
    - 禁止环（三色 DFS）。
    """
    errors: List[str] = []
    ids: List[str] = []
    seen = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append(f"plan[{index}] 不是对象")
            continue
        raw_id = item.get("task_id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            errors.append(f"plan[{index}] 缺少 task_id")
            continue
        if raw_id in seen:
            errors.append(f"task_id 重复: {raw_id}")
        seen.add(raw_id)
        ids.append(raw_id)

    id_set = set(ids)
    edges: Dict[str, List[str]] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("task_id"), str):
            continue
        tid = item["task_id"]
        deps = item.get("depends_on")
        if deps is None:
            deps = []
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            errors.append(f"{tid}: depends_on 必须是字符串列表，实际 {deps!r}")
            deps = []
        clean: List[str] = []
        for dep in deps:
            if dep == tid:
                errors.append(f"{tid}: 自依赖")
                continue
            if dep not in id_set:
                errors.append(f"{tid}: 悬空依赖 {dep!r}（计划中不存在该 task_id）")
                continue
            clean.append(dep)
        edges[tid] = clean

    for cycle in _find_cycles(edges):
        errors.append("任务依赖存在环: " + " -> ".join(cycle))
    return errors


def sanitize_plan_graph(
    items: Iterable[Any],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """归一 + 剪掉非法边（fail-open 读侧清理）。

    返回 ``(cleaned_items, warnings)``：``cleaned_items`` 的每项
    ``depends_on`` 均为合法 ``list[str]``（不存在的引用、自依赖、破坏
    无环性的边被移除），``warnings`` 记录被剪掉的边。
    """
    normalized = normalize_plan_items(items)
    warnings: List[str] = []
    id_set = {
        str(item.get("task_id"))
        for item in normalized
        if isinstance(item.get("task_id"), str) and item.get("task_id")
    }
    cleaned: List[Dict[str, Any]] = []
    for item in normalized:
        tid = item.get("task_id")
        kept: List[str] = []
        for dep in item.get("depends_on", []):
            if not isinstance(tid, str) or not tid:
                break
            if dep == tid:
                warnings.append(f"{tid}: 移除自依赖 {dep!r}")
                continue
            if dep not in id_set:
                warnings.append(f"{tid}: 移除悬空依赖 {dep!r}")
                continue
            kept.append(dep)
        cleaned.append({**item, "depends_on": kept})

    # 逐边剪环：沿声明顺序试探性加边，若成环则丢弃该边。
    final_edges: Dict[str, List[str]] = {
        str(it.get("task_id")): [] for it in cleaned if isinstance(it.get("task_id"), str)
    }
    for item in cleaned:
        tid = item.get("task_id")
        if not isinstance(tid, str) or not tid:
            continue
        for dep in item.get("depends_on", []):
            tentative = {k: list(v) for k, v in final_edges.items()}
            tentative.setdefault(tid, []).append(dep)
            if _find_cycles(tentative):
                warnings.append(f"{tid}: 移除成环依赖 {dep!r}")
                continue
            final_edges[tid].append(dep)
        item["depends_on"] = final_edges.get(tid, [])
    return cleaned, warnings


def sanitize_plan_tasks(
    tasks: Iterable[Any],
    logger: Any = None,
    run_id: str = "",
) -> List[Dict[str, Any]]:
    """读侧计划任务归一（dispatcher 首派发读 ``orch_runs.plan_json`` 时调用）。

    只做 ``depends_on`` 容错归一（字符串化列表如 ``"['task-…']"`` →
    ``["task-…"]``）并记录校验告警，**不剪边** —— 悬空/自依赖在运行期由
    ``_states`` 过滤（上游产出注入与波次调度都按已派发状态取依赖），
    成环由 ``find_cycle`` 在派发前拒绝；严格剪边校验在写入口
    （:func:`sanitize_plan_graph` / ``validate_plan_graph``）执行。
    """
    cleaned = normalize_plan_items(tasks)
    errors = validate_plan_graph(cleaned)
    if errors and logger is not None:
        logger.warning(
            "计划依赖图读侧告警 run=%s（%d 项）: %s",
            run_id,
            len(errors),
            "; ".join(errors[:5]),
        )
    return cleaned
