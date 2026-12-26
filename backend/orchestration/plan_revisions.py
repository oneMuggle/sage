"""Plan revision history helpers (M8).

Writes to ``orch_plan_revisions`` on every plan update and exposes a
read-only list for the frontend revision diff panel.

The table schema is defined in migration v28.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.data.database import get_database
from backend.orchestration.plan_graph import coerce_depends_on


def record_plan_revision(
    run_id: str,
    plan_json: str,
    *,
    reason: Optional[str] = None,
) -> int:
    """Persist a plan snapshot; return the new revision number.

    Revision numbers are sequential per run (1, 2, 3...).
    """
    conn = get_database().get_connection()
    row = conn.execute(
        "SELECT COALESCE(MAX(revision), 0) FROM orch_plan_revisions WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    next_rev = (row[0] if row else 0) + 1
    conn.execute(
        "INSERT INTO orch_plan_revisions"
        " (revision_id, run_id, revision, plan_json, reason, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            run_id,
            next_rev,
            plan_json,
            reason,
            int(time.time() * 1000),
        ),
    )
    return next_rev


def list_plan_revisions(run_id: str) -> List[Dict[str, Any]]:
    """Return all revisions for a run, ordered by revision number."""
    conn = get_database().get_connection()
    rows = conn.execute(
        "SELECT revision_id, run_id, revision, plan_json, reason, created_at"
        " FROM orch_plan_revisions WHERE run_id = ?"
        " ORDER BY revision ASC",
        (run_id,),
    ).fetchall()
    result: List[Dict[str, Any]] = []
    for r in rows:
        plan_obj: Any
        try:
            plan_obj = json.loads(r[3])
        except (json.JSONDecodeError, TypeError):
            plan_obj = r[3]
        result.append(
            {
                "revision_id": r[0],
                "run_id": r[1],
                "revision": r[2],
                "plan": plan_obj,
                "reason": r[4],
                "created_at": r[5],
            }
        )
    return result


def plan_to_markdown(run_id: str, plan_json: str) -> str:
    """Convert a plan JSON blob to a human-readable markdown document."""
    try:
        data = json.loads(plan_json)
    except (json.JSONDecodeError, TypeError):
        return f"# Plan for run {run_id}\n\n_(raw plan not parseable)_\n"

    tasks = data.get("tasks", []) if isinstance(data, dict) else []
    reasoning = data.get("reasoning", "") if isinstance(data, dict) else ""

    lines = [f"# Plan — {run_id}", ""]
    if reasoning:
        lines.append(f"## Reasoning\n\n{reasoning}\n")
    if not tasks:
        lines.append("_(no tasks)_\n")
        return "\n".join(lines)

    lines.append("## Tasks\n")
    for i, task in enumerate(tasks, 1):
        task_id = task.get("task_id", f"t{i}")
        agent = task.get("agent_id", "?")
        goal = task.get("goal", "")
        deps = coerce_depends_on(task.get("depends_on"))
        lines.append(f"### {task_id}  [{agent}]")
        lines.append(f"\n{goal}\n")
        if deps:
            lines.append(f"depends_on: {', '.join(deps)}\n")

    return "\n".join(lines)


def write_plan_markdown(
    run_id: str,
    plan_json: Optional[str],
    *,
    plans_dir: Optional[Path] = None,
) -> Optional[str]:
    """把计划落地为 ``docs/plans/<run_id>-plan.md``，返回仓库相对路径。

    ``plans_dir`` 缺省为仓库的 ``docs/plans``；测试可传入临时目录，避免
    把用例产物写进仓库。

    失败时返回 None —— markdown 落地是辅助功能，不应阻断确认流程。
    """
    if not plan_json:
        return None
    try:
        repo_root = Path(__file__).resolve().parents[2]
        target_dir = plans_dir if plans_dir is not None else repo_root / "docs" / "plans"
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / f"{run_id}-plan.md"
        dest.write_text(plan_to_markdown(run_id, plan_json), encoding="utf-8")
        try:
            return str(dest.relative_to(repo_root))
        except ValueError:
            # 落在仓库外（测试临时目录）→ 返回绝对路径
            return str(dest)
    except OSError:
        return None
