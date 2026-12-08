"""项目健康告警通知（2026-11-14 M1；X2 迁入持久化 outbox）。

沿革：M1 时是与 BackgroundNotificationQueue 同构的进程内 bounded deque，
Electron 通过 ``GET /api/v1/scheduled/notifications/pending`` 的
``project_health`` 键排空 —— 重启即丢失、拉取即消失（无回执）。

X2 起队列本体改为 ``notification_outbox`` 的薄适配器（kind:
``project_health``）：
- push 幂等覆盖：ref = ``{project_id}:{severity}``，同一项目同一严重度
  的多次告警坍缩为最新一条（与 monitor 的节流键语义一致）；
- ``drain()`` 保留旧 API 语义（"排空"）：拉取后写 ``delivered_at``。
  正常消费方（Electron）走 ``/scheduled/notifications/pending`` 统一
  outbox 拉取 + ack 回执，不再经过本类的 drain。
- ``size()`` 读取 outbox 未投递计数。

Python 3.8 兼容：本文件将被 cherry-pick 到 release/win7 分支，不使用 PEP 604
联合类型写法，也不使用内建泛型下标。
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from backend.services.notification_outbox import (
    PROJECT_HEALTH_KIND,
    drain_outbox,
    mark_delivered,
    pending_count,
    push_project_health_notification,
)
from backend.utils.timezones import utc_now

#: 未消费通知上限（保留常量兼容；outbox 由幂等覆盖 + 外部裁剪控制增长）。
MAX_PROJECT_HEALTH_NOTIFICATIONS = 100


class ProjectHealthNotificationQueue:
    """项目健康告警的 outbox 适配器（保留既有 push/drain/size API）。"""

    def __init__(self, maxlen: int = MAX_PROJECT_HEALTH_NOTIFICATIONS) -> None:
        # 保留构造参数兼容；outbox 行数由 ref 幂等覆盖限制，
        # 不再需要进程内 deque 的 maxlen。
        self._maxlen = maxlen

    def push(
        self,
        project_id: str,
        project_name: str,
        severity: str,
        title: str,
        body: str,
    ) -> None:
        """记录一条项目健康告警（写入持久化 outbox）。"""
        payload: Dict[str, Any] = {
            "kind": PROJECT_HEALTH_KIND,
            "project_id": str(project_id),
            "project_name": project_name,
            "severity": severity,
            "title": title,
            "body": body,
            "created_at": utc_now().isoformat(),
        }
        push_project_health_notification(str(project_id), severity, payload)

    def drain(self) -> List[Dict[str, Any]]:
        """拉取并标记已投递（旧 API 语义；消费方优先走 pending 端点）。"""
        items = drain_outbox(
            kind=PROJECT_HEALTH_KIND, limit=MAX_PROJECT_HEALTH_NOTIFICATIONS
        )
        if items:
            mark_delivered([str(item["outbox_id"]) for item in items])
        return items

    def size(self) -> int:
        """当前未投递告警数（诊断用）。"""
        return pending_count(PROJECT_HEALTH_KIND)


_queue: Optional[ProjectHealthNotificationQueue] = None
_queue_lock = threading.Lock()


def get_project_health_notification_queue() -> ProjectHealthNotificationQueue:
    """进程级单例。"""
    global _queue
    with _queue_lock:
        if _queue is None:
            _queue = ProjectHealthNotificationQueue()
        return _queue


def reset_project_health_notification_queue() -> None:
    """测试用：丢弃单例。"""
    global _queue
    with _queue_lock:
        _queue = None


__all__ = [
    "MAX_PROJECT_HEALTH_NOTIFICATIONS",
    "ProjectHealthNotificationQueue",
    "get_project_health_notification_queue",
    "reset_project_health_notification_queue",
]
