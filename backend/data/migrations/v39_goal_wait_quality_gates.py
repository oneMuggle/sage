# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v39：目标质量门禁（G8）与显式等待相位（G9）。

- ``autonomous_goals`` 增加 ``quality_gates``（TEXT/JSON）：每轮在 LLM
  审计前执行的确定性命令列表（测试 / lint / 构建），失败输出直接驱动
  下一轮。
- ``autonomous_goals`` 增加 ``wait_on``（TEXT/JSON）：WAITING 相位的
  等待屏障（``job`` / ``session`` / ``pid`` / ``seconds`` /
  ``delegation``），NULL 表示不在等待。

幂等：PRAGMA table_info 判列（沿用 v36 ``_add_column`` 模式）。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v39_goal_wait_quality_gates(conn: Any) -> None:
    cursor = conn.cursor()

    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='autonomous_goals'"
    )
    if cursor.fetchone():
        _add_column(
            cursor, "autonomous_goals", "quality_gates",
            "quality_gates TEXT",
        )
        _add_column(
            cursor, "autonomous_goals", "wait_on", "wait_on TEXT",
        )
