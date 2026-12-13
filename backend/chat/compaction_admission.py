# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""压缩编排的准入与预计算门控助手（P1-A）。

从 ``backend/api/chat_session_lifecycle`` 拆出，使会话生命周期模块保持在
架构棘轮 800 行以内。本模块为纯函数 + 环境读取，无 DB / 无 LLM 调用。
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, List, Optional

from backend.chat.compaction import estimate_messages_tokens

logger = logging.getLogger(__name__)

#: 预计算启动的缓存温热窗口（秒，近似 provider 前缀缓存）；env 可覆盖，
#: 0 = 关闭门控。
DEFAULT_PREPARED_CACHE_TTL_SECONDS = 300.0
ENV_PREPARED_CACHE_TTL_SECONDS = "SAGE_PREPARED_CACHE_TTL_SECONDS"
#: 预计算换入时，保留尾部最多占准入预算的比例（仿 opencode）。
PREPARED_TAIL_MAX_RATIO = 0.4


def admit_compaction_result(
    candidate: List[Any],
    before_tokens: int,
    admission_limit: Optional[int],
) -> bool:
    """压缩产物 final admission —— 必须回到阈值以内且确实变小。

    ``admission_limit`` 为空/≤0 时保持旧行为（不校验）；估算异常按通过
    处理（fail-open，估算失败不应阻断压缩）。
    """
    if not admission_limit or admission_limit <= 0:
        return True
    try:
        after = estimate_messages_tokens(candidate)
    except Exception:  # noqa: BLE001 — 估算失败不阻断
        return True
    if after > admission_limit:
        logger.warning(
            "[P1-A] 压缩结果未达准入：after=%s > limit=%s", after, admission_limit
        )
        return False
    if before_tokens > 0 and after >= before_tokens:
        logger.warning(
            "[P1-A] 压缩结果未变小：after=%s >= before=%s", after, before_tokens
        )
        return False
    return True


def latest_message_time_ms(messages: List[Any]) -> Optional[float]:
    """会话最近一条消息的时间戳（毫秒）；无时间戳返回 None。"""
    latest: Optional[float] = None
    for message in messages:
        created = (
            message.get("created_at")
            if isinstance(message, dict)
            else getattr(message, "created_at", None)
        )
        if isinstance(created, (int, float)):  # noqa: UP038 — py38 运行期校验
            value = float(created)
            latest = value if latest is None else max(latest, value)
    return latest


def prepared_cache_warm(
    messages: List[Any], now_ms: Optional[float] = None
) -> bool:
    """最近活动是否仍在缓存温热窗口内（近似 provider 前缀缓存）。

    以会话最近消息时间为最近活动；无时间戳时保守放行；TTL≤0 关闭门控。
    """
    raw = os.environ.get(ENV_PREPARED_CACHE_TTL_SECONDS, "").strip()
    try:
        ttl_seconds = (
            float(raw) if raw else DEFAULT_PREPARED_CACHE_TTL_SECONDS
        )
    except ValueError:
        ttl_seconds = DEFAULT_PREPARED_CACHE_TTL_SECONDS
    if ttl_seconds <= 0:
        return True
    latest = latest_message_time_ms(messages)
    if latest is None:
        return True
    current = time.time() * 1000.0 if now_ms is None else float(now_ms)
    return (current - latest) <= ttl_seconds * 1000.0


__all__ = [
    "DEFAULT_PREPARED_CACHE_TTL_SECONDS",
    "ENV_PREPARED_CACHE_TTL_SECONDS",
    "PREPARED_TAIL_MAX_RATIO",
    "admit_compaction_result",
    "latest_message_time_ms",
    "prepared_cache_warm",
]
