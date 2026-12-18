import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import type { ToolCall } from '../../../../shared/lib/store';
import {
  AUTO_COLLAPSE_STORAGE_KEY,
  DEFERRED_BODY_DELAY_MS,
  LARGE_TOOL_BODY_CHARS,
  MAX_DISCLOSURE_OVERRIDES,
  initialToolDisclosureState,
  isAutoCollapseOnCompleteEnabled,
  isLargeToolBody,
  reduceToolDisclosure,
} from '../toolDisclosure';
import { useToolDisclosureStore } from '../toolDisclosureStore';

afterEach(() => {
  try {
    window.localStorage.removeItem(AUTO_COLLAPSE_STORAGE_KEY);
  } catch {
    /* ignore */
  }
});

describe('toolDisclosure initialToolDisclosureState', () => {
  it('auto-opens running / waiting / error even when defaultCollapsed is true', () => {
    for (const status of ['running', 'waiting', 'error'] as const) {
      const state = initialToolDisclosureState(status, true);
      expect(state.open).toBe(true);
      expect(state.userOverridden).toBe(false);
      expect(state.lastStatus).toBe(status);
    }
  });

  it('honors defaultCollapsed for success / aborted', () => {
    expect(initialToolDisclosureState('success', true).open).toBe(false);
    expect(initialToolDisclosureState('success', false).open).toBe(true);
    expect(initialToolDisclosureState('aborted', true).open).toBe(false);
  });

  it('prefers the saved user override over status defaults', () => {
    const collapsed = initialToolDisclosureState('running', false, false);
    expect(collapsed).toEqual({ open: false, userOverridden: true, lastStatus: 'running' });
    const opened = initialToolDisclosureState('success', true, true);
    expect(opened).toEqual({ open: true, userOverridden: true, lastStatus: 'success' });
  });
});

describe('toolDisclosure reduceToolDisclosure', () => {
  it('toggle flips open and marks userOverridden', () => {
    const start = initialToolDisclosureState('running', false);
    const closed = reduceToolDisclosure(start, { type: 'toggle' });
    expect(closed.open).toBe(false);
    expect(closed.userOverridden).toBe(true);
    const reopened = reduceToolDisclosure(closed, { type: 'toggle' });
    expect(reopened.open).toBe(true);
    expect(reopened.userOverridden).toBe(true);
  });

  it('auto-collapses on running->success edge', () => {
    const running = initialToolDisclosureState('running', false);
    const done = reduceToolDisclosure(running, { type: 'status', status: 'success' });
    expect(done.open).toBe(false);
    expect(done.lastStatus).toBe('success');
  });

  it('auto-collapses on waiting->success edge', () => {
    const waiting = initialToolDisclosureState('waiting', true);
    const done = reduceToolDisclosure(waiting, { type: 'status', status: 'success' });
    expect(done.open).toBe(false);
  });

  it('keeps open when autoCollapseOnComplete is disabled', () => {
    const running = initialToolDisclosureState('running', false);
    const done = reduceToolDisclosure(
      running,
      { type: 'status', status: 'success' },
      { autoCollapseOnComplete: false },
    );
    expect(done.open).toBe(true);
  });

  it('auto-opens on transition to error / aborted', () => {
    const closed = initialToolDisclosureState('success', true);
    const errored = reduceToolDisclosure(closed, { type: 'status', status: 'error' });
    expect(errored.open).toBe(true);
    const aborted = reduceToolDisclosure(errored, { type: 'status', status: 'aborted' });
    expect(aborted.open).toBe(true);
  });

  it('status transitions never override an explicit user choice', () => {
    const running = initialToolDisclosureState('running', false);
    const userClosed = reduceToolDisclosure(running, { type: 'toggle' });
    expect(userClosed.open).toBe(false);
    // 成功边沿不再自动展开/收起
    const done = reduceToolDisclosure(userClosed, { type: 'status', status: 'success' });
    expect(done.open).toBe(false);
    // 错误也会保持用户选择（不强行打开）
    const errored = reduceToolDisclosure(userClosed, { type: 'status', status: 'error' });
    expect(errored.open).toBe(false);
  });

  it('same-status event returns the same state object', () => {
    const state = initialToolDisclosureState('running', false);
    expect(reduceToolDisclosure(state, { type: 'status', status: 'running' })).toBe(state);
  });
});

describe('isAutoCollapseOnCompleteEnabled', () => {
  it('defaults to true when localStorage has no override', () => {
    expect(isAutoCollapseOnCompleteEnabled()).toBe(true);
  });

  it('reads the localStorage opt-out flag', () => {
    window.localStorage.setItem(AUTO_COLLAPSE_STORAGE_KEY, '0');
    expect(isAutoCollapseOnCompleteEnabled()).toBe(false);
    window.localStorage.setItem(AUTO_COLLAPSE_STORAGE_KEY, 'FALSE');
    expect(isAutoCollapseOnCompleteEnabled()).toBe(false);
    window.localStorage.setItem(AUTO_COLLAPSE_STORAGE_KEY, '1');
    expect(isAutoCollapseOnCompleteEnabled()).toBe(true);
  });
});

describe('isLargeToolBody', () => {
  const base: ToolCall = { id: 'c1', name: 'bash', args: {} };

  it('detects large string results by threshold', () => {
    expect(isLargeToolBody({ ...base, result: 'x'.repeat(LARGE_TOOL_BODY_CHARS) })).toBe(false);
    expect(isLargeToolBody({ ...base, result: 'x'.repeat(LARGE_TOOL_BODY_CHARS + 1) })).toBe(true);
  });

  it('serializes non-string results for the threshold check', () => {
    expect(isLargeToolBody({ ...base })).toBe(false);
    expect(
      isLargeToolBody({
        ...base,
        // @ts-expect-error — 兼容防御：旧数据可能是对象
        result: { blob: 'y'.repeat(LARGE_TOOL_BODY_CHARS + 10) },
      }),
    ).toBe(true);
  });

  it('exposes the documented defaults', () => {
    expect(DEFERRED_BODY_DELAY_MS).toBe(300);
    expect(MAX_DISCLOSURE_OVERRIDES).toBe(200);
  });
});

describe('toolDisclosureStore', () => {
  beforeEach(() => {
    useToolDisclosureStore.getState().clear();
  });

  it('setOverride stores per call id and refreshes LRU order', () => {
    const { setOverride } = useToolDisclosureStore.getState();
    setOverride('a', false);
    setOverride('b', true);
    setOverride('a', true);
    const state = useToolDisclosureStore.getState();
    expect(state.overrides).toEqual({ a: true, b: true });
    expect(state.order).toEqual(['b', 'a']);
  });

  it('ignores an empty call id', () => {
    const before = useToolDisclosureStore.getState().overrides;
    useToolDisclosureStore.getState().setOverride('', true);
    expect(useToolDisclosureStore.getState().overrides).toBe(before);
  });

  it('evicts the oldest override beyond MAX_DISCLOSURE_OVERRIDES (LRU cap)', () => {
    const { setOverride } = useToolDisclosureStore.getState();
    for (let i = 0; i < MAX_DISCLOSURE_OVERRIDES + 5; i += 1) {
      setOverride(`c-${i}`, i % 2 === 0);
    }
    const state = useToolDisclosureStore.getState();
    expect(Object.keys(state.overrides)).toHaveLength(MAX_DISCLOSURE_OVERRIDES);
    expect(state.overrides['c-0']).toBeUndefined();
    expect(state.overrides['c-4']).toBeUndefined();
    expect(state.overrides['c-5']).toBeDefined();
    expect(state.overrides[`c-${MAX_DISCLOSURE_OVERRIDES + 4}`]).toBeDefined();
  });

  it('clear resets overrides and order', () => {
    useToolDisclosureStore.getState().setOverride('x', true);
    useToolDisclosureStore.getState().clear();
    expect(useToolDisclosureStore.getState().overrides).toEqual({});
    expect(useToolDisclosureStore.getState().order).toEqual([]);
  });
});
