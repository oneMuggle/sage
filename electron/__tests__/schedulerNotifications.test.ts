// 后台任务通知轮询器测试 (2026-11-05)
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  collectNotificationItems,
  collectOutboxIds,
  startSchedulerNotificationPoller,
  type PendingNotificationsPayload,
} from '../schedulerNotifications';

describe('collectNotificationItems', () => {
  it('合并定时任务、待办提醒、后台任务、闲时目标、闲时任务、项目健康与编排七路队列', () => {
    const payload: PendingNotificationsPayload = {
      scheduled_tasks: [{ title: '✅ 定时任务已完成：日报', body: '内容' }],
      todo_reminders: [{ title: '⏰ 待办紧急', body: '写周报' }],
      background_tasks: [{ title: '✅ 后台任务完成：pytest -q', body: 'exit=0' }],
      goal_notifications: [{ title: '✅ 闲时目标完成：整理文献', status: 'succeeded' }],
      off_peak_tasks: [{ title: '✅ 闲时任务已完成：整理笔记', kind: 'off_peak_task' }],
      project_health: [{ title: '⚠️ 项目健康告警', body: '任务逾期' }],
      orch_runs: [{ title: '✅ 编排运行完成：orch-1', body: '3 个任务' }],
    };
    expect(collectNotificationItems(payload)).toHaveLength(7);
  });

  it('编排通知保留深链锚点（run_id / task_id / session_id）', () => {
    const items = collectNotificationItems({
      orch_runs: [
        {
          title: '⏸ 编排任务等待审批：orch-1',
          run_id: 'orch-1',
          task_id: 'task-7',
          session_id: 's-42',
        },
      ],
    });
    expect(items).toHaveLength(1);
    expect(items[0].run_id).toBe('orch-1');
    expect(items[0].task_id).toBe('task-7');
    expect(items[0].session_id).toBe('s-42');
  });

  it('丢弃没有标题的条目，容忍空载荷', () => {
    const payload: PendingNotificationsPayload = {
      scheduled_tasks: [{ body: 'no title' }, { title: '' }],
      todo_reminders: [{ title: 'ok' }],
      goal_notifications: [{ body: 'goal 也无 title' }],
    };
    expect(collectNotificationItems(payload)).toEqual([{ title: 'ok' }]);
    expect(collectNotificationItems(null)).toEqual([]);
    expect(collectNotificationItems(undefined)).toEqual([]);
  });

  it('闲时目标通知单独存在时也能被收集', () => {
    const items = collectNotificationItems({
      goal_notifications: [{ title: 'B', status: 'succeeded' }],
    });
    expect(items.map((i) => i.title)).toEqual(['B']);
    expect(items[0].status).toBe('succeeded');
  });
});

describe('startSchedulerNotificationPoller', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('禁用时一次请求都不发', async () => {
    const fetchPending = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => false,
      notify: vi.fn(),
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(3000);
    expect(fetchPending).not.toHaveBeenCalled();
    stop();
  });

  it('拉取后逐条发通知', async () => {
    const fetchPending = vi.fn().mockResolvedValue({
      scheduled_tasks: [{ title: 'A', body: 'a' }],
      todo_reminders: [{ title: 'B' }],
    });
    const notify = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify,
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ title: 'A', body: 'a' }));
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ title: 'B' }));
    stop();
  });

  it('逐条通知额外调用 deliver 外发（Webhook/Slack）', async () => {
    const fetchPending = vi.fn().mockResolvedValue({
      background_tasks: [{ title: 'C', body: 'exit=0', kind: 'background_task' }],
    });
    const deliver = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify: vi.fn(),
      deliver,
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect(deliver).toHaveBeenCalledWith(
      expect.objectContaining({ title: 'C', kind: 'background_task' }),
    );
    stop();
  });

  it('shouldNotify=false 的条目跳过展示但照常回执', async () => {
    const fetchPending = vi.fn().mockResolvedValue({
      off_peak_tasks: [
        { title: 'off-peak done', kind: 'off_peak_task', outbox_id: 'o-1' },
      ],
      background_tasks: [
        { title: 'shell done', kind: 'background_task', outbox_id: 'b-1' },
      ],
    });
    const notify = vi.fn();
    const ack = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      shouldNotify: (item) => item.kind !== 'off_peak_task',
      notify,
      ack,
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect(notify).toHaveBeenCalledTimes(1);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ title: 'shell done' }));
    expect(ack).toHaveBeenCalledWith(expect.arrayContaining(['o-1', 'b-1']));
    stop();
  });

  it('拉取失败只记日志并继续下一轮', async () => {
    const fetchPending = vi
      .fn()
      .mockRejectedValueOnce(new Error('backend down'))
      .mockResolvedValueOnce({ todo_reminders: [{ title: '恢复' }] });
    const log = vi.fn();
    const notify = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify,
      log,
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect(log).toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ title: '恢复' }));
    stop();
  });

  it('上一轮未完成时跳过本轮', async () => {
    let resolvePending: (value: PendingNotificationsPayload) => void = () => undefined;
    const fetchPending = vi.fn().mockImplementation(
      () =>
        new Promise<PendingNotificationsPayload>((resolve) => {
          resolvePending = resolve;
        }),
    );
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify: vi.fn(),
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(3000);
    expect(fetchPending).toHaveBeenCalledTimes(1);
    resolvePending({});
    await vi.advanceTimersByTimeAsync(0);
    stop();
  });
});

describe('collectOutboxIds', () => {
  it('汇总六路队列里所有 outbox_id（不去重，保留无标题条目）', () => {
    const payload: PendingNotificationsPayload = {
      scheduled_tasks: [{ outbox_id: 'notif_scheduled_s1' }],
      todo_reminders: [{ outbox_id: 'notif_todo_t1' }],
      background_tasks: [
        { title: '✅ 后台完成', outbox_id: 'notif_bg_b1' },
        { body: 'no title — 也要回执', outbox_id: 'notif_bg_b2' },
      ],
      goal_notifications: [{ outbox_id: 'notif_goal_g1' }],
      project_health: [{ outbox_id: 'notif_health_h1' }],
      orch_runs: [{ outbox_id: 'notif_orch_o1' }],
    };
    expect(collectOutboxIds(payload)).toEqual([
      'notif_scheduled_s1',
      'notif_todo_t1',
      'notif_bg_b1',
      'notif_bg_b2',
      'notif_goal_g1',
      'notif_health_h1',
      'notif_orch_o1',
    ]);
  });

  it('跳过没有 outbox_id 或 outbox_id 为空字符串的条目', () => {
    const payload: PendingNotificationsPayload = {
      scheduled_tasks: [{ title: 'A' }, { outbox_id: '' }, { outbox_id: 'notif_ok' }],
    };
    expect(collectOutboxIds(payload)).toEqual(['notif_ok']);
  });

  it('容忍空 / null / undefined 载荷与缺失队列', () => {
    expect(collectOutboxIds(null)).toEqual([]);
    expect(collectOutboxIds(undefined)).toEqual([]);
    expect(collectOutboxIds({})).toEqual([]);
    expect(collectOutboxIds({ scheduled_tasks: [] })).toEqual([]);
  });
});

describe('startSchedulerNotificationPoller ack 流程', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('拉取后把所有 outbox_id 一次性回执', async () => {
    const fetchPending = vi.fn().mockResolvedValue({
      goal_notifications: [{ title: '✅ 完成', outbox_id: 'notif_goal_g1' }],
      background_tasks: [
        { title: '✅ 完成', outbox_id: 'notif_bg_b1' },
        { body: 'no title 也要回执', outbox_id: 'notif_bg_b2' },
      ],
    });
    const ack = vi.fn().mockResolvedValue(undefined);
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify: vi.fn(),
      ack,
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect(ack).toHaveBeenCalledTimes(1);
    expect(ack).toHaveBeenCalledWith(['notif_bg_b1', 'notif_bg_b2', 'notif_goal_g1']);
    stop();
  });

  it('没有 outbox_id 时不触发 ack 调用', async () => {
    const fetchPending = vi.fn().mockResolvedValue({
      scheduled_tasks: [{ title: 'A' }], // 无 outbox_id
    });
    const ack = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify: vi.fn(),
      ack,
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect(ack).not.toHaveBeenCalled();
    stop();
  });

  it('ack 失败只记日志，不阻断后续轮询', async () => {
    const fetchPending = vi
      .fn()
      .mockResolvedValueOnce({
        goal_notifications: [{ outbox_id: 'notif_g1' }],
      })
      .mockResolvedValueOnce({
        todo_reminders: [{ title: '恢复' }],
      });
    const ack = vi.fn().mockRejectedValueOnce(new Error('network down'));
    const log = vi.fn();
    const notify = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify,
      ack,
      log,
      intervalMs: 1000,
    });
    // 第一轮：fetch OK + ack fail → 记日志 + notify 不触发（payload 里无 title）
    await vi.advanceTimersByTimeAsync(1000);
    expect(log).toHaveBeenCalledWith(
      'scheduler-notifications: ack failed',
      expect.objectContaining({ count: 1 }),
    );
    // 第二轮：fetch 再次正常（busy flag 已释放）
    await vi.advanceTimersByTimeAsync(1000);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ title: '恢复' }));
    stop();
  });

  it('不传 ack 时不抛异常（可选依赖）', async () => {
    const fetchPending = vi.fn().mockResolvedValue({
      goal_notifications: [{ outbox_id: 'notif_g1' }],
    });
    const log = vi.fn();
    const stop = startSchedulerNotificationPoller({
      fetchPending,
      isEnabled: () => true,
      notify: vi.fn(),
      // 故意不传 ack
      log,
      intervalMs: 1000,
    });
    await vi.advanceTimersByTimeAsync(1000);
    // 没有 ack 时不应走 ack 分支，也不记 ack failed
    expect(log).not.toHaveBeenCalled();
    stop();
  });
});
