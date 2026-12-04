"""级联失败策略（2026-12-04，智能体能力优化 M7）。

上游任务失败时，下游任务按「级联策略」决定去留。三种策略：

============  ==========================================
策略          语义
============  ==========================================
``fail``     下游置 ``failed``，error 记 ``blocked_by_failed:<上游 id>``
（默认，保持接入前行为）
``skip``     下游置 ``skipped`` —— 同样不再派发，但不计入失败
``continue`` 仅记录不阻断 —— 下游及其传递下游照常执行
============  ==========================================

策略来源优先级：下游任务自身声明 > 全局 ``policy`` 参数
（全局默认来自 ``OrchSettings.cascade_policy``）。

error 前缀统一用 ``blocked_by_failed:`` —— 无论 fail 还是 skip，被阻断的
下游都是"因上游失败而未执行"，前缀一致便于前端与聚合结果统一识别。
"""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Set

from backend.orchestration.topology import downstream_closure

logger = logging.getLogger(__name__)

__all__ = [
    "CASCADE_POLICIES",
    "CASCADE_ERROR_PREFIX",
    "TERMINAL_STATUSES",
    "apply_cascade_failure",
    "resolve_cascade_policy",
]

#: 级联策略值域。
CASCADE_POLICIES = ("fail", "skip", "continue")

#: 被级联阻断任务的 error 前缀。
CASCADE_ERROR_PREFIX = "blocked_by_failed:"

#: 终态任务集合 —— 终态任务不再被级联改写。
TERMINAL_STATUSES: frozenset = frozenset({"done", "failed", "cancelled", "skipped"})

#: 策略缺省值 —— 与接入前的行为一致（下游判死）。
DEFAULT_POLICY = "fail"


def resolve_cascade_policy(*candidates: Optional[str]) -> str:
    """按优先级取第一个合法策略值；全部非法时回落 ``DEFAULT_POLICY``。"""
    for candidate in candidates:
        if isinstance(candidate, str) and candidate in CASCADE_POLICIES:
            return candidate
    return DEFAULT_POLICY


def _ordered_downstream(
    deps_by_id: Dict[str, List[str]], pool: Set[str]
) -> List[str]:
    """``pool`` 内任务的拓扑序（依赖在前）。

    直接上游先于下游被处理，级联 error 才能引用到直接上游 id
    （多级链 t1→t2→t3 中 t3 记 ``blocked_by_failed:t2`` 而非笼统的
    ``upstream``）。
    """
    dependents: Dict[str, List[str]] = {}
    indegree: Dict[str, int] = {tid: 0 for tid in pool}
    for tid in pool:
        for dep in deps_by_id.get(tid, []):
            if dep in pool:
                indegree[tid] += 1
                dependents.setdefault(dep, []).append(tid)
    queue = deque(sorted(tid for tid, deg in indegree.items() if deg == 0))
    order: List[str] = []
    seen: Set[str] = set()
    while queue:
        node = queue.popleft()
        order.append(node)
        seen.add(node)
        for child in sorted(dependents.get(node, [])):
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)
    # 环（``build_waves`` 已判环，此处仅兜底）：剩余节点按 id 追加。
    order.extend(sorted(tid for tid in pool if tid not in seen))
    return order


def apply_cascade_failure(
    by_id: Dict[str, Any],
    deps_by_id: Dict[str, List[str]],
    newly_failed: Set[str],
    cumulative_failed: Set[str],
    emit_status: Callable[[Any], None],
    policy: str = DEFAULT_POLICY,
) -> None:
    """把上游失败沿依赖图传播到下游任务。

    :param by_id: task_id → 任务状态对象（duck-typed，不 import
        ``ChatTaskState`` 以避免循环依赖）。
    :param deps_by_id: task_id → 其依赖的上游 task_id 列表。
    :param newly_failed: 本波次新失败/被取消的任务 id。
    :param cumulative_failed: 累计失败集合 —— **原地累加**（含本波次新
        失败与被级联阻断的任务），供后续波次做 culprit 归因。
    :param emit_status: 状态变更回调（dispatcher 的 ``_emit_task_status``）。
    :param policy: 全局默认策略；下游任务自带 ``cascade_policy`` 时以其
        为准。
    """
    if not newly_failed:
        return
    cumulative_failed.update(newly_failed)
    closure = downstream_closure(deps_by_id, set(newly_failed))
    if not closure:
        return

    exempt: Set[str] = set()
    for tid in _ordered_downstream(deps_by_id, closure):
        if tid in exempt:
            continue
        downstream = by_id.get(tid)
        if downstream is None:
            continue
        if getattr(downstream, "status", None) in TERMINAL_STATUSES:
            continue
        effective = resolve_cascade_policy(
            getattr(downstream, "cascade_policy", None), policy
        )
        if effective == "continue":
            # 仅记录不阻断：下游及其传递下游照常执行。
            exempt |= downstream_closure(deps_by_id, {tid})
            logger.warning(
                "级联策略=continue：下游任务 %s 不阻断（上游失败集合=%s）",
                tid,
                ",".join(sorted(newly_failed)),
            )
            continue
        culprits = [
            dep for dep in deps_by_id.get(tid, []) if dep in cumulative_failed
        ]
        downstream.status = "failed" if effective == "fail" else "skipped"
        downstream.error = CASCADE_ERROR_PREFIX + (
            ",".join(culprits) if culprits else "upstream"
        )
        # 被级联阻断的任务并入累计失败集 —— 更下游才能引用到直接上游 id。
        cumulative_failed.add(tid)
        downstream.finished_at = time.time()
        emit_status(downstream)
