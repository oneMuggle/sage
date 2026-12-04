"""M11 —— 跨平台 SSE 进度推送。

``GET /api/v1/orchestration/runs/{run_id}/events`` 以 ``text/event-stream``
把 canonical ``RunEvent`` 逐条下发给 Web / 远程客户端，使其不再依赖
Electron IPC。

与 ``/orch/runs/{run_id}/events``（NDJSON 帧）互补：

- NDJSON 端点：Electron 主进程按行解析，保持既有行为不变；
- SSE 端点：标准 EventSource / fetch 读流，浏览器与远程客户端直连。

复用 ``EventHub.subscribe`` 的 replay + live 语义：``after_seq`` 之后保留
历史先重放，再持续推送新事件；慢客户端由 EventHub 自身的有界队列保护，
断线重连携带 ``last-event-id`` 即可续传。

鉴权由全局 ``LocalAuthMiddleware`` 统一处理（``Authorization: Bearer``），
本路由不额外校验。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncIterator

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from backend.domain.orch_events import RunEvent

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/orchestration/runs", tags=["orchestration"])


def _sse_frame(event: RunEvent) -> str:
    """把单个 ``RunEvent`` 编码成一条 SSE 帧。

    ``id`` 取 run 内单调 seq —— 浏览器 EventSource 会把最后一个 id 存为
    ``last-event-id``，重连时由客户端回传为 ``after_seq`` 实现断点续传。
    """
    payload = json.dumps(event.to_dict(), ensure_ascii=False)
    return f"id: {event.seq}\nevent: {event.event_type}\ndata: {payload}\n\n"


def _error_frame(message: str) -> str:
    payload = json.dumps({"error": message}, ensure_ascii=False)
    return f"event: error\ndata: {payload}\n\n"


@router.get("/{run_id}/events")
async def stream_run_events(
    request: Request,
    run_id: str,
    after_seq: int = Query(default=0, ge=0),
) -> StreamingResponse:
    """SSE 事件流，支持 ``after_seq`` 续传。"""
    from backend.api.orch_run_control import get_event_hub

    event_hub = get_event_hub()
    if event_hub is None:
        return StreamingResponse(
            _error_stream("not_initialized"),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    async def generate() -> AsyncIterator[str]:
        subscription = await event_hub.subscribe(run_id, after_seq=after_seq)
        try:
            async for event in subscription:
                if await request.is_disconnected():
                    break
                yield _sse_frame(event)
        except asyncio.CancelledError:
            pass
        finally:
            await subscription.close()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


async def _error_stream(message: str) -> AsyncIterator[str]:
    yield _error_frame(message)


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
