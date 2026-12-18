import { beforeEach, describe, expect, it } from 'vitest';

import type { RunEvent, RunSnapshot } from '../../../shared/api/orchEvents';
import {
  buildRunControlStoreAuditJson,
  buildRunControlStoreAuditSnapshot,
  useRunControlStore,
} from '../runControlStore';

function event(overrides: Partial<RunEvent> = {}): RunEvent {
  return {
    event_id: `evt-${overrides.seq ?? 1}`,
    run_id: 'run-1',
    seq: 1,
    event_type: 'task.started',
    occurred_at: 1760000000000,
    producer: 'test',
    producer_generation: 1,
    entity: { task_id: 'task-1', agent_id: 'agent-1' },
    payload: {},
    visibility: 'user',
    schema_version: 'run-events@1.0',
    ...overrides,
  };
}

describe('useRunControlStore', () => {
  beforeEach(() => {
    useRunControlStore.getState().resetAll();
  });

  it('routes events to a run and updates task status', () => {
    useRunControlStore.getState().applyEvent(event());

    const run = useRunControlStore.getState().runs.get('run-1');
    expect(run?.tasks[0].status).toBe('running');
    expect(run?.last_event_seq).toBe(1);
    expect(useRunControlStore.getState().eventsByRunId.get('run-1')).toHaveLength(1);
  });

  it('maps paused/resumed/skipped task events (2026-12-08)', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(event({ seq: 1, event_id: 'e1' }));
    store.applyEvent(event({ seq: 2, event_id: 'e2', event_type: 'task.paused' }));
    expect(useRunControlStore.getState().runs.get('run-1')?.tasks[0].status).toBe('paused');

    store.applyEvent(event({ seq: 3, event_id: 'e3', event_type: 'task.resumed' }));
    expect(useRunControlStore.getState().runs.get('run-1')?.tasks[0].status).toBe('running');

    store.applyEvent(event({ seq: 4, event_id: 'e4', event_type: 'task.skipped' }));
    expect(useRunControlStore.getState().runs.get('run-1')?.tasks[0].status).toBe('skipped');
  });

  it('applies run.resumed back to running', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(event({ seq: 1, event_id: 'e1', event_type: 'run.paused' }));
    expect(useRunControlStore.getState().runs.get('run-1')?.status).toBe('paused');

    store.applyEvent(event({ seq: 2, event_id: 'e2', event_type: 'run.resumed' }));
    expect(useRunControlStore.getState().runs.get('run-1')?.status).toBe('running');
  });

  it('carries blocked_by/label payload into the task summary (2026-12-08)', () => {
    useRunControlStore.getState().applyEvent(
      event({
        payload: { blocked_by: ['t0'], label: 'research topic' },
      }),
    );
    const task = useRunControlStore.getState().runs.get('run-1')?.tasks[0];
    expect(task?.blocked_by).toEqual(['t0']);
    expect(task?.label).toBe('research topic');
  });

  it('carries wait_reason and clears it after resume (P1-3)', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(
      event({
        seq: 1,
        event_id: 'w1',
        event_type: 'task.waiting_approval',
        payload: { wait_reason: 'approval', reason: 'awaiting_subagent_approval' },
      }),
    );
    expect(useRunControlStore.getState().runs.get('run-1')?.tasks[0].wait_reason).toBe('approval');

    store.applyEvent(event({ seq: 2, event_id: 'w2', event_type: 'task.started' }));
    expect(useRunControlStore.getState().runs.get('run-1')?.tasks[0].wait_reason).toBeNull();
  });

  it('keeps wait_reason across step events (P1-3)', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(
      event({
        seq: 1,
        event_id: 's0',
        event_type: 'task.waiting_input',
        payload: { wait_reason: 'questionnaire' },
      }),
    );
    store.applyEvent(
      event({
        seq: 2,
        event_id: 's1',
        event_type: 'task.step.started',
        entity: { task_id: 'task-1', step_id: 'step-a' },
      }),
    );
    expect(useRunControlStore.getState().runs.get('run-1')?.tasks[0].wait_reason).toBe(
      'questionnaire',
    );
  });

  it('task.reported 是观测事件：不清 wait_reason、不改任务状态 (P2-S)', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(
      event({
        seq: 1,
        event_id: 'r0',
        event_type: 'task.waiting_input',
        payload: { wait_reason: 'questionnaire' },
      }),
    );
    store.applyEvent(
      event({
        seq: 2,
        event_id: 'r1',
        event_type: 'task.reported',
        payload: { summary: '已定位根因', status: 'partial' },
      }),
    );
    const task = useRunControlStore.getState().runs.get('run-1')?.tasks[0];
    expect(task?.wait_reason).toBe('questionnaire');
    expect(task?.status).toBe('waiting_input');
  });

  it('task.reported 未知任务不造幽灵任务 (P2-S)', () => {
    useRunControlStore.getState().applyEvent(
      event({
        seq: 1,
        event_id: 'g1',
        event_type: 'task.reported',
        entity: { task_id: 'ghost' },
        payload: { summary: '早到的汇报' },
      }),
    );
    const run = useRunControlStore.getState().runs.get('run-1');
    expect(run?.tasks).toHaveLength(0);
    expect(run?.last_event_seq).toBe(1);
  });

  it('task.stalled 是观测事件：不清 wait_reason、不改任务状态 (2026-12-18)', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(
      event({
        seq: 1,
        event_id: 'st0',
        event_type: 'task.waiting_input',
        payload: { wait_reason: 'questionnaire' },
      }),
    );
    store.applyEvent(
      event({
        seq: 2,
        event_id: 'st1',
        event_type: 'task.stalled',
        payload: { tier: 'idle', quiet_s: 455, threshold_s: 450, ordinal: 1 },
      }),
    );
    const task = useRunControlStore.getState().runs.get('run-1')?.tasks[0];
    expect(task?.wait_reason).toBe('questionnaire');
    expect(task?.status).toBe('waiting_input');
  });

  it('task.stalled 未知任务不造幽灵任务 (2026-12-18)', () => {
    useRunControlStore.getState().applyEvent(
      event({
        seq: 1,
        event_id: 'stg1',
        event_type: 'task.stalled',
        entity: { task_id: 'ghost-stall' },
        payload: { tier: 'idle', quiet_s: 455, threshold_s: 450, ordinal: 1 },
      }),
    );
    const run = useRunControlStore.getState().runs.get('run-1');
    expect(run?.tasks).toHaveLength(0);
    expect(run?.last_event_seq).toBe(1);
  });

  it('lane 域事件只推进 seq，不造幽灵任务（2026-12-07）', () => {
    useRunControlStore.getState().applyEvent(
      event({
        event_type: 'lane.ready',
        entity: { task_id: 't1', lane_id: 'lane-1', agent_id: 'agent-1' },
      }),
    );

    const run = useRunControlStore.getState().runs.get('run-1');
    expect(run?.tasks).toHaveLength(0);
    expect(run?.last_event_seq).toBe(1);
  });

  it('deduplicates by event id and ignores sequence regressions', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(event({ seq: 2, event_id: 'evt-2' }));
    store.applyEvent(event({ seq: 2, event_id: 'evt-2', event_type: 'task.failed' }));
    store.applyEvent(event({ seq: 1, event_id: 'evt-1', event_type: 'task.failed' }));

    const state = useRunControlStore.getState();
    expect(state.lastSeqByRunId.get('run-1')).toBe(2);
    expect(state.eventsByRunId.get('run-1')).toHaveLength(1);
    expect(state.runs.get('run-1')?.tasks[0].status).toBe('running');
  });

  it('marks a sequence gap for resync', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(event({ seq: 1, event_id: 'evt-1' }));
    store.applyEvent(event({ seq: 3, event_id: 'evt-3' }));
    store.markGapDetected('run-1', 2, 3);

    expect(useRunControlStore.getState().resyncRequiredRunIds.has('run-1')).toBe(true);
  });

  it('uses snapshot seq and clears the resync marker', () => {
    const store = useRunControlStore.getState();
    store.markGapDetected('run-1', 2, 4);
    const snapshot: RunSnapshot = {
      run_id: 'run-1',
      status: 'running',
      summary: { running: 1 },
      last_event_seq: 4,
      updated_at: 1760000004000,
      tasks: [],
    };

    store.setRunSnapshot(snapshot);

    const state = useRunControlStore.getState();
    expect(state.lastSeqByRunId.get('run-1')).toBe(4);
    expect(state.resyncRequiredRunIds.has('run-1')).toBe(false);
  });

  it('derives run status as failed when any terminal task failed', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(event({ seq: 1, event_id: 'evt-1', event_type: 'task.succeeded' }));
    store.applyEvent(event({ seq: 2, event_id: 'evt-2', event_type: 'task.failed' }));

    const run = useRunControlStore.getState().runs.get('run-1');
    expect(run?.status).toBe('failed');
  });

  it('derives run status as cancelled when no failed but some cancelled', () => {
    const store = useRunControlStore.getState();
    store.applyEvent(event({ seq: 1, event_id: 'evt-1', event_type: 'task.succeeded' }));
    store.applyEvent(event({ seq: 2, event_id: 'evt-2', event_type: 'task.cancelled' }));

    const run = useRunControlStore.getState().runs.get('run-1');
    expect(run?.status).toBe('cancelled');
  });

  it('prefers run-level events over task-derived status', () => {
    const store = useRunControlStore.getState();
    // All tasks succeed
    store.applyEvent(event({ seq: 1, event_id: 'evt-1', event_type: 'task.succeeded' }));
    // But backend emits run.failed explicitly
    store.applyEvent(event({ seq: 2, event_id: 'evt-2', event_type: 'run.failed' }));

    const run = useRunControlStore.getState().runs.get('run-1');
    expect(run?.status).toBe('failed');
  });
});

// ============================================================================
// RD19 (round35): selectTask meta 传递（Drawer 消耗/时长统计的数据源）
// ============================================================================

describe('runControlStore — selectTask meta (RD19)', () => {
  it('meta 随 selectTask 写入，selectTask(null,null) 清空', () => {
    const store = useRunControlStore.getState();
    store.selectTask('run-1', 't1', { used_tokens: 4200, duration_ms: 2500 });
    let s = useRunControlStore.getState();
    expect(s.selectedTaskMeta).toEqual({ used_tokens: 4200, duration_ms: 2500 });

    store.selectTask('run-1', 't2');
    s = useRunControlStore.getState();
    expect(s.selectedTaskMeta).toBeNull();

    store.selectTask(null, null);
    s = useRunControlStore.getState();
    expect(s.selectedTaskMeta).toBeNull();
  });

  it('exports runControlStore audit snapshot and JSON helpers', () => {
    expect(buildRunControlStoreAuditSnapshot()).toBe(
      'runs:0|resync:0|conn:disconnected|run:none|task:none|errs:0',
    );
    expect(
      buildRunControlStoreAuditSnapshot({
        runCount: 3,
        resyncCount: 1,
        connectionStatus: 'connected',
        selectedRunId: 'run-1',
        selectedTaskId: 'task-2',
        errorCount: 2,
      }),
    ).toBe('runs:3|resync:1|conn:connected|run:run-1|task:task-2|errs:2');

    const parsed = JSON.parse(
      buildRunControlStoreAuditJson({
        runCount: 1,
        connectionStatus: 'connecting',
        selectedRunId: 'run-9',
      }),
    );
    expect(parsed).toEqual({
      runCount: 1,
      resyncCount: 0,
      connectionStatus: 'connecting',
      selectedRunId: 'run-9',
      selectedTaskId: 'none',
      errorCount: 0,
      snapshot: 'runs:1|resync:0|conn:connecting|run:run-9|task:none|errs:0',
    });
  });
});

describe('useRunControlStore — plan revisions (M3)', () => {
  beforeEach(() => {
    useRunControlStore.getState().resetAll();
  });

  it('projects run.plan.updated into planRevisionsByRun', () => {
    useRunControlStore.getState().applyEvent(
      event({
        event_type: 'run.plan.updated',
        payload: { revision: 2, plan_change: { action: 'update' } },
      }),
    );

    expect(useRunControlStore.getState().planRevisionsByRun['run-1']).toEqual({
      revision: 2,
      action: 'update',
      updatedAt: 1760000000000,
    });
  });

  it('clears plan revisions on resetAll', () => {
    useRunControlStore
      .getState()
      .applyEvent(event({ event_type: 'run.plan.updated', payload: { revision: 1 } }));
    useRunControlStore.getState().resetAll();

    expect(useRunControlStore.getState().planRevisionsByRun).toEqual({});
  });
});
