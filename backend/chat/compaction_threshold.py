"""压缩阈值解析（显式 env/settings > 窗口派生 > 旧口径 18k）。

从 ``backend/chat/compaction.py`` 拆出，使主模块不超出架构棘轮基线行数。
语义要点（2026-12-10 大窗口修正）：

- 显式阈值（env ``SAGE_COMPACT_THRESHOLD`` / settings ``compact_threshold_tokens``）
  值 ``<= 0`` 表示"自动（按模型窗口派生）"，不再被当作阈值 0（那会导致
  消息数达标后每轮都触发压缩）；
- 无显式覆盖时走 ``context_budget_model.derive_compact_threshold``
  （窗口派生 + 90% 比例上限），窗口未知回退旧口径 18k（不超过窗口）；
- 显式阈值超过窗口 90% 时告警一次（不阻断，用户显式意图优先）。
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Optional

from backend.chat.context_budget_model import (
    DEFAULT_COMPACT_THRESHOLD_TOKENS,
    derive_compact_threshold,
    resolve_history_budget,
    resolve_trigger_ratio_cap,
)

logger = logging.getLogger(__name__)

#: settings KV 白名单 key（见 backend/data/settings_repo.py:KEYS）
SETTINGS_KEY = "compact_threshold_tokens"

#: env 覆盖开关
ENV_THRESHOLD_KEY = "SAGE_COMPACT_THRESHOLD"


def _parse_explicit_threshold(raw: str, source: str) -> Optional[int]:
    """解析显式阈值；<=0 表示"自动（按窗口派生）"，返回 None 回退下一层。"""
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        logger.warning("%s=%r 不是合法整数，回退下一层", source, raw)
        return None
    if value <= 0:
        logger.debug("%s=%s 表示自动（按窗口派生），回退下一层", source, raw.strip())
        return None
    return value


def resolve_explicit_threshold() -> Optional[int]:
    """显式阈值（env > settings KV）；None 表示自动/未配置。"""
    env_raw = os.environ.get(ENV_THRESHOLD_KEY)
    if env_raw:
        value = _parse_explicit_threshold(env_raw, ENV_THRESHOLD_KEY)
        if value is not None:
            return value
    try:
        # 延迟导入避免模块级循环依赖（settings_repo → database）
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get(SETTINGS_KEY)
    except Exception as exc:  # DB 未初始化等极端场景
        logger.warning("读取 settings %s 失败: %s，按未配置处理", SETTINGS_KEY, exc)
        return None
    if raw is not None and raw.strip():
        return _parse_explicit_threshold(raw, SETTINGS_KEY)
    return None


#: 已告警过的 (阈值, 窗口, 上限) 组合 —— lru_cache 有界，避免无界增长；
#: 显式阈值超窗只提醒一次，避免每轮刷屏。
@lru_cache(maxsize=256)
def _warn_threshold_over_window(
    threshold: int, context_window: int, cap: int
) -> None:
    logger.warning(
        "显式压缩阈值 %d 超过窗口 %d 的触发上限 %d，接近上限时请求可能溢出，"
        "建议改用自动模式（阈值 0）或调低该值",
        threshold,
        context_window,
        cap,
    )


def warn_if_threshold_exceeds_window(
    threshold: int, context_window: Optional[int]
) -> None:
    """显式阈值超过窗口触发上限（默认 90%，可用 env 覆盖）时告警一次。"""
    if not context_window or context_window <= 0:
        return
    cap = int(context_window * resolve_trigger_ratio_cap())
    if threshold > cap:
        _warn_threshold_over_window(threshold, int(context_window), cap)


def get_compact_threshold(default: int = DEFAULT_COMPACT_THRESHOLD_TOKENS) -> int:
    """读取压缩阈值，优先级：env > settings KV > default。

    值 <=0 视为"自动（按窗口派生）"，回退下一层；任何一层解析失败
    （非整数 / DB 不可用）同样静默降级，保证阈值读取本身永不抛错。
    """
    explicit = resolve_explicit_threshold()
    return explicit if explicit is not None else default


def default_compact_threshold(
    context_window: Optional[int] = None,
    max_output_tokens: Optional[int] = None,
    tools_tokens: int = 0,
) -> int:
    """读取"无显式覆盖时"的压缩阈值（RT3，round7 口径统一）。

    优先级：显式覆盖（env/settings，0=自动不参与）> 窗口派生 > 旧口径 18k（≤ 窗口）。
    """
    explicit = resolve_explicit_threshold()
    if explicit is not None:
        warn_if_threshold_exceeds_window(explicit, context_window)
        return explicit
    derived = derive_compact_threshold(context_window, max_output_tokens, tools_tokens)
    if derived > 0:
        return derived
    fallback = resolve_history_budget(None)
    return min(fallback, context_window) if context_window else fallback


__all__ = [
    "ENV_THRESHOLD_KEY",
    "SETTINGS_KEY",
    "default_compact_threshold",
    "get_compact_threshold",
    "resolve_explicit_threshold",
    "warn_if_threshold_exceeds_window",
]
