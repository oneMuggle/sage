// electron/schedulerNotifications.ts
//
// 后台任务完成通知轮询器（2026-11-05）。
//
// 后端把"定时任务触发/失败"、"待办提醒"、"后台任务完成"与"闲时目标终态"累积在持久化
// ``notification_outbox`` 表里；GET /api/v1/scheduled/notifications/pending 返回未投递
// 通知（不删除），Electron 展示后 POST /scheduled/notifications/ack 回执，后端据此写
// ``delivered_at``。语义是 at-least-once：Electron 必须回执每一条收到的条目，
// 否则后端会反复重投。本模块在主进程每 4s 拉一次，转成 OS 通知——不依赖 renderer
// 是否在运行，因此最小化/关闭到托盘后仍能收到提醒。
//
// 抽成独立模块便于单测：所有外部依赖（fetch/通知/偏好）由调用方注入。

export interface PendingNotificationItem {
  title?: string;
  body?: string;
  status?: string;
  urgency?: string;
  /** 2026-11-06 Phase 3: webhook 载荷补充字段 */
  kind?: string;
  session_id?: string;
  created_at?: string;
  /** 2026-11-23 M4.3a: 编排深链锚点（点击通知跳到对应 run / task） */
  run_id?: string;
  task_id?: string;
  /** v56 goal-lifecycle: 闲时目标通知深链锚点（点击跳 /goals/{goal_id}） */
  goal_id?: string;
  /**
   * TEC M0.8: outbox 行 ID（后端回执用）。
   * 每条从 outbox 拉到的条目都带此字段；Electron 展示后连同它一起 POST 回执，
   * 后端据此写 ``delivered_at``。缺失（如来自旧版 deque）= 不回执。
   */
  outbox_id?: string;
}

export interface PendingNotificationsPayload {
  scheduled_tasks?: PendingNotificationItem[];
  todo_reminders?: PendingNotificationItem[];
  /** 2026-11-06 Phase 1: 后台 Bash 任务完成通知 */
  background_tasks?: PendingNotificationItem[];
  /** 2026-11-09: 闲时目标终态通知（独立队列，不混入 background_tasks） */
  goal_notifications?: PendingNotificationItem[];
  /** Phase 1: 闲时任务终态通知（off_peak_task，独立开关） */
  off_peak_tasks?: PendingNotificationItem[];
  /** 2026-11-14 M1: 项目健康告警（逾期 / 阻塞） */
  project_health?: PendingNotificationItem[];
  /** 2026-11-23 M4.3a: 编排 run 终态 / 等待审批通知 */
  orch_runs?: PendingNotificationItem[];
  /**
   * 批次 2E-X2: quiet hours 共享策略标注块（后端按发起方本机时钟计算）。
   * 主进程优先信任 ``in_window`` 决定延后；缺失时回退本地时钟判断。
   */
  quiet_hours?: {
    enabled: boolean;
    start_hour: number;
    end_hour: number;
    in_window: boolean;
    checked_at?: string;
  };
}

export interface SchedulerNotificationPollerDeps {
  fetchPending: () => Promise<PendingNotificationsPayload>;
  isEnabled: () => boolean;
  /** 2026-11-23 M4.3a: 收整条 item（深链锚点随行），不再只收 title/body。 */
  notify: (item: PendingNotificationItem) => void;
  /**
   * Phase 1: 逐项通知门控。返回 false 的条目只回执、不展示/不外发。
   * 用于按 kind 应用独立开关（off_peak_task）。
   */
  shouldNotify?: (item: PendingNotificationItem) => boolean;
  /**
   * Phase 2 批次 2d: 延后投递门控（夜间静默）。返回 true 的条目本轮不展示、
   * **不回执**——留在 outbox 里等静默窗口结束后补发（与 shouldNotify 的
   * "跳过并回执"语义区分）。
   *
   * 批次 2E-X2: 第二参为本轮 payload——优先信任后端 ``quiet_hours.in_window``
   * （共享策略），payload 缺失该块时由调用方回退本地时钟判断。
   */
  shouldDefer?: (item: PendingNotificationItem, payload: PendingNotificationsPayload) => boolean;
  /** 2026-11-06 Phase 3: 每条通知额外投递（Webhook / Slack），可选。 */
  deliver?: (item: PendingNotificationItem) => void;
  /**
   * TEC M0.8: 回执 outbox 条目。
   * 轮询结束后一次性 POST 本次拉到的所有 outbox_id。回执失败只记日志，不中断轮询。
   */
  ack?: (outboxIds: string[]) => Promise<void> | void;
  intervalMs?: number;
  log?: (event: string, details?: Record<string, unknown>) => void;
}

export const SCHEDULER_NOTIFICATION_POLL_MS = 4_000;

/** 合并七路队列并丢弃没有标题的条目。 */
export function collectNotificationItems(
  payload: PendingNotificationsPayload | null | undefined,
): PendingNotificationItem[] {
  const items = [
    ...(payload?.scheduled_tasks ?? []),
    ...(payload?.todo_reminders ?? []),
    ...(payload?.background_tasks ?? []),
    ...(payload?.goal_notifications ?? []),
    ...(payload?.off_peak_tasks ?? []),
    ...(payload?.project_health ?? []),
    ...(payload?.orch_runs ?? []),
  ];
  return items.filter((item) => typeof item.title === 'string' && item.title.length > 0);
}

/**
 * 汇总六路队列里所有 outbox_id（不去重）。
 *
 * 与 ``collectNotificationItems`` 的区别：这里**不过滤无标题条目**。
 * 后端 at-least-once 语义要求回执每一条拉到的条目，否则无标题但已写 outbox
 * 的条目会被反复重投。
 */
export function collectOutboxIds(
  payload: PendingNotificationsPayload | null | undefined,
): string[] {
  if (!payload) return [];
  const ids: string[] = [];
  const lists: Array<PendingNotificationItem[] | undefined> = [
    payload.scheduled_tasks,
    payload.todo_reminders,
    payload.background_tasks,
    payload.goal_notifications,
    payload.off_peak_tasks,
    payload.project_health,
    payload.orch_runs,
  ];
  for (const list of lists) {
    if (!list) continue;
    for (const item of list) {
      const id = item.outbox_id;
      if (typeof id === 'string' && id.length > 0) {
        ids.push(id);
      }
    }
  }
  return ids;
}

/** Phase 2 批次 2d: 同 kind 可见条目达到该数量才聚合为一条摘要通知。 */
export const NOTIFICATION_AGGREGATE_THRESHOLD = 3;

const KIND_LABELS: Record<string, string> = {
  scheduled_task: '定时任务',
  todo_reminder: '待办提醒',
  background_task: '后台任务',
  goal: '闲时目标',
  off_peak_task: '闲时任务',
  project_health: '项目健康',
  orch_run: '编排任务',
};

/**
 * 批量通知聚合：同一轮轮询中同 kind 的条目 ≥ 阈值时合成一条摘要，
 * 阈值以下原样返回（不改变既有逐条推送的手感）。
 */
export function aggregateNotificationItems(
  items: PendingNotificationItem[],
): PendingNotificationItem[] {
  const groups = new Map<string, PendingNotificationItem[]>();
  for (const item of items) {
    const key = typeof item.kind === 'string' && item.kind.length > 0 ? item.kind : 'unknown';
    const group = groups.get(key);
    if (group) {
      group.push(item);
    } else {
      groups.set(key, [item]);
    }
  }

  const result: PendingNotificationItem[] = [];
  for (const [kind, group] of groups) {
    if (group.length < NOTIFICATION_AGGREGATE_THRESHOLD) {
      result.push(...group);
      continue;
    }
    const label = KIND_LABELS[kind] ?? '后台';
    const titles = group
      .slice(0, 3)
      .map((item) => item.title)
      .filter((title): title is string => typeof title === 'string' && title.length > 0);
    result.push({
      kind,
      status: 'digest',
      title: `📬 ${group.length} 条${label}通知`,
      body: titles.join('\n'),
    });
  }
  return result;
}

/**
 * 启动轮询器；返回停止函数。
 *
 * - `isEnabled()` 为 false 时跳过整轮（连请求都不发）。
 * - 上一轮未完成时跳过本轮，避免慢后端下堆积并发请求。
 * - 任何拉取/通知异常都只记日志，不中断轮询。
 */
export function startSchedulerNotificationPoller(
  deps: SchedulerNotificationPollerDeps,
): () => void {
  const intervalMs = deps.intervalMs ?? SCHEDULER_NOTIFICATION_POLL_MS;
  let busy = false;

  const tick = async (): Promise<void> => {
    if (busy || !deps.isEnabled()) return;
    busy = true;
    try {
      const payload = await deps.fetchPending();
      const items = collectNotificationItems(payload);
      // Phase 2 批次 2d: 静默窗口内的条目不展示、不回执（延后到窗口结束补发）。
      const deferredOutboxIds = new Set<string>();
      const visible: PendingNotificationItem[] = [];
      for (const item of items) {
        if (deps.shouldDefer?.(item, payload)) {
          if (item.outbox_id) deferredOutboxIds.add(item.outbox_id);
          continue;
        }
        // Phase 1: 按 kind 门控（off_peak_task 独立开关）；被跳过也照常回执。
        if (deps.shouldNotify && !deps.shouldNotify(item)) continue;
        visible.push(item);
      }
      for (const item of aggregateNotificationItems(visible)) {
        deps.notify(item);
        // fire-and-forget 外发；deliver 内部自行隔离异常
        deps.deliver?.(item);
      }
      // TEC M0.8: 回执本次拉到的所有 outbox 条目 —— 不回执会被反复重投。
      // 即使因无标题被过滤，也要回执；静默延后的条目除外（等窗口结束补发）。
      const outboxIds = collectOutboxIds(payload).filter((id) => !deferredOutboxIds.has(id));
      if (outboxIds.length > 0 && deps.ack) {
        try {
          await deps.ack(outboxIds);
        } catch (ackErr) {
          deps.log?.('scheduler-notifications: ack failed', {
            error: String(ackErr),
            count: outboxIds.length,
          });
        }
      }
    } catch (err) {
      deps.log?.('scheduler-notifications: poll failed', { error: String(err) });
    } finally {
      busy = false;
    }
  };

  const timer = setInterval(() => {
    void tick();
  }, intervalMs);
  // Node 定时器不应阻止进程退出。
  (timer as unknown as { unref?: () => void }).unref?.();

  return () => clearInterval(timer);
}
