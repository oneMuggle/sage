# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v47：回填条件目标的默认执行条件。

旧版前端选择“闲时执行”但未添加条件时会提交空列表，界面却承诺使用
“空闲 15 分钟 + 闲时时间窗口”。迁移为这类历史目标写入真实条件：

- idle: ``min_idle_minutes=15``
- time_window: 继承目标已有的顶层时间窗口

新请求由 API 校验；幂等：已有非空条件的目标不改写。
"""

from __future__ import annotations

import json
from typing import Any


def _v47_goal_conditional_condition_backfill(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='autonomous_goals'"
    )
    if cursor.fetchone() is None:
        return

    rows = cursor.execute(
        "SELECT id, time_window, trigger_mode, execution_conditions "
        "FROM autonomous_goals WHERE trigger_mode = 'conditional'"
    ).fetchall()
    for row in rows:
        existing = row["execution_conditions"]
        if existing:
            parsed = json.loads(existing)
            if parsed:
                continue
        try:
            window = json.loads(row["time_window"]) if row["time_window"] else {}
        except (TypeError, ValueError):
            window = {}
        start = window.get("off_peak_start", "22:00")
        end = window.get("off_peak_end", "06:00")
        conditions = [
            {"type": "idle", "params": {"min_idle_minutes": 15}},
            {
                "type": "time_window",
                "params": {
                    "start": start,
                    "end": end,
                    "weekends_off_peak": window.get("weekends_off_peak", True),
                    "holidays": window.get("holidays", []),
                },
            },
        ]
        cursor.execute(
            "UPDATE autonomous_goals SET execution_conditions = ? WHERE id = ?",
            (json.dumps(conditions, ensure_ascii=False), row["id"]),
        )
    conn.commit()
