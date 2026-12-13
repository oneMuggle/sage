// src/entities/orchestration/__tests__/laneBoardStore.canonical.test.ts
//
// live-events P2: canonical task.* 事件 → lane 卡片状态投影。
import { beforeEach, describe, expect, it } from 'vitest';

import type { RunEvent, RunEventType } from '../../../shared/api/orchEvents';
import type { Lane } from '../../../shared/api/types';
import { MAX_STEPS_PER_LANE, useLaneBoardStore } from '../laneBoardStore';

function makeLane(overrides: Partial<Lane> = {}): Lane {
  return {
    lane_id: 'lane-t1',
    task_id: 'task-t1',
    agent_id: 'researcher',
    status: 'created',
    created_at: 1,
    started_at: null,
    completed_at: null,
    worktree: null,
    heartbeat: null,
    error: null,
    permission_preset: 'default',
    metadata: {},
    ...overrides,
  };
}

function makeEvent(
  eventType: RunEventType,
  taskId: string,
  overrides: Partial<RunEvent> = {},
): RunEvent {
  return {
    event_id: `evt-${eventType}-${taskId}`,
    run_id: 'orch-test',
    seq: 1,
    event_type: eventType,
    occurred_at: 1700000000000,
    producer: 'chat-dispatcher',
    producer_generation: 0,
    entity: { task_id: taskId, agent_id: 'researcher' },
    payload: {},
    visibility: 'user',
    schema_version: 'run-events@1.0',
    ...overrides,
  };
}

function seed(lanes: Lane[]): void {
  useLaneBoardStore.setState({ lanes, boardSummary: null, error: null });
}

beforeEach(() => {
  useLaneBoardStore.setState({
    lanes: [],
    boardSummary: null,
    planRevisionsByRun: {},
    stepByLane: {},
    error: null,
  });
});

describe('laneBoardStore run.plan.updated (B7)', () => {
  it('records the latest plan revision per run', () => {
    useLaneBoardStore.getState().applyCanonicalEvent(
      makeEvent('run.plan.updated', 't1', {
        payload: {
          revision: 3,
          plan_change: { action: 'update', task_id: 't1' },
        },
      }),
    );

    expect(useLaneBoardStore.getState().planRevisionsByRun['orch-test']).toMatchObject({
      revision: 3,
      action: 'update',
    });
  });

  it('keeps revisions isolated per run', () => {
    const store = useLaneBoardStore.getState();
    store.applyCanonicalEvent(makeEvent('run.plan.updated', 't1', { payload: { revision: 1 } }));
    store.applyCanonicalEvent(
      makeEvent('run.plan.updated', 't1', {
        run_id: 'run-b',
        payload: { revision: 2 },
      }),
    );

    const revisions = useLaneBoardStore.getState().planRevisionsByRun;
    expect(revisions['orch-test'].revision).toBe(1);
    expect(revisions['run-b'].revision).toBe(2);
  });
});

describe('laneBoardStore run-scoped lane ids (v30)', () => {
  it('resolves lane-<run_id>-<task_id>', () => {
    seed([
      makeLane({
        lane_id: 'lane-orch-test-t1',
        task_id: 'task-t1',
        run_id: 'orch-test',
      }),
    ]);

    useLaneBoardStore.getState().applyCanonicalEvent(makeEvent('task.started', 't1'));

    expect(useLaneBoardStore.getState().lanes[0].status).toBe('running');
  });

  it('falls back to legacy lane-<task_id>', () => {
    seed([makeLane()]); // lane-t1

    useLaneBoardStore
      .getState()
      .applyCanonicalEvent(makeEvent('task.started', 't1', { run_id: 'other-run' }));

    expect(useLaneBoardStore.getState().lanes[0].status).toBe('running');
  });

  it('does not cross-match lanes of different runs', () => {
    seed([makeLane({ lane_id: 'lane-run-a-t1', task_id: 'task-t1', run_id: 'run-a' })]);

    useLaneBoardStore
      .getState()
      .applyCanonicalEvent(makeEvent('task.started', 't1', { run_id: 'run-b' }));

    expect(useLaneBoardStore.getState().lanes[0].status).toBe('created');
  });
});

describe('laneBoardStore task.step.* (B5)', () => {
  const lane = () =>
    makeLane({
      lane_id: 'lane-orch-test-t1',
      task_id: 'task-t1',
      run_id: 'orch-test',
      status: 'running',
    });

  it('projects started → running and completed → done with duration', () => {
    seed([lane()]);
    const store = useLaneBoardStore.getState();
    const entity = { task_id: 't1', step_id: 'tool-1', step_name: 'web_search' };

    store.applyCanonicalEvent(makeEvent('task.step.started', 't1', { entity }));

    let steps = useLaneBoardStore.getState().stepByLane['lane-orch-test-t1'];
    expect(steps).toHaveLength(1);
    expect(steps[0]).toMatchObject({
      step_id: 'tool-1',
      name: 'web_search',
      status: 'running',
    });

    store.applyCanonicalEvent(
      makeEvent('task.step.completed', 't1', {
        entity,
        payload: { step_id: 'tool-1', duration_ms: 1200, preview: 'ok' },
      }),
    );

    steps = useLaneBoardStore.getState().stepByLane['lane-orch-test-t1'];
    expect(steps[0]).toMatchObject({
      status: 'done',
      duration_ms: 1200,
      preview: 'ok',
    });
  });

  it('caps the timeline per lane', () => {
    seed([lane()]);
    const store = useLaneBoardStore.getState();
    for (let i = 0; i < MAX_STEPS_PER_LANE + 3; i += 1) {
      store.applyCanonicalEvent(
        makeEvent('task.step.started', 't1', {
          entity: { task_id: 't1', step_id: `s${i}`, step_name: `step${i}` },
        }),
      );
    }

    const steps = useLaneBoardStore.getState().stepByLane['lane-orch-test-t1'];
    expect(steps).toHaveLength(MAX_STEPS_PER_LANE);
    expect(steps[steps.length - 1].step_id).toBe(`s${MAX_STEPS_PER_LANE + 2}`);
  });

  it('marks failed steps', () => {
    seed([lane()]);
    const store = useLaneBoardStore.getState();
    const entity = { task_id: 't1', step_id: 'tool-2', step_name: 'bash' };

    store.applyCanonicalEvent(makeEvent('task.step.started', 't1', { entity }));
    store.applyCanonicalEvent(
      makeEvent('task.step.failed', 't1', {
        entity,
        payload: { step_id: 'tool-2', error: 'exit 1' },
      }),
    );

    const steps = useLaneBoardStore.getState().stepByLane['lane-orch-test-t1'];
    expect(steps[0]).toMatchObject({ status: 'failed', preview: 'exit 1' });
  });
});

describe('laneBoardStore lane.* domain events + progress semantics (2026-12-08)', () => {
  const lane = () =>
    makeLane({
      lane_id: 'lane-orch-test-t1',
      task_id: 'task-t1',
      run_id: 'orch-test',
      status: 'ready',
    });

  it('projects lane.running via entity.lane_id', () => {
    seed([lane()]);
    useLaneBoardStore.getState().applyCanonicalEvent(
      makeEvent('lane.running', 't1', {
        entity: { task_id: 't1', lane_id: 'lane-orch-test-t1' },
        producer: 'lane-executor',
      }),
    );
    expect(useLaneBoardStore.getState().lanes[0].status).toBe('running');
  });

  it('lane.stalled sets health badge without changing status', () => {
    seed([lane()]);
    useLaneBoardStore.getState().applyCanonicalEvent(
      makeEvent('lane.stalled', 't1', {
        entity: { task_id: 't1', lane_id: 'lane-orch-test-t1' },
        payload: { status: 'stalled' },
      }),
    );
    let state = useLaneBoardStore.getState();
    expect(state.lanes[0].status).toBe('ready');
    expect(state.healthByLane['lane-orch-test-t1']).toMatchObject({ status: 'stalled' });

    useLaneBoardStore.getState().applyCanonicalEvent(
      makeEvent('lane.running', 't1', {
        entity: { task_id: 't1', lane_id: 'lane-orch-test-t1' },
      }),
    );
    state = useLaneBoardStore.getState();
    expect(state.healthByLane['lane-orch-test-t1']).toBeUndefined();
  });

  it('task.step.progress keeps the step running instead of marking done', () => {
    seed([lane()]);
    const entity = { task_id: 't1', step_id: 'tool-1', step_name: 'web_search' };

    useLaneBoardStore.getState().applyCanonicalEvent(
      makeEvent('task.step.progress', 't1', {
        entity,
        payload: { preview: 'partial output' },
      }),
    );

    const steps = useLaneBoardStore.getState().stepByLane['lane-orch-test-t1'];
    expect(steps).toHaveLength(1);
    expect(steps[0]).toMatchObject({ status: 'running', preview: 'partial output' });
  });

  it('maps paused/resumed/skipped task events', () => {
    seed([lane()]);
    const store = useLaneBoardStore.getState();

    store.applyCanonicalEvent(makeEvent('task.paused', 't1'));
    expect(useLaneBoardStore.getState().lanes[0].status).toBe('blocked');

    store.applyCanonicalEvent(makeEvent('task.resumed', 't1'));
    expect(useLaneBoardStore.getState().lanes[0].status).toBe('running');

    store.applyCanonicalEvent(makeEvent('task.skipped', 't1'));
    expect(useLaneBoardStore.getState().lanes[0].status).toBe('cancelled');
  });
});

describe('laneBoardStore.applyCanonicalEvent', () => {
  it('maps lifecycle events onto the matching lane card', () => {
    seed([makeLane()]);
    const store = useLaneBoardStore.getState();

    store.applyCanonicalEvent(makeEvent('task.started', 't1'));
    expect(useLaneBoardStore.getState().lanes[0].status).toBe('running');
    expect(useLaneBoardStore.getState().lanes[0].started_at).toBe(1700000000000);

    useLaneBoardStore.getState().applyCanonicalEvent(makeEvent('task.succeeded', 't1'));
    const done = useLaneBoardStore.getState().lanes[0];
    expect(done.status).toBe('succeeded');
    expect(done.completed_at).toBe(1700000000000);
  });

  it('maps failure with error payload and waiting_approval to blocked', () => {
    seed([makeLane({ lane_id: 'lane-t2', task_id: 'task-t2' })]);
    const store = useLaneBoardStore.getState();

    store.applyCanonicalEvent(
      makeEvent('task.failed', 't2', {
        payload: { error: 'boom' },
        entity: { task_id: 't2', agent_id: 'researcher' },
      }),
    );
    const failed = useLaneBoardStore.getState().lanes[0];
    expect(failed.status).toBe('failed');
    expect(failed.error).toBe('boom');

    useLaneBoardStore.getState().applyCanonicalEvent(
      makeEvent('task.waiting_approval', 't2', {
        entity: { task_id: 't2', agent_id: 'researcher' },
      }),
    );
    expect(useLaneBoardStore.getState().lanes[0].status).toBe('blocked');
  });

  it('ignores unknown lanes and non-task events (no refresh storm)', () => {
    seed([makeLane()]);
    const before = useLaneBoardStore.getState().lanes;

    useLaneBoardStore.getState().applyCanonicalEvent(makeEvent('task.started', 't9'));
    useLaneBoardStore
      .getState()
      .applyCanonicalEvent(makeEvent('run.started', 't1', { entity: {} }));
    useLaneBoardStore
      .getState()
      .applyCanonicalEvent(
        makeEvent('task.step.started', 't1', { entity: { task_id: 't1', step_id: 's1' } }),
      );
    expect(useLaneBoardStore.getState().lanes).toEqual(before);
  });

  it('maps cancellations to cancelled terminal state', () => {
    seed([makeLane({ lane_id: 'lane-t3', task_id: 'task-t3', status: 'running' })]);
    useLaneBoardStore.getState().applyCanonicalEvent(
      makeEvent('task.cancelled', 't3', {
        entity: { task_id: 't3', agent_id: 'researcher' },
      }),
    );
    expect(useLaneBoardStore.getState().lanes[0].status).toBe('cancelled');
    expect(useLaneBoardStore.getState().lanes[0].completed_at).toBe(1700000000000);
  });
});
