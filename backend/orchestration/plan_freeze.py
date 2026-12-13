"""批准计划冻结与压缩注入（P1-6，2026-12-11）。

对标 ZCode ``plan-file-continuity``（批准计划写确定性文件）与 minimax
plan freeze（批准后不可整体重新设计）：

- 首次派发时把已锁定计划冻结进 ``plan_json["approved_plan"]`` ——
  canonical digest + frozen_at，一次写入永不覆写（审计基线）；
- conductor system prompt 的计划块超长时按压缩渲染重注入（goal 截断；
  因 dispatch 以计划权威读 goal，压缩不丢执行信息）。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

#: 冻结快照序列化上限（minimax 512KiB 同量级；正常计划 ≪ 32KB）。
MAX_FROZEN_PLAN_BYTES = 512 * 1024

#: 压缩计划块单任务 goal 截断长度。
COMPACT_PLAN_GOAL_CHARS = 200


def canonical_plan_digest(tasks: List[Dict[str, Any]]) -> str:
    """计划任务的 canonical JSON sha256（排序键/紧凑分隔符），取前 16 hex。"""
    payload = json.dumps(
        tasks, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _load_plan_tasks(
    plan_json: Optional[str],
) -> Optional[tuple]:
    """解析 plan_json → (清理后的 tasks, revision)；畸形/空返回 None。"""
    if not plan_json:
        return None
    try:
        raw = json.loads(plan_json)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    tasks = raw.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return None
    clean = [
        dict(task)
        for task in tasks
        if isinstance(task, dict) and task.get("task_id")
    ]
    if not clean:
        return None
    try:
        revision = int(raw.get("revision", 0) or 0)
    except (TypeError, ValueError):
        revision = 0
    return clean, revision


def freeze_approved_plan(
    plan_json: Optional[str], frozen_at_ms: int
) -> Optional[Dict[str, Any]]:
    """从 plan_json 生成冻结快照；空计划/畸形/超限返回 None（fail-open）。"""
    loaded = _load_plan_tasks(plan_json)
    if loaded is None:
        return None
    clean, revision = loaded
    snapshot: Dict[str, Any] = {
        "tasks": clean,
        "digest": canonical_plan_digest(clean),
        "frozen_at": int(frozen_at_ms),
        "revision": revision,
    }
    encoded = json.dumps(snapshot, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_FROZEN_PLAN_BYTES:
        return None
    return snapshot


def build_compacted_plan_block(
    tasks: List[Dict[str, Any]], goal_max_chars: int = COMPACT_PLAN_GOAL_CHARS
) -> str:
    """压缩计划块：单行/任务（序号/agent/task_id/截断 goal/依赖），保持顺序。"""
    lines: List[str] = []
    for index, task in enumerate(tasks, 1):
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("task_id") or f"t{index}")
        agent = str(task.get("agent_id") or "primary")
        goal = " ".join(str(task.get("goal") or "").split())
        if len(goal) > goal_max_chars:
            goal = goal[: goal_max_chars - 1] + "…"
        deps = [str(dep) for dep in (task.get("depends_on") or []) if str(dep)]
        dep_suffix = f"（依赖 {', '.join(deps)}）" if deps else ""
        lines.append(f"- {index}. [{agent}] {task_id}: {goal}{dep_suffix}")
    return "\n".join(lines)
