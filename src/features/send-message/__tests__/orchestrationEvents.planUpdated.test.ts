/** plan_updated 计划演进事件消费测试（编排闭环 M13）。 */
import { beforeEach, describe, expect, it } from 'vitest';

import type { AgentEvent } from '../../../shared/api/types';
import { selectSessionSlots, useChatStreamStore } from '../chatStreamStore';
import { applyOrchestrationEventToBoard } from '../orchestrationEvents';

const SID = 'sess-plan-updated';

const evt = (patch: Partial<AgentEvent>): AgentEvent =>
  ({
    state: 'task_plan',
    iteration: 0,
    session_id: SID,
    ...patch,
  }) as AgentEvent;

function slots() {
  return selectSessionSlots(useChatStreamStore.getState(), SID);
}

beforeEach(() => {
  useChatStreamStore.getState().clearStream(SID, 'nonexistent');
  useChatStreamStore.getState().setTaskBoard(SID, null);
  applyOrchestrationEventToBoard(
    evt({
      state: 'task_plan',
      run_id: 'orch-1',
      plan: [
        { task_id: 't1', agent_id: 'writer', goal: 'G1' },
        { task_id: 't2', agent_id: 'coder', goal: 'G2' },
      ],
    }),
    SID,
  );
  applyOrchestrationEventToBoard(
    evt({
      state: 'task_status',
      run_id: 'orch-1',
      task_id: 't1',
      status: 'queued',
      agent_id: 'writer',
      goal: 'G1',
      output_preview: null,
    }),
    SID,
  );
});

describe('plan_updated', () => {
  it('C5: merges verification payload from plan_updated', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'plan_updated',
        run_id: 'orch-1',
        revision: 2,
        plan_change: { action: 'verify', task_id: 't1' },
        plan: [
          { task_id: 't1', agent_id: 'writer', goal: 'G1' },
          { task_id: 't2', agent_id: 'coder', goal: 'G2' },
        ],
        verification: {
          status: 'PARTIAL',
          verdict: 'fail',
          assertion_count: 1,
          evidence: ['e1'],
        },
      }),
      SID,
    );

    expect(slots().taskBoard?.verification?.status).toBe('PARTIAL');
    expect(slots().taskBoard?.verification?.evidence).toEqual(['e1']);
  });

  it('replaces plan and marks adjusted task', () => {
    const consumed = applyOrchestrationEventToBoard(
      evt({
        state: 'plan_updated',
        run_id: 'orch-1',
        revision: 1,
        plan_change: { action: 'update', task_id: 't1', goal: 'G1-new' },
        plan: [
          { task_id: 't1', agent_id: 'writer', goal: 'G1-new' },
          { task_id: 't2', agent_id: 'coder', goal: 'G2' },
          { task_id: 't3', agent_id: 'researcher', goal: 'G3', depends_on: ['t2'] },
        ],
      }),
      SID,
    );
    expect(consumed).toBe(true);
    const board = slots().taskBoard;
    expect(board?.plan.map((p) => p.task_id)).toEqual(['t1', 't2', 't3']);
    expect(board?.plan[0].goal).toBe('G1-new');
    expect(board?.statuses.t1.adjusted).toBe(true);
  });

  it('ignores stale revision', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'plan_updated',
        run_id: 'orch-1',
        revision: 5,
        plan_change: { action: 'add', task_id: 't3' },
        plan: [],
      }),
      SID,
    );
    applyOrchestrationEventToBoard(
      evt({
        state: 'plan_updated',
        run_id: 'orch-1',
        revision: 4,
        plan_change: { action: 'add', task_id: 't4' },
        plan: [{ task_id: 't4', agent_id: 'coder', goal: 'G4' }],
      }),
      SID,
    );
    const board = slots().taskBoard;
    expect(board?.planRevision).toBe(5);
    expect(board?.plan.map((p) => p.task_id)).not.toContain('t4');
  });

  it('ignores plan_updated for a different run', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'plan_updated',
        run_id: 'orch-2',
        revision: 1,
        plan_change: { action: 'update', task_id: 't1' },
        plan: [{ task_id: 't9', agent_id: 'writer', goal: 'other' }],
      }),
      SID,
    );
    expect(slots().taskBoard?.runId).toBe('orch-1');
    expect(slots().taskBoard?.plan.map((p) => p.task_id)).toEqual(['t1', 't2']);
  });
});
