"""异步记忆提取队列 — 让聊天响应关键路径不再等待 LLM 事实提取。

把 ``extract_and_store_memory``（含一次 LLM 调用）从 hex ``run_turn``
第 7 步与 legacy ``_extract_legacy_chat_memory`` 的 inline await 中
剥离出来，投递到本队列由**单 worker** 串行消费：

- 顺序保证 + 天然背压：单 worker 串行，LLM 提取本就慢，并发只会叠加负载
- best-effort：任何失败只 warning，绝不外抛、不影响聊天
- 可测试：``drain()`` 等待队列清空 + worker 空闲，测试可确定性断言
- 六边形纯净：不依赖 FastAPI（``BackgroundTasks`` 方案已评估否决）

与 ``file_mutation_queue.py``（A26）同构，但 ``submit`` 是**非阻塞**
（只入队即返回，不等结果）—— 记忆提取不需要调用方等待结果。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import Any, Optional

from backend.domain.capacity import CapacityGroup
from backend.services.capacity import get_capacity_coordinator

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExtractionRequest:
    """一次记忆提取请求（与 ``extract_and_store_memory`` 参数同构）。"""

    memory_port: Any
    extractor: Any
    user_text: str
    assistant_text: str
    session_id: Optional[str]
    enabled: bool
    #: 本轮工具执行观察到的环境事实文本（如 shell 降级提示），可为空串。
    tool_observations: str = ""
    #: M3-Task 4: 会话专家的 agent_id；默认 "primary" 回落默认助手私有层。
    agent_id: str = "primary"


class MemoryExtractionQueue:
    """异步记忆提取队列（单 worker 串行消费）。"""

    def __init__(self) -> None:
        # py38 的 asyncio.Queue 在 __init__ 即绑定 get_event_loop() 的循环；
        # 惰性创建，让队列绑定到实际运行 submit/drain 的那个循环。
        self._queue: Optional[asyncio.Queue[ExtractionRequest]] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._completed = 0
        self._failed = 0
        self._skipped = 0

    # ---- 公共 API ------------------------------------------------------- #

    def submit(self, request: ExtractionRequest) -> None:
        """非阻塞投递提取请求；无效请求（None port / disabled）直接跳过。"""
        if request.memory_port is None or not request.enabled:
            self._skipped += 1
            return
        self._get_queue().put_nowait(request)
        self._ensure_worker()

    def start(self) -> None:
        """确保 worker 已启动（幂等；main.py lifespan 调用）。"""
        self._ensure_worker()

    def stop(self) -> None:
        """取消 worker 任务（生产 shutdown 用）。"""
        if self._worker_task is not None and not self._worker_task.done():
            with contextlib.suppress(Exception):
                self._worker_task.cancel()
        self._worker_task = None

    async def drain(self, timeout: float = 5.0) -> None:
        """等待队列清空 + 所有项处理完成；超时返回（best-effort，不抛）。"""
        try:
            await asyncio.wait_for(self._get_queue().join(), timeout=timeout)
        except Exception:  # noqa: BLE001 - best-effort，超时/异常都不外抛
            logger.debug("memory extraction drain timed out after %.1fs", timeout)

    def pending(self) -> int:
        """当前排队未处理的请求数。"""
        return self._get_queue().qsize()

    @property
    def completed(self) -> int:
        return self._completed

    @property
    def failed(self) -> int:
        return self._failed

    @property
    def skipped(self) -> int:
        return self._skipped

    # ---- 内部实现 ------------------------------------------------------- #

    def _get_queue(self) -> asyncio.Queue[ExtractionRequest]:
        """惰性创建队列——必须绑定到当前运行的循环（py38 Queue 即建即绑）。"""
        if self._queue is None:
            self._queue = asyncio.Queue()
        return self._queue

    def _ensure_worker(self) -> None:
        """懒启动 worker（幂等）；submit 与 start 共用。"""
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(
                self._worker(), name="memory-extraction-worker"
            )

    async def _worker(self) -> None:
        """单 worker 循环：消费队列 → 提取 → 失败隔离。"""
        while True:
            try:
                request = await asyncio.wait_for(self._get_queue().get(), timeout=0.5)
            except asyncio.TimeoutError:  # noqa: UP041 — py3.10/3.8 中 asyncio.TimeoutError ≠ builtin TimeoutError
                continue
            except asyncio.CancelledError:
                break

            # 容量准入（O10）：memory 组槽位用尽时把请求放回队列，稍后重试。
            lease, denial = get_capacity_coordinator().acquire(
                CapacityGroup.MEMORY.value
            )
            if denial is not None:
                logger.debug(
                    "记忆提取容量不足，稍后重试：%s",
                    denial.detail or denial.reason,
                )
                # 先 put_nowait（unfinished +1）再 task_done()（-1），净变化为 0：
                # 队列的 unfinished 计数不漂移，且不会在 task_done 前触底提前唤醒
                # join() 的等待者。
                self._get_queue().put_nowait(request)
                self._get_queue().task_done()
                try:
                    await asyncio.sleep(1.0)
                except asyncio.CancelledError:
                    break
                continue

            try:
                await self._process(request)
                self._completed += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败不杀 worker
                self._failed += 1
                logger.warning(
                    "memory extraction failed (session=%s): %s",
                    request.session_id,
                    exc,
                )
            finally:
                self._get_queue().task_done()
                get_capacity_coordinator().release(lease)

    async def _process(self, request: ExtractionRequest) -> None:
        """复用 hex/legacy 共用的统一写入路径（worker 内惰性导入防循环）。"""
        from backend.application.services.chat_service import extract_and_store_memory

        await extract_and_store_memory(
            memory_port=request.memory_port,
            extractor=request.extractor,
            user_text=request.user_text,
            assistant_text=request.assistant_text,
            session_id=request.session_id,
            enabled=request.enabled,
            tool_observations=request.tool_observations,
            agent_id=request.agent_id,
        )


# 全局单例（与 get_usage_store 同模式）
_extraction_queue: Optional[MemoryExtractionQueue] = None


def get_memory_extraction_queue() -> MemoryExtractionQueue:
    """获取全局 MemoryExtractionQueue 单例。"""
    global _extraction_queue
    if _extraction_queue is None:
        _extraction_queue = MemoryExtractionQueue()
    return _extraction_queue


def reset_memory_extraction_queue() -> None:
    """重置单例并取消残留 worker（仅测试用）。"""
    global _extraction_queue
    if _extraction_queue is not None:
        _extraction_queue.stop()
        _extraction_queue = None
