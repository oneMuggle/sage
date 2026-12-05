/**
 * A2（2026-12-05）：SSE 事件订阅 + 统一入口测试。
 *
 * 覆盖：SSE 帧解析（含跨 chunk 分帧与 error 帧）、非 Electron 走 SSE、
 * 首事件前失败回退 NDJSON。
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  parseOrchSseFrame,
  subscribeOrchEventsSSE,
  subscribeRunEvents,
} from '../orchEventStream';
import type { RunEvent } from '../orchEvents';

function makeEvent(seq: number): RunEvent {
  return {
    event_id: `evt-${seq}`,
    run_id: 'r1',
    seq,
    event_type: 'task.started',
    occurred_at: 1000 + seq,
    producer: 'test',
    producer_generation: 0,
    entity: { task_id: 't1' },
    payload: {},
    visibility: 'user',
    schema_version: 'run-events@1.0',
  };
}

function sseBody(events: RunEvent[]): string {
  return events
    .map(
      (event) =>
        `id: ${event.seq}\nevent: ${event.event_type}\ndata: ${JSON.stringify(event)}\n\n`,
    )
    .join('');
}

function streamResponse(chunks: string[], status = 200): Response {
  return new Response(
    new ReadableStream({
      start(controller) {
        const encoder = new TextEncoder();
        for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
        controller.close();
      },
    }),
    { status, headers: { 'Content-Type': 'text/event-stream' } },
  );
}

async function collect(gen: AsyncGenerator<RunEvent>): Promise<RunEvent[]> {
  const out: RunEvent[] = [];
  for await (const event of gen) out.push(event);
  return out;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('parseOrchSseFrame', () => {
  it('parses data frames and error frames', () => {
    const event = makeEvent(1);
    expect(
      parseOrchSseFrame(`event: task.started\ndata: ${JSON.stringify(event)}`),
    ).toEqual({ event });
    expect(
      parseOrchSseFrame('event: error\ndata: {"error":"not_initialized"}'),
    ).toEqual({ error: 'not_initialized' });
  });
});

describe('subscribeOrchEventsSSE', () => {
  it('parses frames split across chunks', async () => {
    const events = [makeEvent(1), makeEvent(2)];
    const body = sseBody(events);
    const cut = Math.floor(body.length / 2);
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(streamResponse([body.slice(0, cut), body.slice(cut)])),
    );

    const received = await collect(subscribeOrchEventsSSE({ runId: 'r1' }));

    expect(received).toEqual(events);
  });

  it('throws on error frame', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(
          streamResponse(['event: error\ndata: {"error":"not_initialized"}\n\n']),
        ),
    );

    await expect(
      collect(subscribeOrchEventsSSE({ runId: 'r1' })),
    ).rejects.toThrow('not_initialized');
  });
});

describe('subscribeRunEvents', () => {
  it('uses the SSE endpoint outside Electron', async () => {
    const event = makeEvent(1);
    const fetchMock = vi
      .fn()
      .mockResolvedValue(streamResponse([sseBody([event])]));
    vi.stubGlobal('fetch', fetchMock);

    const received = await collect(subscribeRunEvents({ runId: 'r1', afterSeq: 3 }));

    expect(received).toEqual([event]);
    expect(String(fetchMock.mock.calls[0][0])).toContain(
      '/api/v1/orchestration/runs/r1/events?after_seq=3',
    );
  });

  it('falls back to NDJSON when SSE fails before the first event', async () => {
    const event = makeEvent(1);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response('boom', { status: 500, statusText: 'boom' }))
      .mockResolvedValueOnce(streamResponse([`${JSON.stringify(event)}\n`]));
    vi.stubGlobal('fetch', fetchMock);

    const received = await collect(subscribeRunEvents({ runId: 'r1', afterSeq: 2 }));

    expect(received).toEqual([event]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[1][0])).toContain(
      '/api/v1/orch/runs/r1/events?after_seq=2',
    );
  });
});
