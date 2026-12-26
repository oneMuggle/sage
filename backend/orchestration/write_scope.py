"""并行任务写范围（write scope）归一化与波内重叠检测。

P1-5（2026-12-11）对标 deepseek-harness ``TeamTaskBoard.writeScopes``：
计划任务可选声明 ``writes``（仓库相对路径/目录前缀），同一波次的并行
任务写范围重叠时给出**告警注解**（``write_overlap_with``）—— 不封锁、
不报错、不自动加依赖。调度语义零改变（planner 的 writes 可能不完整，
硬锁会误伤）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from backend.orchestration.plan_graph import coerce_depends_on
from backend.orchestration.topology import DependencyCycleError, build_waves

#: 单任务写范围条目上限（防病态 LLM 输出撑爆 plan_json / 事件载荷）。
MAX_WRITE_SCOPES = 16

#: 盘符前缀（Windows 风格绝对路径）—— 计划写范围一律仓库相对。
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def normalize_write_scope(value: Any) -> Optional[str]:
    """归一化单条写范围；非法返回 None。

    规则（与 DSH ``writeScope`` 同语义）：``\\``→``/``、去前导 ``./``、
    去尾部 ``/``；拒绝空串、绝对路径、盘符、``.`` / ``..`` / 空段。
    """
    if not isinstance(value, str):
        return None
    normalized = value.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.rstrip("/")
    if not normalized or normalized.startswith("/") or _DRIVE_RE.match(normalized):
        return None
    segments = normalized.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        return None
    return normalized


def normalize_write_scopes(values: Any) -> List[str]:
    """归一化写范围列表：仅接受列表/元组；逐项归一、去重保序、上限封顶。"""
    # py38 LTS 分支仍用 typing 风格 isinstance（PEP 604 语法不可用）。
    if not isinstance(values, (list, tuple)):  # noqa: UP038 - Py3.8 LTS
        return []
    scopes: List[str] = []
    for value in values:
        scope = normalize_write_scope(value)
        if scope is None or scope in scopes:
            continue
        scopes.append(scope)
        if len(scopes) >= MAX_WRITE_SCOPES:
            break
    return scopes


def scopes_overlap(left: str, right: str) -> bool:
    """两写范围是否重叠：相等，或一方是另一方的路径组件前缀。

    组件级判断（``+ "/"``）避免 ``src/foo`` 误吞 ``src/foobar``。
    """
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def detect_wave_overlaps(
    waves: List[List[str]],
    scopes_by_id: Dict[str, List[str]],
) -> Dict[str, List[str]]:
    """波内两两比较写范围，返回 ``task_id -> [重叠对端 task_id...]``。

    只比较同一波次（并行执行）的任务：跨波任务串行执行，不存在并发写
    冲突。未声明写范围的任务不参与比较；对端列表按 wave 顺序去重。
    """
    overlaps: Dict[str, List[str]] = {}
    for wave in waves:
        for index, left_id in enumerate(wave):
            left_scopes = scopes_by_id.get(left_id) or []
            if not left_scopes:
                continue
            for right_id in wave[index + 1 :]:
                right_scopes = scopes_by_id.get(right_id) or []
                if not right_scopes:
                    continue
                if any(
                    scopes_overlap(left, right)
                    for left in left_scopes
                    for right in right_scopes
                ):
                    overlaps.setdefault(left_id, []).append(right_id)
                    overlaps.setdefault(right_id, []).append(left_id)
    return overlaps


def _plan_items(task_items: Any) -> List[Dict[str, Any]]:
    """过滤畸形计划项（非 dict / 缺 task_id / 重复 id），保持原顺序。"""
    if not isinstance(task_items, list):
        return []
    seen: set = set()
    items: List[Dict[str, Any]] = []
    for item in task_items:
        if not isinstance(item, dict):
            continue
        task_id = item.get("task_id")
        if not isinstance(task_id, str) or not task_id or task_id in seen:
            continue
        seen.add(task_id)
        items.append(item)
    return items


def detect_plan_write_overlaps(plan_items: Any) -> Dict[str, List[str]]:
    """按计划项 ``depends_on`` 分波并检测波内写范围重叠。

    成环（``DependencyCycleError``）时 fail-open 返回空映射 —— 环由预检 /
    派发负责拒绝，这里只是告警增强。无任何写范围声明时快速返回空。
    """
    items = _plan_items(plan_items)
    if not items:
        return {}
    scopes_by_id = {
        item["task_id"]: normalize_write_scopes(item.get("writes")) for item in items
    }
    if not any(scopes_by_id.values()):
        return {}
    deps_by_id: Dict[str, List[str]] = {}
    for item in items:
        # M2 (2026-12-26): 统一依赖归一（兼容字符串化 depends_on）。
        raw_deps = coerce_depends_on(item.get("depends_on"))
        deps_by_id[item["task_id"]] = [
            dep for dep in raw_deps if isinstance(dep, str)
        ]
    try:
        waves = build_waves([item["task_id"] for item in items], deps_by_id)
    except DependencyCycleError:
        return {}
    return detect_wave_overlaps(waves, scopes_by_id)


def annotate_plan_write_overlaps(plan_items: Any) -> Dict[str, List[str]]:
    """把 ``write_overlap_with`` 注解写回计划项（无重叠则移除该键）。

    Returns:
        本轮计算的重叠映射（事件载荷 / 测试复用）。
    """
    overlaps = detect_plan_write_overlaps(plan_items)
    if not isinstance(plan_items, list):
        return overlaps
    for item in plan_items:
        if not isinstance(item, dict):
            continue
        task_id = item.get("task_id")
        peers = overlaps.get(task_id) if isinstance(task_id, str) else None
        if peers:
            item["write_overlap_with"] = list(peers)
        else:
            item.pop("write_overlap_with", None)
    return overlaps
