/**
 * NDJSON client for subscribing to orchestration run events.
 *
 * Connects to `GET /orch/runs/{runId}/events?after_seq={seq}` via Electron IPC relay
 * and yields parsed `RunEvent` objects. Supports reconnection via `after_seq` to resume
 * from the last seen sequence number.
 *
 * Transport: Uses Electron IPC relay (`orch-events-{runId}-seq-{afterSeq}`) which
 * proxies through main process with proper auth headers. Falls back to direct fetch
 * for non-Electron environments (testing/development).
 */

import type { RunEvent } from './orchEvents';
import { getWebAuthHeaders } from './webAuth';

const MAX_EVENT_LINE_BYTES = 256 * 1024;
const MAX_BUFFER_BYTES = 512 * 1024;
const EVENT_TYPES: ReadonlySet<string> = new Set([
  'task.planned',
  'task.queued',
  'task.started',
  'task.waiting_input',
  'task.waiting_approval',
  'task.retrying',
  'task.succeeded',
  'task.completed',
  'task.failed',
  'task.cancel_requested',
  'task.cancelled',
  'task.blocked',
  'task.skipped',
  'task.paused',
  'task.resumed',
  'task.progress',
  // P2-S（2026-12-16）：子代理运行中 report 汇报（子→父）
  'task.reported',
  // 2026-12-18：停滞分级守护观测事件
  'task.stalled',
  // Agent Hive P0（2026-12-26）：子代理对等消息 / 升级提问（观测型）
  'task.peer_message',
  'task.escalated',
  'task.step.created',
  'task.step.started',
  'task.step.completed',
  'task.step.failed',
  'task.step.progress',
  'task.step.output_delta',
  'task.step.waiting',
  'task.context.append_requested',
  'task.context.appended',
  'task.context.delivered',
  'task.context.acknowledged',
  'task.run_requested',
  'task.approval_requested',
  'task.approval_resolved',
  'lane.ready',
  'lane.running',
  'lane.retrying',
  'lane.succeeded',
  'lane.failed',
  'lane.stopped',
  'lane.progress',
  'lane.stalled',
  'run.created',
  'run.started',
  'run.completed',
  'run.failed',
  'run.cancelled',
  'run.paused',
  'run.plan.updated',
  'plan.drift',
  'run.queued',
  'run.resumed',
  'run.cancel_requested',
  'run.recovered',
]);

export interface OrchEventStreamOptions {
  /** Run ID to subscribe to */
  runId: string;
  /** Resume from this sequence number (exclusive) */
  afterSeq?: number;
  /** AbortSignal for cancellation */
  signal?: AbortSignal;
  /** Callback for connection errors */
  onError?: (error: Error) => void;
}

/**
 * Subscribe to a run's event stream as an async generator.
 *
 * Usage:
 * ```ts
 * const stream = subscribeOrchEvents({ runId: 'run-123', afterSeq: 42 });
 * for await (const event of stream) {
 *   // event.event_type, event.seq available for processing
 * }
 * ```
 *
 * In Electron: uses IPC relay with auth. In browser: falls back to direct fetch.
 */
export async function* subscribeOrchEvents(
  options: OrchEventStreamOptions,
): AsyncGenerator<RunEvent, void, unknown> {
  const { runId, afterSeq = 0, signal } = options;

  // Electron IPC relay path
  if (typeof window !== 'undefined' && window.electronAPI?.listen) {
    const eventName =
      afterSeq > 0 ? `orch-events-${runId}-seq-${afterSeq}` : `orch-events-${runId}`;
    const eventQueue: RunEvent[] = [];
    let resolveNext: (() => void) | null = null;
    let done = false;
    // 2026-09 修复: error 此前从未被赋值(死代码) —— 主进程 relay 失败时
    // 生成器永远 await resolveNext, 连接状态卡 connecting, 重连/gap 检测
    // 全不触发。现在监听主进程的 {eventName}-error 通道并真正终结生成器。
    let error: Error | null = null;

    const wakeup = () => {
      if (resolveNext) {
        resolveNext();
        resolveNext = null;
      }
    };

    const unsubscribe = await window.electronAPI.listen(eventName, (rawEvent: unknown) => {
      const parsed = parseOrchEventFromIpc(rawEvent);
      if (parsed) {
        eventQueue.push(parsed);
        wakeup();
      }
    });
    const unsubscribeError = await window.electronAPI
      .listen(`${eventName}-error`, (rawEvent: unknown) => {
        const msg =
          typeof rawEvent === 'object' && rawEvent !== null && 'message' in rawEvent
            ? String((rawEvent as { message?: unknown }).message)
            : String(rawEvent);
        error = new Error(msg || 'orchestration event relay failed');
        wakeup();
      })
      .catch(() => null);

    const cleanup = () => {
      done = true;
      if (resolveNext) {
        resolveNext();
        resolveNext = null;
      }
      unsubscribe?.();
      unsubscribeError?.();
    };

    signal?.addEventListener('abort', cleanup, { once: true });

    try {
      while (!done) {
        if (eventQueue.length > 0) {
          yield eventQueue.shift()!;
        } else if (error) {
          throw error;
        } else {
          await new Promise<void>((resolve) => {
            resolveNext = resolve;
          });
        }
      }
    } finally {
      cleanup();
    }
    return;
  }

  // Fallback: direct fetch (for testing outside Electron)
  yield* subscribeOrchEventsDirect(options);
}

/**
 * A2（2026-12-05）：SSE 订阅 —— Web/远程客户端消费 M11 端点
 * `GET /api/v1/orchestration/runs/{run_id}/events?after_seq=`。
 *
 * 桌面端继续走 IPC NDJSON（`subscribeOrchEvents`），本函数仅作为非 Electron
 * 环境的传输实现；帧格式 `id:/event:/data:` + 空行分帧。
 */
export async function* subscribeOrchEventsSSE(
  options: OrchEventStreamOptions & { baseUrl?: string },
): AsyncGenerator<RunEvent, void, unknown> {
  const { runId, afterSeq = 0, baseUrl = '', signal, onError } = options;
  const url = `${baseUrl}/api/v1/orchestration/runs/${encodeURIComponent(runId)}/events?after_seq=${afterSeq}`;

  let response: Response;
  try {
    response = await fetch(url, {
      method: 'GET',
      headers: { Accept: 'text/event-stream', ...getWebAuthHeaders() },
      signal,
    });
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') return;
    const error = err instanceof Error ? err : new Error(String(err));
    onError?.(error);
    throw error;
  }

  if (!response.ok) {
    const error = new Error(
      `Failed to subscribe to orch SSE: ${response.status} ${response.statusText}`,
    );
    onError?.(error);
    throw error;
  }
  if (!response.body) {
    const error = new Error('Response body is null');
    onError?.(error);
    throw error;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        // 流结束前最后一帧可能缺尾随空行
        if (buffer.trim()) {
          const parsed = parseOrchSseFrame(buffer);
          if (parsed?.error) throw new Error(parsed.error);
          if (parsed?.event) yield parsed.event;
        }
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      if (new TextEncoder().encode(buffer).byteLength > MAX_BUFFER_BYTES) {
        throw new Error('Orchestration SSE buffer exceeded limit');
      }
      let boundary = buffer.indexOf('\n\n');
      while (boundary !== -1) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const parsed = parseOrchSseFrame(frame);
        if (parsed?.error) throw new Error(parsed.error);
        if (parsed?.event) yield parsed.event;
        boundary = buffer.indexOf('\n\n');
      }
    }
  } finally {
    reader.releaseLock();
  }
}

/** 解析单个 SSE 帧；`event: error` 帧返回 error（由调用方抛出）。 */
export function parseOrchSseFrame(frame: string): { event?: RunEvent; error?: string } | null {
  let eventName = '';
  const dataLines: string[] = [];
  for (const rawLine of frame.split('\n')) {
    const line = rawLine.replace(/\r$/, '');
    if (!line || line.startsWith(':')) continue;
    if (line.startsWith('event:')) {
      eventName = line.slice('event:'.length).trim();
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice('data:'.length).replace(/^ /, ''));
    }
  }
  if (dataLines.length === 0) return null;
  const data = dataLines.join('\n');
  if (eventName === 'error') {
    try {
      const parsed = JSON.parse(data) as { error?: unknown };
      return { error: String(parsed.error ?? 'sse_error') };
    } catch {
      return { error: 'sse_error' };
    }
  }
  const event = parseOrchEventLine(data);
  return event ? { event } : null;
}

/**
 * A2（2026-12-05）：统一事件订阅入口。
 *
 * - Electron：IPC NDJSON relay（既有行为，避免双通道重复消费）；
 * - 其它环境：优先 SSE；**首个事件前**失败则回退 direct NDJSON（同 after_seq）。
 *   已产出事件后失败直接上抛，避免重放造成重复。
 */
export async function* subscribeRunEvents(
  options: OrchEventStreamOptions,
): AsyncGenerator<RunEvent, void, unknown> {
  if (typeof window !== 'undefined' && window.electronAPI?.listen) {
    yield* subscribeOrchEvents(options);
    return;
  }

  let yieldedAny = false;
  try {
    for await (const event of subscribeOrchEventsSSE({
      ...options,
      // SSE 尝试失败不先报错 —— 回退 NDJSON 由后者统一上报。
      onError: undefined,
    })) {
      yieldedAny = true;
      yield event;
    }
    return;
  } catch (err) {
    if (options.signal?.aborted) return;
    if (yieldedAny) {
      options.onError?.(err instanceof Error ? err : new Error(String(err)));
      return;
    }
  }
  yield* subscribeOrchEventsDirect(options);
}

/**
 * Direct fetch fallback (non-Electron environments).
 * NOT for production use — bypasses auth. Use only for testing.
 */
async function* subscribeOrchEventsDirect(
  options: OrchEventStreamOptions & { baseUrl?: string },
): AsyncGenerator<RunEvent, void, unknown> {
  const { runId, afterSeq = 0, baseUrl = '', signal, onError } = options;
  const url = `${baseUrl}/api/v1/orch/runs/${encodeURIComponent(runId)}/events?after_seq=${afterSeq}`;

  let response: Response;
  try {
    response = await fetch(url, {
      method: 'GET',
      headers: { Accept: 'application/x-ndjson', ...getWebAuthHeaders() },
      signal,
    });
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') {
      return;
    }
    const error = err instanceof Error ? err : new Error(String(err));
    onError?.(error);
    throw error;
  }

  if (!response.ok) {
    const error = new Error(
      `Failed to subscribe to orch events: ${response.status} ${response.statusText}`,
    );
    onError?.(error);
    throw error;
  }

  if (!response.body) {
    const error = new Error('Response body is null');
    onError?.(error);
    throw error;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        // Process any remaining buffer
        if (buffer.trim()) {
          if (new TextEncoder().encode(buffer).byteLength > MAX_EVENT_LINE_BYTES) {
            throw new Error('Orchestration event line exceeded limit');
          }
          const event = parseOrchEventLine(buffer);
          if (event) yield event;
        }
        break;
      }

      buffer += decoder.decode(value, { stream: true });
      if (new TextEncoder().encode(buffer).byteLength > MAX_BUFFER_BYTES) {
        throw new Error('Orchestration event stream buffer exceeded limit');
      }
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';

      for (const line of lines) {
        if (new TextEncoder().encode(line).byteLength > MAX_EVENT_LINE_BYTES) {
          throw new Error('Orchestration event line exceeded limit');
        }
        const event = parseOrchEventLine(line);
        if (event) yield event;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

/**
 * Parse a single NDJSON line into a RunEvent.
 * Exported for testing.
 */
export function parseOrchEventLine(line: string): RunEvent | null {
  const trimmed = line.trim();
  if (!trimmed || trimmed.length > MAX_EVENT_LINE_BYTES) return null;
  try {
    const value: unknown = JSON.parse(trimmed);
    if (!isRunEventEnvelope(value)) return null;
    return value;
  } catch {
    return null;
  }
}

/**
 * Parse an event received via Electron IPC into a RunEvent.
 * IPC events are already parsed JSON objects (not NDJSON strings).
 */
export function parseOrchEventFromIpc(rawEvent: unknown): RunEvent | null {
  if (!isRunEventEnvelope(rawEvent)) return null;
  return rawEvent;
}

function isRunEventEnvelope(value: unknown): value is RunEvent {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  const event = value as Record<string, unknown>;
  return (
    isBoundedString(event.event_id, 256) &&
    isBoundedString(event.run_id, 256) &&
    isNonNegativeInteger(event.seq) &&
    typeof event.event_type === 'string' &&
    EVENT_TYPES.has(event.event_type) &&
    isNonNegativeInteger(event.occurred_at) &&
    isBoundedString(event.producer, 256) &&
    isNonNegativeInteger(event.producer_generation) &&
    isEntity(event.entity) &&
    isRecord(event.payload) &&
    (event.visibility === 'user' || event.visibility === 'internal') &&
    isBoundedString(event.schema_version, 64)
  );
}

function isEntity(value: unknown): boolean {
  if (!isRecord(value)) return false;
  return Object.values(value).every((item) => item === undefined || isBoundedString(item, 256));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isBoundedString(value: unknown, maxLength: number): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= maxLength;
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

export function auditOrchEventStreamGovernance(
  state: {
    reconnectDelayMs?: number;
    maxReconnectAttempts?: number;
    supportsIpcFallback?: boolean;
  } = {},
): {
  module: 'src/shared/api/orchEventStream.ts';
  phase: 'P145';
  reconnectDelayMs: number;
  maxReconnectAttempts: number;
  supportsIpcFallback: boolean;
  healthy: boolean;
} {
  const reconnectDelayMs =
    typeof state.reconnectDelayMs === 'number' && Number.isFinite(state.reconnectDelayMs)
      ? Math.max(100, Math.trunc(state.reconnectDelayMs))
      : 1000;
  const maxReconnectAttempts =
    typeof state.maxReconnectAttempts === 'number' && Number.isFinite(state.maxReconnectAttempts)
      ? Math.max(0, Math.trunc(state.maxReconnectAttempts))
      : 5;
  const supportsIpcFallback = state.supportsIpcFallback !== false;
  return {
    module: 'src/shared/api/orchEventStream.ts',
    phase: 'P145',
    reconnectDelayMs,
    maxReconnectAttempts,
    supportsIpcFallback,
    healthy: reconnectDelayMs >= 100 && maxReconnectAttempts >= 1 && supportsIpcFallback,
  };
}
