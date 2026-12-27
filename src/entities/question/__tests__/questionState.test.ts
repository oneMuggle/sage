// src/entities/question/__tests__/questionState.test.ts
import { beforeEach, describe, expect, it } from 'vitest';

import type { UserQuestion } from '../../../shared/api';
import {
  batchForSession,
  buildQuestionStateAuditJson,
  buildQuestionStateAuditSnapshot,
  isKeptForLateAnswer,
  questionForSession,
  useQuestionState,
} from '../questionState';

function makeQuestion(overrides: Partial<UserQuestion> = {}): UserQuestion {
  return {
    request_id: 'q-1',
    question: '选择输出格式?',
    header: '输出格式',
    options: [
      { label: 'Markdown', description: '纯文本报告' },
      { label: 'PDF', description: null },
    ],
    multi_select: false,
    created_at: 1753718400.123,
    ...overrides,
  };
}

describe('useQuestionState', () => {
  beforeEach(() => {
    useQuestionState.setState({ currentQuestion: null, pendingBySession: {} });
  });

  it('initial state: no pending question', () => {
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('setFromEvent() stores the question (dialog trigger)', () => {
    const q = makeQuestion();
    useQuestionState.getState().setFromEvent(q);
    expect(useQuestionState.getState().currentQuestion).toEqual(q);
  });

  it('setFromEvent() copies the payload (caller mutation must not leak)', () => {
    const q = makeQuestion();
    useQuestionState.getState().setFromEvent(q);
    // 模拟 IPC 层复用/篡改载荷对象
    q.question = 'mutated';
    expect(useQuestionState.getState().currentQuestion?.question).toBe('选择输出格式?');
  });

  it('setFromEvent() keeps displayed question; later ones queue per session (2026-09 修复)', () => {
    // 同 permissionState —— 后到者不覆盖已展示的提问, 按会话归档。
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-1' }), 'sess-A');
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-2' }), 'sess-B');
    expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-1');
    expect(Object.keys(useQuestionState.getState().pendingBySession)).toHaveLength(2);
    useQuestionState.getState().resolve('sess-A');
    expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-2');
  });

  it('resolve() clears the question (dialog close)', () => {
    useQuestionState.getState().setFromEvent(makeQuestion());
    useQuestionState.getState().resolve();
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('resolve() is idempotent on empty state', () => {
    useQuestionState.getState().resolve();
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('same-session replace yields a new object; cross-session keeps displayed', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'a' }), 'sess-A');
    const first = useQuestionState.getState().currentQuestion;
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'b' }), 'sess-A');
    const replaced = useQuestionState.getState().currentQuestion;
    expect(replaced).not.toBe(first);
    expect(replaced?.request_id).toBe('b');
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'c' }), 'sess-B');
    expect(useQuestionState.getState().currentQuestion).toBe(replaced);
    expect(useQuestionState.getState().pendingBySession['sess-B'].request_id).toBe('c');
  });

  it('exports questionState audit snapshot and JSON helpers', () => {
    expect(buildQuestionStateAuditSnapshot()).toBe(
      'pending:0|req:none|options:0|multi:no|session:none',
    );
    expect(
      buildQuestionStateAuditSnapshot({
        pendingCount: 2,
        currentRequestId: 'q-1',
        optionCount: 3,
        multiSelect: true,
        currentSessionId: 'sess-A',
      }),
    ).toBe('pending:2|req:q-1|options:3|multi:yes|session:sess-A');

    const parsed = JSON.parse(
      buildQuestionStateAuditJson({
        pendingCount: 1,
        currentRequestId: 'q-2',
        optionCount: 2,
      }),
    );
    expect(parsed).toEqual({
      pendingCount: 1,
      currentRequestId: 'q-2',
      optionCount: 2,
      multiSelect: false,
      currentSessionId: 'none',
      snapshot: 'pending:1|req:q-2|options:2|multi:no|session:none',
    });
  });
});

describe('resolveOnStreamEnd (P2-X timed ask)', () => {
  beforeEach(() => {
    useQuestionState.setState({ currentQuestion: null, pendingBySession: {} });
  });

  it('clears legacy (non-timed) question on stream end', () => {
    useQuestionState.getState().setFromEvent(makeQuestion(), 'sess-A');
    useQuestionState.getState().resolveOnStreamEnd('sess-A');
    expect(useQuestionState.getState().currentQuestion).toBeNull();
    expect(useQuestionState.getState().pendingBySession).toEqual({});
  });

  it('keeps timed question while inside the late-answer window', () => {
    const nowSecs = Date.now() / 1000;
    useQuestionState.getState().setFromEvent(
      makeQuestion({
        timed: true,
        timeout_secs: 30,
        expires_at: nowSecs - 1,
        late_expires_at: nowSecs + 120,
      }),
      'sess-A',
    );
    useQuestionState.getState().resolveOnStreamEnd('sess-A');
    expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-1');
  });

  it('clears timed question once the late-answer window has expired', () => {
    const nowSecs = Date.now() / 1000;
    useQuestionState.getState().setFromEvent(
      makeQuestion({
        timed: true,
        timeout_secs: 30,
        expires_at: nowSecs - 400,
        late_expires_at: nowSecs - 100,
      }),
      'sess-A',
    );
    useQuestionState.getState().resolveOnStreamEnd('sess-A');
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('does not clear another session question on stream end', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-a' }), 'sess-A');
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-b' }), 'sess-B');
    useQuestionState.getState().resolveOnStreamEnd('sess-A');
    expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-b');
  });

  it('clears a timed question whose wait has not timed out yet (run cancelled early)', () => {
    const nowSecs = Date.now() / 1000;
    useQuestionState.getState().setFromEvent(
      makeQuestion({
        timed: true,
        timeout_secs: 30,
        expires_at: nowSecs + 30,
        late_expires_at: nowSecs + 330,
      }),
      'sess-A',
    );
    // 未到期即流结束说明 run 被取消/出错 —— 后端未登记 late handler，不应保留
    useQuestionState.getState().resolveOnStreamEnd('sess-A');
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('resolveRequest closes only the matching request id', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-a' }), 'sess-A');
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-b' }), 'sess-B');
    useQuestionState.getState().resolveRequest('q-a');
    expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-b');
    expect(useQuestionState.getState().pendingBySession['sess-A']).toBeUndefined();
    expect(useQuestionState.getState().pendingBySession['sess-B']?.request_id).toBe('q-b');
    useQuestionState.getState().resolveRequest('q-b');
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('isKeptForLateAnswer requires the timed wait to have expired', () => {
    const nowMs = Date.now();
    // 未到期 → 不保留（流结束意味着 run 被取消，后端没有 late 登记）
    expect(
      isKeptForLateAnswer(
        { ...makeQuestion({ timed: true, expires_at: nowMs / 1000 + 60 }), session_id: 's' },
        nowMs,
      ),
    ).toBe(false);
    // 已到期 + 无 late_expires_at → 按默认 300s 窗口保守保留
    expect(
      isKeptForLateAnswer(
        { ...makeQuestion({ timed: true, expires_at: nowMs / 1000 - 1 }), session_id: 's' },
        nowMs,
      ),
    ).toBe(true);
    // 已到期但超过默认 300s 回退窗口 → 不保留
    expect(
      isKeptForLateAnswer(
        { ...makeQuestion({ timed: true, expires_at: nowMs / 1000 - 400 }), session_id: 's' },
        nowMs,
      ),
    ).toBe(false);
    expect(isKeptForLateAnswer({ ...makeQuestion(), session_id: 's' }, nowMs)).toBe(false);
  });

  it('isKeptForLateAnswer covers legacy questions via the default 300s timeout', () => {
    const nowMs = Date.now();
    // 未到默认超时 → 不保留（流结束意味着 run 被取消，后端没有 late 登记）
    expect(
      isKeptForLateAnswer(
        { ...makeQuestion({ created_at: nowMs / 1000 - 60 }), session_id: 's' },
        nowMs,
      ),
    ).toBe(false);
    // 已过默认超时、仍在 300s 迟到窗口内 → 保留
    expect(
      isKeptForLateAnswer(
        { ...makeQuestion({ created_at: nowMs / 1000 - 350 }), session_id: 's' },
        nowMs,
      ),
    ).toBe(true);
    // 超过 超时 + 迟到窗口 → 不保留
    expect(
      isKeptForLateAnswer(
        { ...makeQuestion({ created_at: nowMs / 1000 - 700 }), session_id: 's' },
        nowMs,
      ),
    ).toBe(false);
  });
});

describe('dockSessionId / questionForSession (2026-12-26)', () => {
  beforeEach(() => {
    useQuestionState.setState({
      currentQuestion: null,
      pendingBySession: {},
      dockSessionId: null,
    });
  });

  it('defaults to null and can be set and cleared', () => {
    expect(useQuestionState.getState().dockSessionId).toBeNull();
    useQuestionState.getState().setDockSession('sess-A');
    expect(useQuestionState.getState().dockSessionId).toBe('sess-A');
    useQuestionState.getState().setDockSession(null);
    expect(useQuestionState.getState().dockSessionId).toBeNull();
  });

  it('questionForSession returns only the requested session question', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-a' }), 'sess-A');
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-b' }), 'sess-B');
    const state = useQuestionState.getState();
    expect(questionForSession(state, 'sess-A')?.request_id).toBe('q-a');
    expect(questionForSession(state, 'sess-B')?.request_id).toBe('q-b');
    expect(questionForSession(state, 'sess-C')).toBeNull();
  });

  it('pendingBySession changes do not disturb dockSessionId', () => {
    useQuestionState.getState().setDockSession('sess-A');
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-a' }), 'sess-A');
    useQuestionState.getState().resolveRequest('q-a');
    expect(useQuestionState.getState().dockSessionId).toBe('sess-A');
  });
});

describe('batchBySession (2026-12-26 一次问卷)', () => {
  beforeEach(() => {
    useQuestionState.setState({
      currentQuestion: null,
      pendingBySession: {},
      batchBySession: {},
      dockSessionId: null,
    });
  });

  it('accumulates batch questions sorted by batch_index', () => {
    // 乱序到达仍按 batch_index 排序
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'q-1', batch_index: 1, batch_total: 3 }), 'sess-A');
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'q-0', batch_index: 0, batch_total: 3 }), 'sess-A');
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'q-2', batch_index: 2, batch_total: 3 }), 'sess-A');
    const batch = batchForSession(useQuestionState.getState(), 'sess-A');
    expect(batch?.map((q) => q.request_id)).toEqual(['q-0', 'q-1', 'q-2']);
  });

  it('ignores non-batch payloads and single-question batches', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-single' }), 'sess-A');
    useQuestionState
      .getState()
      .setFromEvent(
        makeQuestion({ request_id: 'q-b01', batch_index: 0, batch_total: 1 }),
        'sess-A',
      );
    expect(batchForSession(useQuestionState.getState(), 'sess-A')).toBeNull();
  });

  it('resolveRequest removes the member from the batch', () => {
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'q-0', batch_index: 0, batch_total: 2 }), 'sess-A');
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'q-1', batch_index: 1, batch_total: 2 }), 'sess-A');
    useQuestionState.getState().resolveRequest('q-0');
    expect(
      batchForSession(useQuestionState.getState(), 'sess-A')?.map((q) => q.request_id),
    ).toEqual(['q-1']);
    useQuestionState.getState().resolveRequest('q-1');
    expect(batchForSession(useQuestionState.getState(), 'sess-A')).toBeNull();
  });

  it('resolve(session) drops the session batch and resolve() clears all', () => {
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'q-a0', batch_index: 0, batch_total: 2 }), 'sess-A');
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'q-b0', batch_index: 0, batch_total: 2 }), 'sess-B');
    useQuestionState.getState().resolve('sess-A');
    expect(batchForSession(useQuestionState.getState(), 'sess-A')).toBeNull();
    expect(batchForSession(useQuestionState.getState(), 'sess-B')).not.toBeNull();
    useQuestionState.getState().resolve();
    expect(batchForSession(useQuestionState.getState(), 'sess-B')).toBeNull();
  });

  it('resolveOnStreamEnd clears unanswered batches (wait not timed out yet)', () => {
    useQuestionState.getState().setFromEvent(
      makeQuestion({
        request_id: 'q-s0',
        batch_index: 0,
        batch_total: 2,
        created_at: Date.now() / 1000,
      }),
      'sess-A',
    );
    useQuestionState.getState().resolveOnStreamEnd('sess-A');
    expect(batchForSession(useQuestionState.getState(), 'sess-A')).toBeNull();
  });
});

describe('snoozedIds (2026-12-27 snooze)', () => {
  beforeEach(() => {
    useQuestionState.setState({
      currentQuestion: null,
      pendingBySession: {},
      batchBySession: {},
      dockSessionId: null,
      snoozedIds: {},
    });
  });

  it('markSnoozed records an id once (idempotent)', () => {
    useQuestionState.getState().markSnoozed('q-1');
    expect(useQuestionState.getState().snoozedIds['q-1']).toBe(true);
    const first = useQuestionState.getState().snoozedIds;
    useQuestionState.getState().markSnoozed('q-1');
    expect(useQuestionState.getState().snoozedIds).toBe(first);
  });

  it('resolveRequest prunes the snoozed id', () => {
    useQuestionState.getState().markSnoozed('q-1');
    useQuestionState.getState().resolveRequest('q-1');
    expect(useQuestionState.getState().snoozedIds['q-1']).toBeUndefined();
  });

  it('resolve() clears all snoozed ids', () => {
    useQuestionState.getState().markSnoozed('q-1');
    useQuestionState.getState().resolve();
    expect(useQuestionState.getState().snoozedIds).toEqual({});
  });
});
