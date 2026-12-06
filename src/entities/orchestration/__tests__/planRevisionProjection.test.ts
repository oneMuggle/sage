// src/entities/orchestration/__tests__/planRevisionProjection.test.ts
//
// M3（2026-12-06）：run.plan.updated 单一投影 + 计划修订 diff 纯函数测试。
import { describe, expect, it } from 'vitest';

import type { RunEvent } from '../../../shared/api/orchEvents';
import { diffPlanRevisions, extractPlanTasks } from '../planRevisionDiff';
import { projectRunPlanUpdated } from '../planRevisionProjection';

function makeEvent(overrides: Partial<RunEvent> = {}): RunEvent {
  return {
    event_id: 'evt-plan-1',
    run_id: 'run-1',
    seq: 1,
    event_type: 'run.plan.updated',
    occurred_at: 1760000000000,
    producer: 'chat-dispatcher',
    producer_generation: 1,
    entity: { task_id: 't1' },
    payload: {},
    visibility: 'user',
    schema_version: 'run-events@1.0',
    ...overrides,
  };
}

describe('projectRunPlanUpdated', () => {
  it('returns null for non plan events', () => {
    expect(projectRunPlanUpdated(makeEvent({ event_type: 'task.started' }))).toBeNull();
  });

  it('projects revision, action and timestamp', () => {
    const projection = projectRunPlanUpdated(
      makeEvent({ payload: { revision: 3, plan_change: { action: 'update' } } }),
    );
    expect(projection).toEqual({
      runId: 'run-1',
      info: { revision: 3, action: 'update', updatedAt: 1760000000000 },
    });
  });

  it('falls back to revision 0 when payload is malformed', () => {
    const projection = projectRunPlanUpdated(makeEvent({ payload: {} }));
    expect(projection?.info.revision).toBe(0);
    expect(projection?.info.action).toBeUndefined();
  });
});

describe('extractPlanTasks', () => {
  it('returns empty list for null (no previous revision)', () => {
    expect(extractPlanTasks(null)).toEqual([]);
  });

  it('returns null for unparseable string plans', () => {
    expect(extractPlanTasks('{not json')).toBeNull();
  });

  it('keys tasks by task_id with @index fallback', () => {
    const tasks = extractPlanTasks({
      tasks: [{ task_id: 't1', goal: 'g' }, { goal: 'no id' }],
    });
    expect(tasks?.map((task) => task.key)).toEqual(['t1', '@1']);
  });
});

describe('diffPlanRevisions', () => {
  const basePlan = {
    tasks: [
      { task_id: 't1', goal: 'A', agent_id: 'coder', depends_on: ['t0'] },
      { task_id: 't2', goal: 'B', agent_id: 'researcher' },
    ],
  };

  it('treats first revision as all-added', () => {
    const diff = diffPlanRevisions(null, basePlan);
    expect(diff).toEqual({
      unparseable: false,
      added: ['t1', 't2'],
      removed: [],
      changed: [],
    });
  });

  it('detects added, removed and changed tasks', () => {
    const next = {
      tasks: [
        { task_id: 't1', goal: 'A2', agent_id: 'coder', depends_on: ['t0'] },
        { task_id: 't3', goal: 'C', agent_id: 'writer' },
      ],
    };
    const diff = diffPlanRevisions(basePlan, next);
    expect(diff.added).toEqual(['t3']);
    expect(diff.removed).toEqual(['t2']);
    expect(diff.changed).toEqual(['t1']);
  });

  it('ignores depends_on ordering changes', () => {
    const next = {
      tasks: [
        { task_id: 't1', goal: 'A', agent_id: 'coder', depends_on: ['t0'] },
        { task_id: 't2', goal: 'B', agent_id: 'researcher', depends_on: [] },
      ],
    };
    const prev = {
      tasks: [
        { task_id: 't1', goal: 'A', agent_id: 'coder', depends_on: ['t0'] },
        { task_id: 't2', goal: 'B', agent_id: 'researcher' },
      ],
    };
    expect(diffPlanRevisions(prev, next).changed).toEqual([]);
  });

  it('flags unparseable when either side is not an object', () => {
    expect(diffPlanRevisions(basePlan, 'raw').unparseable).toBe(true);
    expect(diffPlanRevisions('raw', basePlan).unparseable).toBe(true);
  });
});
