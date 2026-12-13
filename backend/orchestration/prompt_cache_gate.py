"""前缀缓存闸门（2026-12-04，智能体能力优化 M5）。

wave 内首批并发任务共享同一 LLM 前缀。每个子 agent 若同时发起请求，会各自
计费前缀 token；由本闸门把同 wave 内的首批任务串行化：首个任务先跑，把公共
前缀写入 provider 缓存，其余任务在首个完成后并发。

语义保证
--------
- ``enabled=False`` 或任务数 < ``min_group`` → 直接 ``asyncio.gather``，
  与旧行为一致。
- 首个任务失败 → 其余照常并发，最后重抛首个异常（与 ``asyncio.gather`` 默
  认语义对齐）。
- ``CancelledError`` 立即向上透传，不吞不延。
- 闸门**只排序**，不改变信号量限流（``max_concurrent_subagents`` 仍在
  ``_run_one_inner`` 内生效）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["PromptCacheGate"]


class PromptCacheGate:
    """串行化首批派发，让首个请求把共享前缀写入 provider prompt cache。"""

    def __init__(self, enabled: bool = True, min_group: int = 2) -> None:
        self._enabled = enabled
        self._min_group = max(1, min_group)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def min_group(self) -> int:
        return self._min_group

    async def gather(
        self,
        coros: List[Awaitable[Any]],
        *,
        prefix_key: str = "",
    ) -> List[Any]:
        """串行化首个协程后并发其余协程。返回值顺序与 ``coros`` 一致。"""
        items = list(coros)
        n = len(items)
        if not self._enabled or n < self._min_group or n == 0:
            return list(await asyncio.gather(*items))

        logger.debug(
            "PromptCacheGate: seeding prefix_key=%r with %d tasks",
            prefix_key,
            n,
        )

        first_exc: Optional[BaseException] = None
        first_result: Any = None
        try:
            first_result = await items[0]
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 — gate 须捕获一切异常以继续
            first_exc = exc

        rest: List[Any] = []
        if n > 1:
            rest = list(
                await asyncio.gather(*items[1:], return_exceptions=True)
            )

        # 重抛首个异常（与 asyncio.gather 默认语义一致）
        if first_exc is not None:
            raise first_exc
        for item in rest:
            if isinstance(item, BaseException):
                raise item

        return [first_result, *rest]
