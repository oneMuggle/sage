// src/entities/orchestration/__tests__/runControlStore.outputDelta.test.ts
// P2-Q: task.step.output_delta → 实时输出缓冲（liveOutputByRunId）。
import { beforeEach, describe, expect, it } from 'vitest';

import type { RunEvent } from '../../../shared/api/orchEvents';
import {
  MAX_LIVE_OUTPUT_CHARS,
  MAX_LIVE_OUTPUT_CHUNKS,
  projectOutputDeltaEvent,
  useRunControlStore,
} from '../runControlStore';

function event(overrides: Partial<RunEvent> = {}): RunEvent {
  return {
    event_id: `evt-${overrides.seq ?? 1}`,
    run_id: 'run-1',
    seq: 1,
    event_type: 'task.step.output_delta',
    occurred_at: 1760000000000,
    producer: 'subagent-runner',
    producer_generation: 1,
    entity: { task_id: 't1', agent_id: 'agent-1' },
    payload: {},
    visibility: 'user',
    schema_version: 'run-events@1.0',
    ...overrides,
  };
}

function outputDelta(
  seq: number,
  payload: Record<string, unknown>,
  entity: RunEvent['entity'] = { task_id: 't1', agent_id: 'agent-1' },
): RunEvent {
  return event({ seq, event_id: `evt-${seq}`, entity, payload });
}

const liveFor = (taskId = 't1') =>
  useRunControlStore.getState().liveOutputByRunId.get('run-1')?.get(taskId);

describe('runControlStore — task.step.output_delta (P2-Q)', () => {
  beforeEach(() => {
    useRunControlStore.getState().resetAll();
  });

  it('accumulates live output chunks per run/task and keeps them out of timeline history', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(outputDelta(1, { stream: 'reasoning', delta: '想', iteration: 0 }));
    store.applyEvent(outputDelta(2, { stream: 'content', delta: '你好', iteration: 0 }));

    expect(liveFor()).toEqual([
      { seq: 1, stream: 'reasoning', delta: '想' },
      { seq: 2, stream: 'content', delta: '你好' },
    ]);
    // 不进时间线历史（防事件洪泛挤掉状态事件），但 seq 记录照常推进
    expect(useRunControlStore.getState().eventsByRunId.get('run-1')).toEqual([]);
    expect(useRunControlStore.getState().lastSeqByRunId.get('run-1')).toBe(2);
  });

  it('drops malformed payloads (unknown stream / missing delta / no task_id)', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(outputDelta(1, { stream: 'content', delta: 'x' }));
    store.applyEvent(outputDelta(2, { stream: 'weird', delta: 'bad' })); // 未知流丢弃
    store.applyEvent(outputDelta(3, { delta: 'no-stream' })); // 缺 stream 丢弃
    store.applyEvent(outputDelta(4, { stream: 'content', delta: '' }));
    store.applyEvent(outputDelta(5, { stream: 'content' }));
    store.applyEvent(outputDelta(6, { stream: 'content', delta: 'ok' }, {})); // 无 task_id

    expect(liveFor()).toEqual([{ seq: 1, stream: 'content', delta: 'x' }]);
  });

  it('prunes finalized live chunks when a boundary (non-output) task event arrives', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(outputDelta(1, { stream: 'content', delta: '段一' }));
    store.applyEvent(outputDelta(2, { stream: 'content', delta: '续' }));
    expect(liveFor()).toHaveLength(2);

    // 边界事件（sink 在其前已 flush 输出段）→ 裁剪 seq < 3 的实时块
    store.applyEvent(
      event({
        seq: 3,
        event_id: 'evt-3',
        event_type: 'task.step.started',
        entity: { task_id: 't1', agent_id: 'agent-1', step_id: 'tool-c1' },
        payload: { step_id: 'tool-c1', step_name: 'read_file' },
      }),
    );
    expect(liveFor()).toBeUndefined();

    // 新一段实时输出（seq > 边界）重新可见
    store.applyEvent(outputDelta(4, { stream: 'content', delta: '段二' }));
    expect(liveFor()).toEqual([{ seq: 4, stream: 'content', delta: '段二' }]);
  });

  it('boundary of another task does not prune this task, terminal event prunes all', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(outputDelta(1, { stream: 'content', delta: 't1 输出' }));
    store.applyEvent(
      event({
        seq: 2,
        event_id: 'evt-2',
        event_type: 'task.step.started',
        entity: { task_id: 't2', agent_id: 'agent-2', step_id: 'tool-x' },
        payload: { step_id: 'tool-x', step_name: 'bash' },
      }),
    );
    expect(liveFor('t1')).toHaveLength(1);

    store.applyEvent(
      event({
        seq: 3,
        event_id: 'evt-3',
        event_type: 'task.succeeded',
        entity: { task_id: 't1', agent_id: 'agent-1' },
      }),
    );
    expect(liveFor('t1')).toBeUndefined();
    expect(useRunControlStore.getState().liveOutputByRunId.get('run-1')).toBeUndefined();
  });

  it('non-boundary task events (paused / plan update / lane.stalled) do not prune in-flight chunks', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(outputDelta(1, { stream: 'content', delta: '在飞' }));
    for (const [seq, eventType] of [
      [2, 'task.paused'],
      [3, 'run.plan.updated'],
      [4, 'lane.stalled'],
    ] as const) {
      store.applyEvent(
        event({
          seq,
          event_id: `evt-${seq}`,
          event_type: eventType,
          entity: { task_id: 't1', agent_id: 'agent-1' },
        }),
      );
    }
    expect(liveFor()).toEqual([{ seq: 1, stream: 'content', delta: '在飞' }]);
  });

  it('setRunSnapshot keeps chunks newer than the snapshot watermark (lagging snapshot)', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(outputDelta(5, { stream: 'content', delta: '在飞' }, { task_id: 't-new' }));
    store.setRunSnapshot({
      run_id: 'run-1',
      status: 'running',
      summary: {},
      last_event_seq: 1, // 快照滞后于 seq 5 的实时块
      updated_at: 1,
      tasks: [],
    });
    expect(liveFor('t-new')).toEqual([{ seq: 5, stream: 'content', delta: '在飞' }]);
  });

  it('reuses the eventsByRunId map reference for output_delta events', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(event({ seq: 1, event_id: 'evt-1', event_type: 'task.started' }));
    const mapBefore = useRunControlStore.getState().eventsByRunId;
    store.applyEvent(outputDelta(2, { stream: 'content', delta: 'x' }));
    expect(useRunControlStore.getState().eventsByRunId).toBe(mapBefore);
  });

  it('setRunSnapshot prunes live buffers for tasks missing from the snapshot', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(outputDelta(1, { stream: 'content', delta: 'keep' }, { task_id: 't1' }));
    store.applyEvent(outputDelta(2, { stream: 'content', delta: 'gone' }, { task_id: 't-ghost' }));
    store.setRunSnapshot({
      run_id: 'run-1',
      status: 'running',
      summary: {},
      last_event_seq: 2,
      updated_at: 1,
      tasks: [
        {
          task_id: 't1',
          agent_id: 'agent-1',
          status: 'running',
          current_step_id: null,
          output_preview: null,
          error: null,
        },
      ],
    });
    expect(liveFor('t1')).toHaveLength(1);
    expect(liveFor('t-ghost')).toBeUndefined();
  });

  it('trims live output buffer to bounded tail (chunks)', () => {
    const store = useRunControlStore.getState();
    for (let i = 1; i <= MAX_LIVE_OUTPUT_CHUNKS + 5; i += 1) {
      store.applyEvent(outputDelta(i, { stream: 'content', delta: `d${i}` }));
    }
    const live = liveFor() ?? [];
    expect(live).toHaveLength(MAX_LIVE_OUTPUT_CHUNKS);
    expect(live[0].seq).toBe(6);
    expect(live[live.length - 1].seq).toBe(MAX_LIVE_OUTPUT_CHUNKS + 5);
  });

  it('trims live output buffer to bounded tail (total chars)', () => {
    const store = useRunControlStore.getState();
    const big = 'x'.repeat(10_000);
    for (let i = 1; i <= 4; i += 1) {
      store.applyEvent(outputDelta(i, { stream: 'content', delta: big }));
    }
    const live = liveFor() ?? [];
    const totalChars = live.reduce((n, c) => n + c.delta.length, 0);
    expect(totalChars).toBeLessThanOrEqual(MAX_LIVE_OUTPUT_CHARS);
    expect(live.length).toBe(3);
    expect(live[0].seq).toBe(2);
  });

  it('slices a single oversized chunk to the tail budget', () => {
    const store = useRunControlStore.getState();
    const huge = `${'a'.repeat(MAX_LIVE_OUTPUT_CHARS)}${'b'.repeat(100)}`;
    store.applyEvent(outputDelta(1, { stream: 'content', delta: huge }));
    const live = liveFor() ?? [];
    expect(live).toHaveLength(1);
    expect(live[0].delta).toHaveLength(MAX_LIVE_OUTPUT_CHARS);
    expect(live[0].delta.endsWith('b'.repeat(100))).toBe(true);
  });

  it('projectOutputDeltaEvent ignores non-output events and malformed payloads', () => {
    expect(projectOutputDeltaEvent(event({ event_type: 'task.started' }))).toBeNull();
    expect(projectOutputDeltaEvent(outputDelta(1, { stream: 'content', delta: '' }))).toBeNull();
    const ok = projectOutputDeltaEvent(
      outputDelta(7, { stream: 'reasoning', delta: '想', iteration: 1 }),
    );
    expect(ok).toEqual({
      runId: 'run-1',
      taskId: 't1',
      chunk: { seq: 7, stream: 'reasoning', delta: '想' },
    });
  });

  it('resetAll clears live output buffers', () => {
    useRunControlStore.getState().applyEvent(outputDelta(1, { stream: 'content', delta: 'x' }));
    useRunControlStore.getState().resetAll();
    expect(useRunControlStore.getState().liveOutputByRunId.size).toBe(0);
  });
});
