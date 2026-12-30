"""通知持久化 Outbox（TEC M0.8，G7 止血；v2 增加幂等 push + 多 kind 支持）。

替代 ``background_notifications`` 与 ``goal_notifications`` 的进程内 deque：
将终态通知持久化到 SQLite ``notification_outbox`` 表，进程重启后未投递
通知不再丢失。

消费方（Electron / scheduled_router）通过 :func:`drain_outbox` 拉取未投递
通知，成功后调用 :func:`mark_delivered` 写回执 ``delivered_at``。

幂等性（v2）：``_make_outbox_id`` 改为确定性 ``notif_{kind}_{ref_id}``，
相同 (kind, ref_id) 的二次 push 走 ``INSERT OR REPLACE`` 覆盖原行 ——
不产生重复行。同一实体（如同一 scheduled task）的多次触发仅保留最新通知。

**设计取舍（HIGH-3）**：确定性 id 让"同一实体的多次事件"坍缩为单行 ——
例如定时任务 10:00 失败、11:00 成功，10:00 的失败通知会被 11:00 的成功
覆盖。这与 at-least-once 的目标有张力，但符合"用户只关心最终状态"的 UX
预期。旧内存 deque 方案（``MAX_PENDING_NOTIFICATIONS=100``）能保留每个 fire
事件，但进程重启即丢失。如需 per-fire 持久化通知，应在 ``ref_id`` 中附加
fire 时间戳（如 ``{task_id}:{fire_epoch_ms}``）。

支持的 kind：
- ``goal`` / ``background_task`` / ``evolution_task``（M0.8 已有）
- ``scheduled_task`` / ``off_peak_task``（v2 新增）
- ``todo_reminder`` / ``project_health`` / ``orch_run_*``（X2：三路进程内
  deque 迁入 outbox，获得回执语义与重启持久化）

**X2 覆盖历史**：确定性 id 覆盖前，旧行归档到
``notification_outbox_history``（v40 迁移），保留最近 :data:`HISTORY_LIMIT`
行，供 ``GET /scheduled/notifications/history`` 排障查询。归档失败按
debug 降级，绝不影响通知投递主路径。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from backend.data.database import get_database
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: 单次 pull 最大条数（防止消费方慢导致一次性灌爆内存）。
DRAIN_BATCH_SIZE = 50

#: 覆盖归档保留的历史行数上限（全局，按最新裁剪）。
HISTORY_LIMIT = 200

#: 待办提醒通知的 outbox kind（X2）。
TODO_REMINDER_KIND = "todo_reminder"

#: 项目健康告警的 outbox kind（X2）。
PROJECT_HEALTH_KIND = "project_health"

#: 编排 run 通知的 outbox kind 集合（X2；状态 → kind 映射在
#: ``orch_run_notifications._STATUS_TITLES``）。
ORCH_RUN_KINDS = frozenset(
    {
        "orch_run_completed",
        "orch_run_failed",
        "orch_run_cancelled",
        "orch_run_awaiting_approval",
        "orch_run_updated",
        "orch_run_stalled",
    }
)

#: G13：加权完成度长期不动的进度提醒 kind（与 goal 终态通知分开，避免
#: 幂等 id 覆盖同一目标的暂停/完成通知）。
GOAL_PROGRESS_KIND = "goal_progress"

#: 支持的 kind 白名单（防御性校验，避免拼写错误悄悄入库）。
SUPPORTED_KINDS = frozenset(
    {
        "goal",
        "background_task",
        "evolution_task",
        "scheduled_task",
        "off_peak_task",
        TODO_REMINDER_KIND,
        PROJECT_HEALTH_KIND,
        GOAL_PROGRESS_KIND,
    }
) | ORCH_RUN_KINDS


def _make_outbox_id(kind: str, ref_id: str) -> str:
    """生成 outbox 行 ID：``notif_{kind}_{ref_id}``（确定性，幂等键）。

    相同 (kind, ref_id) 多次 push 共享同一行 id，配合 ``INSERT OR REPLACE``
    实现幂等覆盖（v2 改造）。旧格式 ``notif_{kind}_{ref_id}_{ts}_{hex4}``
    不再产生，但与已存在旧行不冲突（旧行 id 不同，自然 drain 后退出）。
    """
    return f"notif_{kind}_{ref_id}"


def _archive_superseded(conn: Any, outbox_id: str, kind: str) -> None:
    """覆盖前把旧行归档到 ``notification_outbox_history``（X2）。

    历史留痕是增强能力：表缺失（旧库/精简测试夹具）或写入失败都按
    debug 降级，不阻塞 ``push_notification`` 主路径。
    """
    try:
        row = conn.execute(
            "SELECT payload, created_at, delivered_at FROM notification_outbox "
            "WHERE id = ?",
            (outbox_id,),
        ).fetchone()
        if row is None:
            return
        conn.execute(
            """
            INSERT INTO notification_outbox_history
                (outbox_id, kind, payload, created_at, superseded_at, was_delivered)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                outbox_id,
                kind,
                row["payload"],
                row["created_at"],
                utc_now().isoformat(),
                1 if row["delivered_at"] else 0,
            ),
        )
        conn.execute(
            "DELETE FROM notification_outbox_history WHERE id NOT IN "
            "(SELECT id FROM notification_outbox_history ORDER BY id DESC LIMIT ?)",
            (HISTORY_LIMIT,),
        )
    except Exception as e:  # noqa: BLE001 — 历史留痕失败不影响投递
        logger.debug("Outbox history archive skipped (%s): %s", outbox_id, e)


def push_notification(kind: str, ref_id: str, payload: Dict[str, Any]) -> None:
    """持久化一条通知到 outbox（幂等：相同 (kind, ref_id) 覆盖）。

    Args:
        kind: 通知类型，见 :data:`SUPPORTED_KINDS`。
        ref_id: 关联实体 ID（goal_id / shell_id / task_id / task_name）。
        payload: 通知正文（将 JSON 序列化存入 ``payload`` 列）。
    """
    if kind not in SUPPORTED_KINDS:
        logger.warning(
            "Outbox push rejected: unknown kind=%s (ref=%s)", kind, ref_id
        )
        return
    outbox_id = _make_outbox_id(kind, ref_id)
    conn = get_database().get_connection()
    try:
        # X2：覆盖前把旧行归档（仅当同 id 行已存在时）。
        _archive_superseded(conn, outbox_id, kind)
        # INSERT OR REPLACE：相同 id 的行被覆盖；created_at 重置为本次 push 时间。
        # 对 scheduled_task 等"每次 fire 都是新事件"的场景语义正确。
        conn.execute(
            """
            INSERT OR REPLACE INTO notification_outbox
                (id, kind, payload, created_at, attempts)
            VALUES (?, ?, ?, ?, 0)
            """,
            (outbox_id, kind, json.dumps(payload, ensure_ascii=False), utc_now().isoformat()),
        )
        conn.commit()
        logger.debug("Outbox push: %s ref=%s", kind, ref_id)
    except Exception as e:
        logger.warning("Outbox push failed (%s ref=%s): %s", kind, ref_id, e)


def push_goal_notification(goal: Any) -> None:
    """便利函数：将 Goal 非运行态写入 outbox（替代 GoalNotificationQueue.push）。

    Phase 2：除 completed/failed 外，blocked/paused（自动熔断/预算暂停）
    也会通知用户；G12 起 USAGE_LIMITED（配额/限流暂停，到期自动恢复）
    同样推送。running/pending 等非落定态仍不推。
    """
    status = getattr(goal.status, "value", goal.status)
    if status not in (
        "completed",
        "failed",
        "blocked",
        "paused",
        "usage_limited",
        "awaiting_acceptance",
    ):
        return

    name = (getattr(goal, "name", "") or getattr(goal, "id", "")).strip()[:60]
    error = getattr(goal, "last_error", None)
    delivery_summary = getattr(goal, "delivery_summary", None)

    titles = {
        "completed": f"✅ 闲时目标完成：{name}",
        "failed": f"❌ 闲时目标失败：{name}",
        "blocked": f"⏸ 闲时目标已阻塞：{name}",
        "paused": f"⏸ 闲时目标已暂停：{name}",
        "usage_limited": f"🕒 闲时目标配额受限已暂停：{name}",
        "awaiting_acceptance": f"⏳ 闲时目标待验收：{name}",
    }
    block_repeat = 1
    if status == "blocked":
        # G18：同因重复阻塞归并 —— repeat 来自 status_reason/block_reason
        # JSON（字符串数字，容错解析）；> 1 时标题带重复次数。
        reason = getattr(goal, "status_reason", None) or getattr(
            goal, "block_reason", None
        )
        if isinstance(reason, dict):
            try:
                block_repeat = max(1, int(reason.get("repeat", "1")))
            except (TypeError, ValueError):
                block_repeat = 1
        if block_repeat > 1:
            titles["blocked"] = (
                f"⏸ 闲时目标已阻塞：{name}"
                f"（同一原因第 {block_repeat} 次阻塞）"
            )
    if status == "awaiting_acceptance":
        # v56：待验收通知的正文给交付摘要（无摘要时退回错误文案）。
        body = (delivery_summary or error or "").strip()[:200]
    else:
        body = (error or "").strip()[:200]
    recoverable_at = getattr(goal, "recoverable_at", None)
    if status == "usage_limited" and recoverable_at is not None:
        body = (
            f"{body}；将在 {recoverable_at.isoformat()} 后自动重试，"
            "也可手动恢复"
        ).strip("；")
    payload = {
        "kind": "goal",
        "goal_id": str(getattr(goal, "id", "")),
        "status": "succeeded" if status == "completed" else status,
        "title": titles[status],
        "body": body,
        "created_at": utc_now().isoformat(),
    }
    if status == "blocked":
        payload["repeat"] = block_repeat
    push_notification("goal", str(getattr(goal, "id", "unknown")), payload)


def push_goal_progress_notification(goal: Any) -> None:
    """G13：加权完成度长期不动时的进度提醒（独立 kind，幂等覆盖）。"""
    name = (getattr(goal, "name", "") or getattr(goal, "id", "")).strip()[:60]
    percentage = float(getattr(goal, "completion_percentage", 0.0) or 0.0)
    round_no = int(getattr(goal, "current_round", 0) or 0)
    payload = {
        "kind": "goal",
        "goal_id": str(getattr(goal, "id", "")),
        "status": "progress_stalled",
        "title": f"🐢 闲时目标进度停滞：{name}",
        "body": (
            f"完成度 {percentage:.0f}% 长期未变化（第 {round_no} 轮），"
            "可在目标详情中查看检查点或调整计划"
        ),
        "created_at": utc_now().isoformat(),
    }
    push_notification(
        GOAL_PROGRESS_KIND, str(getattr(goal, "id", "unknown")), payload
    )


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


def push_job_lost_notification(
    job_id: str,
    label: str,
    owner_session_id: Optional[str] = None,
) -> None:
    """后台作业重启丢失通知（v36 JobRegistry ``lost`` 对账）。"""
    compact = (label or job_id).strip().replace("\n", " ")[:60]
    payload = {
        "kind": "background_task",
        "job_id": job_id,
        "session_id": owner_session_id or "",
        "status": "lost",
        "title": f"⚠️ 后台任务丢失：{compact}",
        "body": "应用重启时该任务未能完成；可在任务中心查看历史状态。",
        "created_at": utc_now().isoformat(),
    }
    push_notification("background_task", job_id, payload)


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


def push_scheduled_notification(
    task_id: str,
    task_name: str,
    session_id: str,
    error: Optional[str] = None,
) -> None:
    """便利函数：定时任务终态通知（替代 scheduler._pending_notifications 内存队列）。

    v2 新增：把 scheduled 通知从进程内队列迁移到持久化 outbox，
    进程重启后未投递的通知不再丢失。
    """
    succeeded = error is None
    payload = {
        "kind": "scheduled_task",
        "task_id": task_id,
        "task_name": task_name,
        "session_id": session_id,
        "status": "succeeded" if succeeded else "failed",
        "title": (
            f"✅ 定时任务已完成：{task_name}"
            if succeeded
            else f"❌ 定时任务失败：{task_name}"
        ),
        "body": (error or "")[:120],
        "created_at": utc_now().isoformat(),
    }
    push_notification("scheduled_task", task_id, payload)


def push_off_peak_notification(
    task_id: str,
    title: str,
    error: Optional[str] = None,
) -> None:
    """便利函数：闲时任务终态通知。v2 新增。"""
    succeeded = error is None
    display_title = (
        f"✅ 闲时任务已完成：{title}"
        if succeeded
        else f"❌ 闲时任务失败：{title}"
    )
    payload = {
        "kind": "off_peak_task",
        "task_id": task_id,
        "status": "succeeded" if succeeded else "failed",
        # Electron `collectNotificationItems` 用 ``item.title`` 作为显示文本；
        # 与 ``push_scheduled_notification`` 对齐，title 放格式化字符串。
        "title": display_title,
        "body": (error or "")[:120],
        "created_at": utc_now().isoformat(),
    }
    push_notification("off_peak_task", task_id, payload)


def push_todo_reminder_notification(ref_id: str, payload: Dict[str, Any]) -> None:
    """便利函数：待办提醒（X2 迁出 ``TodoReminderScheduler`` 进程内 deque）。"""
    push_notification(TODO_REMINDER_KIND, ref_id, payload)


def push_project_health_notification(
    project_id: str,
    severity: str,
    payload: Dict[str, Any],
) -> None:
    """便利函数：项目健康告警（X2）。

    ref 用 ``{project_id}:{severity}`` —— 同一项目同一严重度的多次告警
    坍缩为最新一条；不同严重度各自独立（与既有节流键语义一致）。
    """
    push_notification(PROJECT_HEALTH_KIND, f"{project_id}:{severity}", payload)


def push_orch_run_notification(
    kind: str,
    run_id: str,
    payload: Dict[str, Any],
) -> None:
    """便利函数：编排 run 通知（X2；kind ∈ :data:`ORCH_RUN_KINDS`）。"""
    if kind not in ORCH_RUN_KINDS:
        logger.warning(
            "Orch run notification rejected: unknown kind=%s (run=%s)",
            kind,
            run_id,
        )
        return
    push_notification(kind, run_id, payload)


def prune_undelivered_kind(kind: str, max_rows: int) -> int:
    """保留某 kind 最新 ``max_rows`` 条未投递行，删除更旧的未投递行。

    用于给事件流型 kind（如 todo_reminder）复刻原 deque 的 bounded 语义：
    无消费者时通知不会无限增长。已投递行不受影响。返回删除行数。
    """
    if max_rows <= 0:
        return 0
    conn = get_database().get_connection()
    try:
        cursor = conn.execute(
            """
            DELETE FROM notification_outbox
            WHERE kind = ? AND delivered_at IS NULL AND rowid NOT IN (
                SELECT rowid FROM notification_outbox
                WHERE kind = ? AND delivered_at IS NULL
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
            )
            """,
            (kind, kind, int(max_rows)),
        )
        conn.commit()
        return cursor.rowcount
    except Exception as e:  # noqa: BLE001 — 裁剪失败不影响投递
        logger.debug("Outbox prune skipped (%s): %s", kind, e)
        return 0


def drain_outbox(
    limit: int = DRAIN_BATCH_SIZE,
    kind: Optional[str] = None,
    per_kind_limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """拉取未投递通知（``delivered_at IS NULL``）。

    Args:
        limit: 单次最多返回条数。
        kind: 可选过滤；仅返回该 kind 的通知。None = 全部 kind。
        per_kind_limit: X2：按 kind 均分预算——单类最多返回这么多条，
            避免某一类积压挤占其它类的单轮投递。

    返回通知列表（每条含 ``outbox_id`` 供回执使用）。不自动标记已投递。
    """
    conn = get_database().get_connection()
    if per_kind_limit is not None and kind is None:
        kind_rows = conn.execute(
            "SELECT DISTINCT kind FROM notification_outbox "
            "WHERE delivered_at IS NULL"
        ).fetchall()
        combined: List[Dict[str, Any]] = []
        for row in kind_rows:
            combined.extend(
                drain_outbox(
                    limit=min(int(limit), int(per_kind_limit)),
                    kind=str(row["kind"]),
                )
            )
        combined.sort(key=lambda item: item["created_at"])
        return combined[: int(limit)]
    if kind is not None:
        cursor = conn.execute(
            """
            SELECT id, kind, payload, created_at
            FROM notification_outbox
            WHERE delivered_at IS NULL AND kind = ?
            ORDER BY created_at ASC, rowid ASC
            LIMIT ?
            """,
            (kind, limit),
        )
    else:
        cursor = conn.execute(
            """
            SELECT id, kind, payload, created_at
            FROM notification_outbox
            WHERE delivered_at IS NULL
            ORDER BY created_at ASC, rowid ASC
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


def pending_count(kind: Optional[str] = None) -> int:
    """当前未投递通知数（诊断用）。可按 kind 过滤。"""
    conn = get_database().get_connection()
    if kind is not None:
        cursor = conn.execute(
            "SELECT COUNT(*) FROM notification_outbox "
            "WHERE delivered_at IS NULL AND kind = ?",
            (kind,),
        )
    else:
        cursor = conn.execute(
            "SELECT COUNT(*) FROM notification_outbox WHERE delivered_at IS NULL"
        )
    return cursor.fetchone()[0]


def pending_counts_by_kind() -> Dict[str, int]:
    """按 kind 分组的未投递通知数（doctor 诊断用）。"""
    conn = get_database().get_connection()
    cursor = conn.execute(
        "SELECT kind, COUNT(*) AS cnt FROM notification_outbox "
        "WHERE delivered_at IS NULL GROUP BY kind"
    )
    result = {k: 0 for k in SUPPORTED_KINDS}
    for row in cursor.fetchall():
        result[row["kind"]] = row["cnt"]
    return result


def list_history(
    kind: Optional[str] = None,
    limit: int = 50,
    outbox_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """查询被覆盖的 outbox 通知历史（X2，排障用；最新在前）。

    Args:
        kind: 可选按 kind 过滤。
        limit: 最多返回条数（1..HISTORY_LIMIT）。
        outbox_id: 可选按具体 outbox 行 id 过滤（同一实体的演进轨迹）。

    每条含 ``history_id`` / ``outbox_id`` / ``superseded_at`` /
    ``was_delivered`` 与归档时的原始 payload 字段。
    """
    limit = max(1, min(int(limit), HISTORY_LIMIT))
    conn = get_database().get_connection()
    clauses = []
    params: List[Any] = []
    if kind is not None:
        clauses.append("kind = ?")
        params.append(kind)
    if outbox_id is not None:
        clauses.append("outbox_id = ?")
        params.append(outbox_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cursor = conn.execute(
        "SELECT id, outbox_id, kind, payload, created_at, superseded_at, "
        f"was_delivered FROM notification_outbox_history {where} "
        "ORDER BY id DESC LIMIT ?",
        (*params, limit),
    )
    results = []
    for row in cursor.fetchall():
        try:
            payload = json.loads(row["payload"])
        except (json.JSONDecodeError, TypeError):
            payload = {"raw": row["payload"]}
        results.append(
            {
                "history_id": row["id"],
                "outbox_id": row["outbox_id"],
                "kind": row["kind"],
                "created_at": row["created_at"],
                "superseded_at": row["superseded_at"],
                "was_delivered": bool(row["was_delivered"]),
                **payload,
            }
        )
    return results
