// electron/orchNotifications.ts
//
// 待展示通知 → OS 通知 + 点击深链（M4.3a, 2026-11-23；P2-Z 改走通知协调器）。
//
// 职责边界：**只**负责"把一条待展示通知翻译成协调器请求（kind / 声音档 /
// 去重键 / 点击深链回调）"。通知从哪来（轮询器 / 队列）不归这里管，展示判定
// （去重 / 聚焦抑制 / 声音档）统一在 notificationCoordinator.ts。
//
// 深链：编排类通知带 run_id（可选 task_id），点击时聚焦窗口并回发
// 'sage:event:orch-notify-click'；渲染进程据此深链到任务中心。
// 其余队列（定时任务 / 待办 / 后台任务 / 目标 / 项目健康）没有深链
// 锚点，点击行为与 M4.3a 之前保持一致（仅展示）。
//
// 窗口句柄由调用方注入（main.ts 传 () => mainWindow）—— 本模块不持有
// 全局窗口，便于单测。

import type { BrowserWindow } from 'electron';

import type { NotificationCoordinator, NotificationResult } from './notificationCoordinator';
import type { PendingNotificationItem } from './schedulerNotifications';

/** 点击通知后回发给渲染进程的深链锚点。 */
export interface OrchNotifyClickTarget {
  sessionId: string;
  runId: string;
  taskId: string;
}

/** 主进程回发的 IPC 事件名（渲染进程 listen 用；preload 走通用 sage:event:* 通道）。 */
export const ORCH_NOTIFY_CLICK_EVENT = 'sage:event:orch-notify-click';

/** v56 goal-lifecycle：闲时目标通知点击事件（渲染进程导航 /goals/{goalId}）。 */
export const GOAL_NOTIFY_CLICK_EVENT = 'sage:event:goal-notify-click';

/** 闲时目标通知点击载荷。 */
export interface GoalNotifyClickTarget {
  goalId: string;
}

/** 通知标题 / 正文的截断上限（与 M4.3a 之前的内联实现一致）。 */
const TITLE_MAX_CHARS = 120;
const BODY_MAX_CHARS = 200;

/** 由通知条目解析点击深链锚点。 */
export function toClickTarget(item: PendingNotificationItem): OrchNotifyClickTarget {
  return {
    sessionId: item.session_id ?? '',
    runId: item.run_id ?? '',
    taskId: item.task_id ?? '',
  };
}

/** 通知条目 → 协调器 kind：聚合摘要统一为 digest（静音档），其余取 outbox kind。 */
export function resolveOutboxNotificationKind(item: PendingNotificationItem): string {
  if (item.status === 'digest') return 'digest';
  return typeof item.kind === 'string' && item.kind.length > 0 ? item.kind : 'unknown';
}

/**
 * 通知条目 → 协调器幂等键。
 * 带 outbox_id 的条目（at-least-once 重投单元）按 outbox_id 去重 —— ack 失败
 * 后下轮重投不再重复弹窗；聚合摘要无 outbox_id，按 kind + 标题去重。
 */
export function resolveOutboxDedupeKey(item: PendingNotificationItem, kind: string): string {
  if (typeof item.outbox_id === 'string' && item.outbox_id.length > 0) {
    return `outbox:${item.outbox_id}`;
  }
  return `outbox:${kind}:${item.title ?? ''}`;
}

/**
 * 展示一条待展示通知；编排类通知带点击深链。
 *
 * 展示判定（平台支持 / 去重 / 窗口聚焦抑制 / 声音档）由协调器统一裁决；
 * getWindow 由调用方注入 —— 本模块不持有全局窗口引用，便于单测。
 */
export function showPendingNotification(
  item: PendingNotificationItem,
  getWindow: () => BrowserWindow | null,
  coordinator: NotificationCoordinator,
): NotificationResult {
  const kind = resolveOutboxNotificationKind(item);
  const title = (item.title ?? '').slice(0, TITLE_MAX_CHARS);
  const body = (item.body ?? '').slice(0, BODY_MAX_CHARS);

  // 只有带 run_id 的编排通知才有深链；v56 起带 goal_id 的闲时目标通知
  // 点击深链到 /goals/{goalId}；其余队列保持"仅展示"语义。
  let onClick: (() => void) | undefined;
  if (item.run_id) {
    const target = toClickTarget(item);
    onClick = () => {
      const win = getWindow();
      if (!win || win.isDestroyed()) return;
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
      win.webContents.send(ORCH_NOTIFY_CLICK_EVENT, target);
    };
  } else if (item.goal_id) {
    const goalTarget: GoalNotifyClickTarget = { goalId: item.goal_id };
    onClick = () => {
      const win = getWindow();
      if (!win || win.isDestroyed()) return;
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
      win.webContents.send(GOAL_NOTIFY_CLICK_EVENT, goalTarget);
    };
  }

  return coordinator.notify({
    kind,
    dedupeKey: resolveOutboxDedupeKey(item, kind),
    title,
    body,
    ...(onClick ? { onClick } : {}),
  });
}
