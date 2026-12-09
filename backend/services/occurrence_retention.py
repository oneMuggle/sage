"""occurrence 账本保留策略（S10）。

此前仅在调度器构造时一次性清理 30 天前记录（单次最多 5000 条），长期
运行进程的账本无界增长。现在策略可经环境变量配置，并注册到 leader 侧
共享调度器做周期维护（默认每日一次）：

- 按时间：删除 ``finished_at``/``updated_at`` 早于 ``retention_days`` 的记录；
- 按条数：终态记录按时间倒序只保留最新 ``max_terminal_rows`` 条。

非法配置值回退默认，不阻断启动。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Mapping, Optional

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 30
DEFAULT_MAX_TERMINAL_ROWS = 5000
#: 每日一次 leader 维护 tick（1440 分钟）。
DEFAULT_PRUNE_INTERVAL_MINUTES = 1440

ENV_RETENTION_DAYS = "SAGE_OCCURRENCE_RETENTION_DAYS"
ENV_MAX_ROWS = "SAGE_OCCURRENCE_MAX_ROWS"
ENV_PRUNE_INTERVAL_MINUTES = "SAGE_OCCURRENCE_PRUNE_INTERVAL_MINUTES"

#: leader 侧共享调度器上的周期维护作业 id。
PRUNE_JOB_ID = "scheduled-occurrence-prune"


@dataclass(frozen=True)
class OccurrenceRetentionPolicy:
    retention_days: int = DEFAULT_RETENTION_DAYS
    max_terminal_rows: int = DEFAULT_MAX_TERMINAL_ROWS
    prune_interval_minutes: int = DEFAULT_PRUNE_INTERVAL_MINUTES


def _positive_int(raw: Optional[str], default: int, name: str) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        logger.warning("invalid %s=%r, using default %d", name, raw, default)
        return default
    if value <= 0:
        logger.warning("non-positive %s=%r, using default %d", name, raw, default)
        return default
    return value


def load_policy(
    environ: Optional[Mapping[str, str]] = None,
) -> OccurrenceRetentionPolicy:
    """从环境变量加载保留策略（缺省/非法值回退默认）。"""
    env = os.environ if environ is None else environ
    return OccurrenceRetentionPolicy(
        retention_days=_positive_int(
            env.get(ENV_RETENTION_DAYS), DEFAULT_RETENTION_DAYS, ENV_RETENTION_DAYS
        ),
        max_terminal_rows=_positive_int(
            env.get(ENV_MAX_ROWS), DEFAULT_MAX_TERMINAL_ROWS, ENV_MAX_ROWS
        ),
        prune_interval_minutes=_positive_int(
            env.get(ENV_PRUNE_INTERVAL_MINUTES),
            DEFAULT_PRUNE_INTERVAL_MINUTES,
            ENV_PRUNE_INTERVAL_MINUTES,
        ),
    )
