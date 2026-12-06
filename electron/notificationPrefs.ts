// electron/notificationPrefs.ts
//
// 通知偏好持久化（2026-11-05）。
//
// 主进程无 SQLite 依赖——沿用 closeToTray / pet-config 的 JSON 文件先例：
// <userData>/sage-notification-prefs.json（dev = <cwd>/data/）。
// main.ts 在发 OS 通知前读取本模块维护的内存态；设置页通过 IPC 读写。
//
// 两个开关：
//   enabled          —— 全局通知总开关（会话完成/失败、审批等待）
//   backgroundTasks  —— 后台任务通知（定时任务触发、待办提醒、子代理完成）
//   offPeakTasks     —— 闲时任务终态通知（Phase 1 独立开关）

import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export interface NotificationPrefs {
  enabled: boolean;
  backgroundTasks: boolean;
  /** Phase 1: 闲时任务终态通知（off_peak_task）。 */
  offPeakTasks: boolean;
  /** Phase 2 批次 2d: 夜间静默（22:00–08:00 不打扰，窗口后补发）。 */
  quietHoursEnabled: boolean;
  /** 2026-11-06 Phase 3: 通用 Webhook（JSON POST），空 = 关闭。 */
  webhookUrl: string;
  /** 2026-11-06 Phase 3: Slack Incoming Webhook，空 = 关闭。 */
  slackWebhookUrl: string;
  /** 2026-11-06 Phase 4: Webhook HMAC 签名密钥，空 = 不签名。 */
  webhookSecret: string;
}

export const DEFAULT_NOTIFICATION_PREFS: NotificationPrefs = {
  enabled: true,
  backgroundTasks: true,
  offPeakTasks: true,
  quietHoursEnabled: false,
  webhookUrl: '',
  slackWebhookUrl: '',
  webhookSecret: '',
};

/** Phase 2 批次 2d: 夜间静默窗口（本地时间，含起不含止）：22:00–08:00。 */
export const QUIET_HOURS_START_HOUR = 22;
export const QUIET_HOURS_END_HOUR = 8;

/** 当前是否处于夜间静默窗口（仅开关开启时生效；可注入 now 便于单测）。 */
export function isWithinQuietHours(
  prefs: Pick<NotificationPrefs, 'quietHoursEnabled'>,
  now: Date = new Date(),
): boolean {
  if (!prefs.quietHoursEnabled) return false;
  const hour = now.getHours();
  return hour >= QUIET_HOURS_START_HOUR || hour < QUIET_HOURS_END_HOUR;
}

export function getNotificationPrefsPath(
  isPackaged: boolean,
  userDataPath: string,
  cwd: string,
): string {
  if (isPackaged) return join(userDataPath, 'sage-notification-prefs.json');
  return join(cwd, 'data', 'sage-notification-prefs.json');
}

export function readNotificationPrefs(path: string): NotificationPrefs {
  try {
    const raw = readFileSync(path, 'utf-8');
    const parsed = JSON.parse(raw) as Partial<NotificationPrefs>;
    // 缺字段按默认开启处理：升级用户不会被静默静音。
    return {
      enabled: parsed.enabled !== false,
      backgroundTasks: parsed.backgroundTasks !== false,
      offPeakTasks: parsed.offPeakTasks !== false,
      // 静默是"更安静"的选择：缺字段按关闭处理（不改变既有提醒行为）。
      quietHoursEnabled: parsed.quietHoursEnabled === true,
      webhookUrl: typeof parsed.webhookUrl === 'string' ? parsed.webhookUrl : '',
      slackWebhookUrl: typeof parsed.slackWebhookUrl === 'string' ? parsed.slackWebhookUrl : '',
      webhookSecret: typeof parsed.webhookSecret === 'string' ? parsed.webhookSecret : '',
    };
  } catch {
    // 文件不存在/JSON 损坏 → 默认开（保持既有"默认提醒"预期）
    return { ...DEFAULT_NOTIFICATION_PREFS };
  }
}

export function writeNotificationPrefs(path: string, prefs: NotificationPrefs): void {
  writeFileSync(path, JSON.stringify(prefs), 'utf-8');
}
