"""通知持久化 Outbox（TEC M0.8，G7 止血）。

替代 ``background_notifications`` 与 ``goal_notifications`` 的进程内 deque：
将终态通知持久化到 SQLite ``notification_outbox`` 表，进程重启后未投递
通知不再丢失。

消费方（Electron / scheduled_router）通过 :func:`drain_outbox` 拉取未投递
通知，成功后调用 :func:`mark_delivered` 写回执 ``delivered_at``。

幂等性：同一 ``notification_id`` 重复 push 被 UNIQUE 约束拦截（静默忽略）。
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Dict, List, Optional

from backend.data.database import get_database
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: 单次 pull 最大条数（防止消费方慢导致一次性灌爆内存）。
DRAIN_BATCH_SIZE = 50


def _make_outbox_id(kind: str, ref_id: str) -> str:
    """生成 outbox 行 ID：``notif_{kind}_{ref_id}_{ts}_{hex4}``。"""
    ts = utc_now().strftime("%Y%m%d%H%M%S")
    suffix = uuid.uuid4().hex[:4]
    return f"notif_{kind}_{ref_id}_{ts}_{suffix}"


def push_notification(kind: str, ref_id: str, payload: Dict[str, Any]) -> None:
    """持久化一条通知到 outbox。

    Args:
        kind: 通知类型（``goal`` / ``background_task`` / ``evolution_task``）
        ref_id: 关联实体 ID（goal_id / shell_id / task_name）
        payload: 通知正文（将 JSON 序列化存入 ``payload`` 列）
    """
    outbox_id = _make_outbox_id(kind, ref_id)
    conn = get_database().get_connection()
    try:
        conn.execute(
            """
            INSERT INTO notification_outbox (id, kind, payload, created_at, attempts)
            VALUES (?, ?, ?, ?, 0)
            """,
            (outbox_id, kind, json.dumps(payload, ensure_ascii=False), utc_now().isoformat()),
        )
        conn.commit()
        logger.debug("Outbox push: %s ref=%s", kind, ref_id)
    except Exception as e:
        logger.warning("Outbox push failed (%s ref=%s): %s", kind, ref_id, e)


def push_goal_notification(goal: Any) -> None:
    """便利函数：将 Goal 终态写入 outbox（替代 GoalNotificationQueue.push）。"""
    status = getattr(goal.status, "value", goal.status)
    if status not in ("completed", "failed"):
        return

    name = (getattr(goal, "name", "") or getattr(goal, "id", "")).strip()[:60]
    succeeded = status == "completed"
    error = getattr(goal, "last_error", None)

    payload = {
        "kind": "goal",
        "goal_id": str(getattr(goal, "id", "")),
        "status": "succeeded" if succeeded else "failed",
        "title": (
            f"✅ 闲时目标完成：{name}" if succeeded else f"❌ 闲时目标失败：{name}"
        ),
        "body": (error or "").strip()[:200],
        "created_at": utc_now().isoformat(),
    }
    push_notification("goal", str(getattr(goal, "id", "unknown")), payload)


def push_background_notification(
    shell_id: str,
    command: str,
    exit_code: Optional[int],
    session_id: Optional[str] = None,
) -> None:
    """便利函数：后台 Bash 任务结束通知（替代 BackgroundNotificationQueue.push）。"""
    compact = (command or "").strip().replace("\n", " ")[:60] or shell_id
    succeeded = exit_code == 0
    payload = {
        "kind": "background_task",
        "shell_id": shell_id,
        "session_id": session_id or "",
        "status": "succeeded" if succeeded else "failed",
        "exit_code": exit_code,
        "title": (
            f"✅ 后台任务完成：{compact}"
            if succeeded
            else f"❌ 后台任务失败：{compact}"
        ),
        "body": f"exit={exit_code if exit_code is not None else 'unknown'}",
        "created_at": utc_now().isoformat(),
    }
    push_notification("background_task", shell_id, payload)


def push_evolution_notification(
    name: str,
    label: str,
    status: str,
    summary: str = "",
) -> None:
    """便利函数：进化任务终态通知（替代 push_evolution）。"""
    icons = {"succeeded": "✅", "failed": "❌", "cancelled": "⏹"}
    verbs = {"succeeded": "完成", "failed": "失败", "cancelled": "已取消"}
    payload = {
        "kind": "evolution_task",
        "task_name": name,
        "status": status,
        "title": f"{icons.get(status, 'ℹ️')} {label}{verbs.get(status, status)}",
        "body": (summary or "").strip()[:200],
        "created_at": utc_now().isoformat(),
    }
    push_notification("evolution_task", name, payload)


def drain_outbox(limit: int = DRAIN_BATCH_SIZE) -> List[Dict[str, Any]]:
    """拉取未投递通知（``delivered_at IS NULL``）。

    返回通知列表（每条含 ``outbox_id`` 供回执使用）。不自动标记已投递。
    """
    conn = get_database().get_connection()
    cursor = conn.execute(
        """
        SELECT id, kind, payload, created_at
        FROM notification_outbox
        WHERE delivered_at IS NULL
        ORDER BY created_at ASC
        LIMIT ?
        """,
        (limit,),
    )
    results = []
    for row in cursor.fetchall():
        try:
            payload = json.loads(row["payload"])
        except (json.JSONDecodeError, TypeError):
            payload = {"raw": row["payload"]}
        results.append(
            {
                "outbox_id": row["id"],
                "kind": row["kind"],
                "created_at": row["created_at"],
                **payload,
            }
        )
    return results


def mark_delivered(outbox_ids: List[str]) -> int:
    """回执：批量标记通知已投递（设置 ``delivered_at``）。

    返回实际更新的行数。幂等：已投递的行再次调用 rowcount=0。
    """
    if not outbox_ids:
        return 0
    conn = get_database().get_connection()
    now = utc_now().isoformat()
    placeholders = ",".join("?" for _ in outbox_ids)
    cursor = conn.execute(
        f"""
        UPDATE notification_outbox
        SET delivered_at = ?, attempts = attempts + 1
        WHERE id IN ({placeholders}) AND delivered_at IS NULL
        """,
        (now, *outbox_ids),
    )
    conn.commit()
    return cursor.rowcount


def increment_attempts(outbox_ids: List[str]) -> int:
    """投递失败时递增 attempts 计数（不标记 delivered_at）。"""
    if not outbox_ids:
        return 0
    conn = get_database().get_connection()
    placeholders = ",".join("?" for _ in outbox_ids)
    cursor = conn.execute(
        f"""
        UPDATE notification_outbox
        SET attempts = attempts + 1
        WHERE id IN ({placeholders}) AND delivered_at IS NULL
        """,
        outbox_ids,
    )
    conn.commit()
    return cursor.rowcount


def pending_count() -> int:
    """当前未投递通知数（诊断用）。"""
    conn = get_database().get_connection()
    cursor = conn.execute(
        "SELECT COUNT(*) FROM notification_outbox WHERE delivered_at IS NULL"
    )
    return cursor.fetchone()[0]
