"""编排 run 终态 / 审批等待通知队列（M4.3a, 2026-11-23；X2 迁入 outbox）。

M4 第 3 条要求"编排 run 结束/失败/等待审批发系统通知（沿用后台任务通知通道）"。
本模块是那条通道上的第六路队列：run 终态由 ``_finalize_orch_run`` 推入，
审批等待由 ``SubagentEventSink`` 推入；Electron 主进程通过
``GET /api/v1/scheduled/notifications/pending`` 拉取并转成 OS 通知。

X2 起队列本体改为 ``notification_outbox`` 的薄适配器（kind ∈
``ORCH_RUN_KINDS``，同一 run 同一终态 kind 幂等覆盖为最新一条）：
- 获得重启持久化与 ack 回执语义（原进程内 deque 重启即丢失）；
- ``push`` 后按原 deque 的 maxlen 语义裁剪该 kind 未投递行
  （``prune_undelivered_kind``），无消费者时不无限增长；
- ``drain()`` 保留旧 API 语义（"排空"）：拉取后写 ``delivered_at``。
  正常消费方（Electron）走 pending 端点统一拉取 + ack 回执。

载荷字段（前端 ``PendingNotificationItem`` 对齐）：

- ``kind``: ``orch_run_completed`` / ``orch_run_failed`` / ``orch_run_cancelled`` /
  ``orch_run_awaiting_approval`` / ``orch_run_updated``
- ``run_id`` / ``task_id`` / ``session_id``: 点击跳转的深链锚点
- ``status`` / ``title`` / ``body`` / ``created_at``

Python 3.8 兼容：本文件将被 cherry-pick 到 release/win7 分支，不使用
PEP 604 联合类型写法，也不使用内建泛型下标。
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List, Optional, Tuple

from backend.services.notification_outbox import (
    ORCH_RUN_KINDS,
    drain_outbox,
    mark_delivered,
    pending_count,
    prune_undelivered_kind,
    push_orch_run_notification,
)
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: 未消费通知上限（复刻原 deque 的 bounded 语义：每 kind 保留最新这么多条）。
MAX_ORCH_RUN_NOTIFICATIONS = 100

#: 摘要截断上限（正文再长也只带这么多字进通知）。
SUMMARY_MAX_CHARS = 120

#: 状态 → (通知标题前缀, kind)
_STATUS_TITLES: Dict[str, Tuple[str, str]] = {
    "completed": ("✅ 编排运行完成", "orch_run_completed"),
    "failed": ("❌ 编排运行失败", "orch_run_failed"),
    "cancelled": ("🚫 编排运行已取消", "orch_run_cancelled"),
    "awaiting_approval": ("⏸ 编排任务等待审批", "orch_run_awaiting_approval"),
    # 2026-12-18：停滞分级守护 run 级告警（退避提醒路径）。
    "stalled": ("⏳ 编排任务停滞", "orch_run_stalled"),
}


class OrchRunNotificationQueue:
    """编排 run 通知的 outbox 适配器（保留既有 push/drain/size API）。"""

    def __init__(self, maxlen: int = MAX_ORCH_RUN_NOTIFICATIONS) -> None:
        self._maxlen = maxlen
        # 测试清理/兼容保留：outbox 无进程内状态。
        self._lock = threading.Lock()

    def push(
        self,
        run_id: str,
        status: str,
        *,
        session_id: str = "",
        task_id: str = "",
        title: str = "",
        body: str = "",
    ) -> None:
        """记录一条编排 run 通知（写入持久化 outbox）。"""
        prefix, kind = _STATUS_TITLES.get(status, ("ℹ️ 编排运行更新", "orch_run_updated"))
        payload: Dict[str, Any] = {
            "kind": kind,
            "run_id": run_id,
            "task_id": task_id,
            "session_id": session_id or "",
            "status": status,
            "title": title or f"{prefix}：{run_id}",
            "body": body or "",
            "created_at": utc_now().isoformat(),
        }
        push_orch_run_notification(kind, run_id, payload)
        # 复刻原 deque maxlen：只限制未投递行，已投递行不受影响。
        prune_undelivered_kind(kind, self._maxlen)

    def drain(self) -> List[Dict[str, Any]]:
        """排空并返回全部未投递通知（拉取后标记已投递）。"""
        items: List[Dict[str, Any]] = []
        for kind in sorted(ORCH_RUN_KINDS):
            items.extend(
                drain_outbox(kind=kind, limit=MAX_ORCH_RUN_NOTIFICATIONS)
            )
        if items:
            mark_delivered([str(item["outbox_id"]) for item in items])
        items.sort(key=lambda item: item.get("created_at", ""))
        return items

    def size(self) -> int:
        return sum(pending_count(kind) for kind in ORCH_RUN_KINDS)


_global_queue: Optional[OrchRunNotificationQueue] = None


def get_orch_run_notification_queue() -> OrchRunNotificationQueue:
    """进程级单例。"""
    global _global_queue
    if _global_queue is None:
        _global_queue = OrchRunNotificationQueue()
    return _global_queue


def resolve_session_id(run_id: str) -> str:
    """按 run_id 查 ``orch_runs.session_id``；查不到返回空串。

    让事件发布方（子代理 sink 等）无需自带 session_id —— 编排 run 的会话
    归属只有 ``orch_runs`` 表知道。查库失败按空串降级，不抛。
    """
    if not run_id:
        return ""
    try:
        from backend.data.orch_run_repo import OrchRunRepository

        run = OrchRunRepository().get(run_id)
        if run is None:
            return ""
        return run.session_id or ""
    except Exception as exc:  # noqa: BLE001 — 通知降级不影响主流
        logger.debug("解析 run session_id 失败 (%s): %s", run_id, exc)
        return ""


def push_run_notification(
    run_id: str,
    status: str,
    *,
    session_id: Optional[str] = None,
    task_id: Optional[str] = None,
    title: Optional[str] = None,
    body: Optional[str] = None,
) -> None:
    """推一条编排 run 通知（自身吞错 —— 通知失败不影响主流）。

    ``session_id`` 缺省时按 run_id 反查 ``orch_runs``。
    """
    if not run_id:
        return
    try:
        resolved = session_id if session_id is not None else resolve_session_id(run_id)
        get_orch_run_notification_queue().push(
            run_id,
            status,
            session_id=resolved or "",
            task_id=task_id or "",
            title=title or "",
            body=body or "",
        )
    except Exception as exc:  # noqa: BLE001 — 通知降级不影响主流
        logger.debug("推送编排 run 通知失败 (%s): %s", run_id, exc)


def summarize_for_notification(text: Optional[str]) -> str:
    """把 run 摘要压成一行、限长，供通知正文使用。"""
    if not text:
        return ""
    compact = " ".join(str(text).split())
    if len(compact) <= SUMMARY_MAX_CHARS:
        return compact
    return compact[: SUMMARY_MAX_CHARS - 1] + "…"


__all__ = [
    "MAX_ORCH_RUN_NOTIFICATIONS",
    "OrchRunNotificationQueue",
    "SUMMARY_MAX_CHARS",
    "get_orch_run_notification_queue",
    "push_run_notification",
    "resolve_session_id",
    "summarize_for_notification",
]
