/**
 * orchNotifications — 待展示通知 → 协调器请求（M4.3a；P2-Z 改走通知协调器）。
 *
 * 覆盖四件事：
 *   1. 标题/正文按上限截断后交给协调器
 *   2. 带 run_id 的编排通知点击时聚焦窗口 + 回发深链锚点
 *   3. 不带 run_id 的通知保持"仅展示"（无点击回调）
 *   4. kind / dedupeKey 派生（outbox_id 优先；聚合摘要统一 digest 静音档）
 */
import { describe, expect, it, vi } from 'vitest';

import {
  createNotificationCoordinator,
  type CoordinatorDisplayArgs,
} from '../notificationCoordinator';
import {
  GOAL_NOTIFY_CLICK_EVENT,
  ORCH_NOTIFY_CLICK_EVENT,
  resolveOutboxDedupeKey,
  resolveOutboxNotificationKind,
  showPendingNotification,
  toClickTarget,
} from '../orchNotifications';

function makeCoordinator(overrides: { focused?: boolean; supported?: boolean } = {}) {
  const displayed: CoordinatorDisplayArgs[] = [];
  const coordinator = createNotificationCoordinator({
    isSupported: () => overrides.supported ?? true,
    isWindowFocused: () => overrides.focused ?? false,
    display: (args) => {
      displayed.push(args);
    },
  });
  return { coordinator, displayed };
}

function makeWindow() {
  return {
    isDestroyed: () => false,
    isMinimized: () => true,
    restore: vi.fn(),
    show: vi.fn(),
    focus: vi.fn(),
    webContents: { send: vi.fn() },
  };
}

describe('showPendingNotification', () => {
  it('按上限截断标题与正文后展示通知', () => {
    const { coordinator, displayed } = makeCoordinator();
    const r = showPendingNotification(
      { title: 'x'.repeat(200), body: 'y'.repeat(400) },
      () => null,
      coordinator,
    );
    expect(r).toEqual({ shown: true });
    expect(displayed).toHaveLength(1);
    expect(displayed[0].title).toHaveLength(120);
    expect(displayed[0].body).toHaveLength(200);
    expect(displayed[0].silent).toBe(false);
  });

  it('系统不支持通知时直接跳过（不进入展示）', () => {
    const { coordinator, displayed } = makeCoordinator({ supported: false });
    const r = showPendingNotification({ title: 'A' }, () => null, coordinator);
    expect(r).toEqual({ shown: false, reason: 'unsupported' });
    expect(displayed).toHaveLength(0);
  });

  it('主窗口聚焦时普通队列通知被协调器抑制', () => {
    const { coordinator, displayed } = makeCoordinator({ focused: true });
    const r = showPendingNotification(
      { title: '⏰ 待办紧急', kind: 'todo_reminder', outbox_id: 'notif_todo_1' },
      () => null,
      coordinator,
    );
    expect(r).toEqual({ shown: false, reason: 'focused' });
    expect(displayed).toHaveLength(0);
  });

  it('同 outbox_id 重投（ack 失败）在去重窗口内不重复弹窗', () => {
    const { coordinator, displayed } = makeCoordinator();
    const item = { title: '✅ 编排运行完成', kind: 'orch_run_completed', outbox_id: 'notif_x_1' };
    expect(showPendingNotification(item, () => null, coordinator).shown).toBe(true);
    expect(showPendingNotification(item, () => null, coordinator)).toEqual({
      shown: false,
      reason: 'dedupe',
    });
    expect(displayed).toHaveLength(1);
  });

  it('聚合摘要（status=digest）走 digest 静音档', () => {
    const { coordinator, displayed } = makeCoordinator();
    showPendingNotification(
      { title: '📬 3 条goal通知', kind: 'goal', status: 'digest' },
      () => null,
      coordinator,
    );
    expect(displayed).toHaveLength(1);
    expect(displayed[0].silent).toBe(true);
  });

  it('带 run_id 的通知点击时聚焦窗口并回发深链锚点', () => {
    const { coordinator, displayed } = makeCoordinator();
    const win = makeWindow();
    showPendingNotification(
      { title: '✅ 编排运行完成', run_id: 'orch-1', task_id: 'task-7', session_id: 's-42' },
      () => win as never,
      coordinator,
    );
    expect(displayed[0].onClick).toBeTypeOf('function');
    displayed[0].onClick?.();
    expect(win.restore).toHaveBeenCalled();
    expect(win.show).toHaveBeenCalled();
    expect(win.focus).toHaveBeenCalled();
    expect(win.webContents.send).toHaveBeenCalledWith(ORCH_NOTIFY_CLICK_EVENT, {
      sessionId: 's-42',
      runId: 'orch-1',
      taskId: 'task-7',
    });
  });

  it('不带 run_id 的通知不挂点击回调（仅展示）', () => {
    const { coordinator, displayed } = makeCoordinator();
    const win = makeWindow();
    showPendingNotification({ title: '⏰ 待办紧急' }, () => win as never, coordinator);
    expect(displayed[0].onClick).toBeUndefined();
    expect(win.webContents.send).not.toHaveBeenCalled();
  });

  it('v56：带 goal_id 的闲时目标通知点击时回发目标深链锚点', () => {
    const { coordinator, displayed } = makeCoordinator();
    const win = makeWindow();
    showPendingNotification(
      { title: '⏳ 闲时目标待验收：整理文献', kind: 'goal', goal_id: 'goal_abc123' },
      () => win as never,
      coordinator,
    );
    expect(displayed[0].onClick).toBeTypeOf('function');
    displayed[0].onClick?.();
    expect(win.focus).toHaveBeenCalled();
    expect(win.webContents.send).toHaveBeenCalledWith(GOAL_NOTIFY_CLICK_EVENT, {
      goalId: 'goal_abc123',
    });
  });

  it('窗口已销毁时点击不炸', () => {
    const { coordinator, displayed } = makeCoordinator();
    showPendingNotification(
      { title: 'A', run_id: 'orch-1' },
      () =>
        ({
          isDestroyed: () => true,
          isMinimized: () => false,
          restore: vi.fn(),
          show: vi.fn(),
          focus: vi.fn(),
          webContents: { send: vi.fn() },
        }) as never,
      coordinator,
    );
    expect(() => displayed[0].onClick?.()).not.toThrow();
  });
});

describe('resolveOutboxNotificationKind', () => {
  it('digest 优先，其次 outbox kind，缺省 unknown', () => {
    expect(resolveOutboxNotificationKind({ title: 'T', kind: 'goal', status: 'digest' })).toBe(
      'digest',
    );
    expect(resolveOutboxNotificationKind({ title: 'T', kind: 'goal' })).toBe('goal');
    expect(resolveOutboxNotificationKind({ title: 'T' })).toBe('unknown');
  });
});

describe('resolveOutboxDedupeKey', () => {
  it('有 outbox_id 按 outbox_id 去重，缺失回退 kind+标题', () => {
    expect(resolveOutboxDedupeKey({ title: 'T', outbox_id: 'notif_goal_1' }, 'goal')).toBe(
      'outbox:notif_goal_1',
    );
    expect(resolveOutboxDedupeKey({ title: '📬 3 条' }, 'digest')).toBe('outbox:digest:📬 3 条');
  });
});

describe('toClickTarget', () => {
  it('缺字段时补空串', () => {
    expect(toClickTarget({})).toEqual({ sessionId: '', runId: '', taskId: '' });
  });
});
