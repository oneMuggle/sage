import { describe, expect, it } from 'vitest';

import type { PendingPermissionRequest } from '../../../entities/permission/permissionState';
import type { PendingUserQuestion } from '../../../entities/question/questionState';
import {
  DEFAULT_APPROVAL_TIMEOUT_S,
  DEFAULT_QUESTION_TIMEOUT_S,
  collectPendingInteractions,
  formatInteractionCountdown,
  interactionRemainingMs,
  interactionsFromPermissions,
  interactionsFromQuestions,
  interactionsFromStepConfirms,
  pendingInteractionCounts,
  pendingInteractionKindLabelKey,
  pendingInteractionWaitReason,
  resolveAutoResolveAtMs,
  type PendingInteraction,
} from '../pendingInteractionRegistry';

function makePermission(
  overrides: Partial<PendingPermissionRequest> = {},
): PendingPermissionRequest {
  return {
    request_id: 'perm-1',
    tool_name: 'bash',
    args_summary: '{"command":"rm -rf build"}',
    risk: 'destructive',
    message: '危险命令需要审批',
    created_at: 1700000000,
    session_id: 'sess-A',
    ...overrides,
  };
}

function makeQuestion(overrides: Partial<PendingUserQuestion> = {}): PendingUserQuestion {
  return {
    request_id: 'q-1',
    question: '选哪个？',
    options: [
      { label: 'A', description: null },
      { label: 'B', description: null },
    ],
    multi_select: false,
    created_at: 1700000100,
    session_id: 'sess-A',
    ...overrides,
  };
}

function makeInteraction(overrides: Partial<PendingInteraction> = {}): PendingInteraction {
  return {
    kind: 'approval',
    id: 'p-1',
    sessionId: 'sess-A',
    title: 'bash',
    createdAt: 1000,
    waitReason: 'approval',
    ...overrides,
  };
}

describe('pendingInteractionRegistry', () => {
  it('maps permission requests to approval interactions', () => {
    const [item] = interactionsFromPermissions({
      __global__: makePermission({ expires_at: 1700000300 }),
    });
    expect(item.kind).toBe('approval');
    expect(item.id).toBe('perm-1');
    expect(item.sessionId).toBe('sess-A');
    expect(item.title).toBe('危险命令需要审批');
    expect(item.toolName).toBe('bash');
    expect(item.risk).toBe('destructive');
    expect(item.createdAt).toBe(1700000000);
    expect(item.autoResolveAt).toBe(1700000300);
    expect(item.waitReason).toBe('approval');
  });

  it('maps question requests to questionnaire interactions', () => {
    const [item] = interactionsFromQuestions({
      'sess-A': makeQuestion({ timed: true, expires_at: 1700000400 }),
    });
    expect(item.kind).toBe('question');
    expect(item.id).toBe('q-1');
    expect(item.title).toBe('选哪个？');
    expect(item.autoResolveAt).toBe(1700000400);
    expect(item.waitReason).toBe('questionnaire');
  });

  it('maps step confirms (runId-based id; fallback sessionId)', () => {
    const [withRun, noRun] = interactionsFromStepConfirms([
      { sessionId: 'sess-A', runId: 'run-9', info: { goal: '执行步骤 1', stepId: 's1' } },
      { sessionId: 'sess-B', info: { goal: '', stepId: 's2' } },
    ]);
    expect(withRun.kind).toBe('step_confirm');
    expect(withRun.id).toBe('run-9:s1');
    expect(withRun.title).toBe('执行步骤 1');
    expect(withRun.createdAt).toBe(0);
    expect(withRun.autoResolveAt).toBeUndefined();
    expect(withRun.waitReason).toBe('plan_confirm');
    expect(noRun.id).toBe('sess-B:s2');
    expect(noRun.title).toBe('s2');
  });

  it('collects and orders approval > question > step_confirm, then createdAt, then id', () => {
    const list = collectPendingInteractions({
      permissions: {
        a: makePermission({ request_id: 'perm-late', created_at: 200 }),
        b: makePermission({ request_id: 'perm-early', created_at: 100 }),
      },
      questions: { a: makeQuestion({ request_id: 'q-1', created_at: 50 }) },
      stepConfirms: [{ sessionId: 'sess-A', info: { goal: 'g', stepId: 's' } }],
    });
    expect(list.map((i) => `${i.kind}:${i.id}`)).toEqual([
      'approval:perm-early',
      'approval:perm-late',
      'question:q-1',
      'step_confirm:sess-A:s',
    ]);
  });

  it('waitReason and label key map to backend WaitReason alignment', () => {
    expect(pendingInteractionWaitReason('approval')).toBe('approval');
    expect(pendingInteractionWaitReason('question')).toBe('questionnaire');
    expect(pendingInteractionWaitReason('step_confirm')).toBe('plan_confirm');
    expect(pendingInteractionKindLabelKey('approval')).toBe('pendingInteraction.kind.approval');
    expect(pendingInteractionKindLabelKey('question')).toBe('pendingInteraction.kind.question');
    expect(pendingInteractionKindLabelKey('step_confirm')).toBe(
      'pendingInteraction.kind.step_confirm',
    );
  });

  it('resolveAutoResolveAtMs prefers payload autoResolveAt', () => {
    const item = makeInteraction({ autoResolveAt: 1234.5, createdAt: 1 });
    expect(resolveAutoResolveAtMs(item)).toBe(1234500);
  });

  it('resolveAutoResolveAtMs falls back to kind default timeout from createdAt', () => {
    expect(resolveAutoResolveAtMs(makeInteraction({ kind: 'approval', createdAt: 1000 }))).toBe(
      (1000 + DEFAULT_APPROVAL_TIMEOUT_S) * 1000,
    );
    expect(resolveAutoResolveAtMs(makeInteraction({ kind: 'question', createdAt: 2000 }))).toBe(
      (2000 + DEFAULT_QUESTION_TIMEOUT_S) * 1000,
    );
    // step_confirm 无 createdAt / 默认超时 → null（不倒计时）
    expect(
      resolveAutoResolveAtMs(makeInteraction({ kind: 'step_confirm', createdAt: 0 })),
    ).toBeNull();
    // createdAt 未知的 approval → null
    expect(resolveAutoResolveAtMs(makeInteraction({ createdAt: 0 }))).toBeNull();
  });

  it('interactionRemainingMs clamps at zero and returns null when no countdown', () => {
    const item = makeInteraction({ autoResolveAt: 1000 });
    expect(interactionRemainingMs(item, 999_000)).toBe(1000);
    expect(interactionRemainingMs(item, 1_000_500)).toBe(0);
    expect(
      interactionRemainingMs(makeInteraction({ kind: 'step_confirm', createdAt: 0 }), 5),
    ).toBeNull();
  });

  it('formatInteractionCountdown renders mm:ss with ceil to whole seconds', () => {
    expect(formatInteractionCountdown(0)).toBe('0:00');
    expect(formatInteractionCountdown(500)).toBe('0:01');
    expect(formatInteractionCountdown(5_000)).toBe('0:05');
    expect(formatInteractionCountdown(59_001)).toBe('1:00');
    expect(formatInteractionCountdown(61_000)).toBe('1:01');
    expect(formatInteractionCountdown(-5)).toBe('0:00');
  });

  it('pendingInteractionCounts counts by kind', () => {
    const counts = pendingInteractionCounts([
      makeInteraction({ kind: 'approval' }),
      makeInteraction({ kind: 'approval', id: 'p-2' }),
      makeInteraction({ kind: 'question' }),
      makeInteraction({ kind: 'step_confirm' }),
    ]);
    expect(counts).toEqual({ total: 4, approval: 2, question: 1, step_confirm: 1 });
  });
});
