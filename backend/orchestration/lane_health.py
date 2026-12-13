"""Lane 心跳健康事件外显（2026-12-08）。

``HeartbeatMonitor`` 检测到 lane 停滞（STALLED）或传输死亡
（TRANSPORT_DEAD）后，此前只更新注册表中的心跳状态，没有任何恢复动作
或用户可见事件。本模块把观测事实转成 canonical ``lane.stalled`` 事件：

- 只描述观测（status=stalled|dead），**不改变 lane 状态机**；
  重试/终止等恢复动作留给后续 recovery recipe（P1）。
- EventHub 未装配、事件构造失败等一律静默降级 —— 观测绝不杀执行。
- 回调签名为 ``async (lane) -> None``，与 ``HeartbeatMonitor`` 的
  ``on_stalled`` / ``on_dead`` 对齐。
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from backend.domain.orch_events import LaneEventType, make_event

logger = logging.getLogger(__name__)

#: 心跳健康状态 → canonical 事件负载中的 status 取值。
_HEALTH_STATUS = {"stalled": "stalled", "dead": "dead"}


def make_lane_health_callback(kind: str):
    """构造 HeartbeatMonitor 回调；kind ∈ {"stalled", "dead"}。

    惰性解析 EventHub（启动期装配顺序不敏感），失败只记 debug。
    """
    if kind not in _HEALTH_STATUS:
        raise ValueError(f"未知心跳健康类型: {kind!r}")

    async def _callback(lane) -> None:
        try:
            run_id = getattr(lane, "run_id", None)
            if not run_id:
                return  # API 直建的历史 lane 可能无 run 归属 —— 无处广播
            from backend.api.orch_run_control import get_event_hub

            hub = get_event_hub()
            if hub is None:
                return
            heartbeat = getattr(lane, "heartbeat", None)
            last_ping = getattr(heartbeat, "last_ping_at", None)
            now_ms = int(time.time() * 1000)
            age_ms: Optional[int] = (
                max(0, now_ms - int(last_ping))
                if isinstance(last_ping, (int, float))  # noqa: UP038 - Py3.8 LTS
                else None
            )
            metadata = getattr(lane, "metadata", None) or {}
            task_id = metadata.get("task_id") or getattr(lane, "task_id", "")
            # 评审 L2：前端 entity 校验要求值非 null —— 缺失时省略键，
            # 不得把 None 写进 entity（否则整条事件被前端丢弃）。
            entity = {
                "lane_id": lane.lane_id,
                "agent_id": getattr(lane, "agent_id", None),
            }
            if task_id:
                entity["task_id"] = str(task_id)
            event = make_event(
                run_id=run_id,
                seq=0,
                event_type=LaneEventType.LANE_STALLED.value,
                producer="heartbeat-monitor",
                entity=entity,
                payload={
                    "status": _HEALTH_STATUS[kind],
                    "heartbeat_status": getattr(
                        getattr(heartbeat, "status", None), "value", "unknown"
                    ),
                    "last_ping_at": int(last_ping)
                    if isinstance(last_ping, (int, float))  # noqa: UP038 - Py3.8 LTS
                    else None,
                    "age_ms": age_ms,
                    "interrupt_grace": kind == "dead",
                },
            )
            await hub.publish(event)
        except Exception as exc:  # noqa: BLE001 — 观测绝不杀执行
            logger.debug("lane.stalled 事件发布失败 kind=%s: %s", kind, exc)

    return _callback


__all__ = ["make_lane_health_callback"]
