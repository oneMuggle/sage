"""定时任务失败事故（incident）聚合与告警冷却（S7，批次 2A）。

同一个任务连续以相同错误失败时，不再每个 tick 都推送通知：

- 归一化错误签名（小写、数字/十六进制折叠为 ``#``、限长）；
- 首次失败进入 ``detected``，首次告警后进入 ``alerted``；
- 冷却期（默认 1h）内不再告警；未解决超过 24h 再提醒一次；
- 成功后置 ``resolved``，下次新失败重新计数。

状态保存在进程内存（诊断可见）；重启后从失败重新累积——告警节流可接受。
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

from backend.utils.timezones import utc_now

#: 同一签名首次告警后的冷却期。
ALERT_COOLDOWN_SECONDS = 3600
#: 未解决事故的再次提醒间隔。
REMIND_AFTER_SECONDS = 24 * 3600


def normalize_error_signature(error: Optional[str]) -> str:
    """把错误文本归一化为稳定签名（去数字波动、限长）。"""
    text = (error or "").strip().lower()
    text = re.sub(r"0x[0-9a-f]+", "#", text)
    text = re.sub(r"\d+", "#", text)
    text = re.sub(r"\s+", " ", text)
    return text[:200]


@dataclass
class SchedulerIncident:
    task_id: str
    signature: str
    count: int
    state: str  # detected | alerted | resolved
    first_seen_at: datetime
    last_seen_at: datetime
    last_alert_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None


class SchedulerIncidentTracker:
    """按 (task_id, 签名) 聚合失败并决定是否推送告警。"""

    def __init__(
        self,
        alert_cooldown_seconds: int = ALERT_COOLDOWN_SECONDS,
        remind_after_seconds: int = REMIND_AFTER_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self._incidents: Dict[tuple, SchedulerIncident] = {}
        self._cooldown = int(alert_cooldown_seconds)
        self._remind_after = int(remind_after_seconds)

    def observe_failure(
        self,
        task_id: str,
        error: Optional[str],
        now: Optional[datetime] = None,
    ) -> bool:
        """记录一次失败；返回本次是否应该推送告警（首次/冷却后/24h 提醒）。"""
        moment = now or utc_now()
        signature = normalize_error_signature(error)
        key = (task_id, signature)
        with self._lock:
            incident = self._incidents.get(key)
            if incident is None or incident.state == "resolved":
                incident = SchedulerIncident(
                    task_id=task_id,
                    signature=signature,
                    count=1,
                    state="detected",
                    first_seen_at=moment,
                    last_seen_at=moment,
                )
                self._incidents[key] = incident
            else:
                incident.count += 1
                incident.last_seen_at = moment

            if incident.last_alert_at is None:
                incident.state = "alerted"
                incident.last_alert_at = moment
                return True
            elapsed = (moment - incident.last_alert_at).total_seconds()
            if elapsed >= self._remind_after:
                incident.last_alert_at = moment
                return True
            return False

    def observe_success(
        self, task_id: str, now: Optional[datetime] = None
    ) -> None:
        """任务成功后把该任务的全部事故置 resolved。"""
        moment = now or utc_now()
        with self._lock:
            for incident in self._incidents.values():
                if incident.task_id == task_id and incident.state != "resolved":
                    incident.state = "resolved"
                    incident.resolved_at = moment

    def snapshot(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            incidents = sorted(
                self._incidents.values(),
                key=lambda item: item.last_seen_at,
                reverse=True,
            )[:limit]
            return [
                {
                    "task_id": item.task_id,
                    "signature": item.signature,
                    "count": item.count,
                    "state": item.state,
                    "first_seen_at": item.first_seen_at.isoformat(),
                    "last_seen_at": item.last_seen_at.isoformat(),
                    "last_alert_at": (
                        item.last_alert_at.isoformat()
                        if item.last_alert_at
                        else None
                    ),
                    "resolved_at": (
                        item.resolved_at.isoformat() if item.resolved_at else None
                    ),
                }
                for item in incidents
            ]

    def reset(self) -> None:
        with self._lock:
            self._incidents.clear()


_tracker: Optional[SchedulerIncidentTracker] = None


def get_scheduler_incident_tracker() -> SchedulerIncidentTracker:
    global _tracker
    if _tracker is None:
        _tracker = SchedulerIncidentTracker()
    return _tracker


def reset_scheduler_incident_tracker() -> None:
    global _tracker
    _tracker = None


__all__ = [
    "ALERT_COOLDOWN_SECONDS",
    "REMIND_AFTER_SECONDS",
    "SchedulerIncident",
    "SchedulerIncidentTracker",
    "get_scheduler_incident_tracker",
    "normalize_error_signature",
    "reset_scheduler_incident_tracker",
]
