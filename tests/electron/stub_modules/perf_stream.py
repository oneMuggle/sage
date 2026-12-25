"""§252: paced long content_delta stream for the budgeted perf e2e.

Marker in the chat message: ``__PERF_STREAM__:<chunks>:<delay_ms>`` (both
parts optional, defaults below). The stub deliberately does NOT batch — it
emits one flushed ``content_delta`` NDJSON line per chunk (``delay_ms``
apart) so the renderer coalescer (§246) must absorb the token cadence —
then a ``done`` event carrying the full content (all tokens joined:
``tok0000 ``..``tok{chunks-1:04d} ``).

A paragraph break (``\\n\\n``) is inserted every 20 tokens so the stream
resembles a real answer (``splitStableChunks`` can freeze stable blocks
instead of re-parsing one ever-growing paragraph).
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict

from .common import StubContext

#: Marker in the chat message that selects the paced perf stream.
PERF_STREAM_MARKER = "__PERF_STREAM__"
PERF_STREAM_DEFAULT_CHUNKS = 240
PERF_STREAM_DEFAULT_DELAY_MS = 12
PERF_STREAM_MAX_CHUNKS = 2000
PERF_STREAM_MAX_DELAY_MS = 200


def parse_perf_stream_spec(message: str):
    """Parse ``__PERF_STREAM__:chunks:delay_ms`` (both parts optional)."""
    match = re.search(r"__PERF_STREAM__(?::(\d+))?(?::(\d+))?", message)
    chunks = PERF_STREAM_DEFAULT_CHUNKS
    delay_ms = PERF_STREAM_DEFAULT_DELAY_MS
    if match:
        if match.group(1):
            chunks = int(match.group(1))
        if match.group(2):
            delay_ms = int(match.group(2))
    chunks = max(1, min(chunks, PERF_STREAM_MAX_CHUNKS))
    delay_ms = max(0, min(delay_ms, PERF_STREAM_MAX_DELAY_MS))
    return chunks, delay_ms


def _write_line(ctx: StubContext, evt: Dict[str, Any]) -> None:
    """Write + flush a single NDJSON line."""
    line = json.dumps(evt, ensure_ascii=False) + "\n"
    ctx.handler.wfile.write(line.encode("utf-8"))
    ctx.handler.wfile.flush()


def handle_perf_stream(ctx: StubContext, message: str) -> None:
    """Emit the paced perf stream for an attached chat stream."""
    chunks, delay_ms = parse_perf_stream_spec(message)
    tokens = [
        "tok{:04d}".format(i) + ("\n\n" if (i + 1) % 20 == 0 else " ") for i in range(chunks)
    ]
    full = "".join(tokens)

    ctx.handler.send_response(200)
    ctx.handler.send_header("Content-Type", "application/x-ndjson")
    ctx.handler.end_headers()

    base = {"iteration": 0, "agent_id": "stub-agent"}
    _write_line(
        ctx,
        dict(
            base,
            state="thinking",
            content=None,
            reasoning="Stub perf stream",
            tool_call=None,
            tool_result=None,
            error=None,
        ),
    )
    delay_s = delay_ms / 1000.0
    for token in tokens:
        _write_line(
            ctx,
            dict(
                base,
                state="content_delta",
                content=token,
                reasoning=None,
                tool_call=None,
                tool_result=None,
                error=None,
            ),
        )
        if delay_s > 0:
            time.sleep(delay_s)
    _write_line(
        ctx,
        dict(
            base,
            state="done",
            content=full,
            reasoning=None,
            tool_call=None,
            tool_result=None,
            error=None,
        ),
    )
