// electron/notificationCoordinator.ts
//
// 主进程统一通知协调器（P2-Z，2026-12-17；round5 批次 D · 调用展示对标）。
//
// 此前四条 OS 通知路径（outbox 轮询器 / 会话通知 / 审批通知 / 反馈回复）各自
// 直连 `new Notification`，共享策略缺失：outbox at-least-once 重投会重复弹、
// 不看窗口聚焦、恒定 `silent:false`、后台子代理仍在跑时也弹父「已完成」。
// 本模块是唯一决策点：
//   1. dedupeKey TTL 去重（默认 30s，可按请求覆盖）——同键只展示一次；
//   2. 主窗口聚焦抑制（用户在场，in-app 已可见；allowWhenFocused 可豁免）；
//   3. 子代理在跑抑制父完成通知（session_done 且 activeSubagents > 0）；
//   4. 按 kind 声音档（urgent / normal / silent → Electron silent 布尔）。
//
// 纯函数 + 注入（时钟 / 窗口聚焦状态 / 展示器），不直接 import electron，便于
// 单测；对标 ZCode desktopNotifications / hermes notification-ipc 的主进程去重器。

export type NotificationSoundTier = 'urgent' | 'normal' | 'silent';

/** 默认 dedupe TTL 窗口：同键 30s 内只展示一次（覆盖 outbox 4s 轮询重投）。 */
export const DEFAULT_DEDUPE_WINDOW_MS = 30_000;

/** dedupe 记忆上限：超过后驱逐最旧键，防止病态键空间下 Map 无界增长。 */
export const MAX_DEDUPE_KEYS = 200;

/**
 * 按 kind 的声音档映射；未知 kind 回退 normal。
 * urgent 与 normal 在 Electron 层当前都出声（silent:false），分档保留给
 * 平台专属提示音/遥测后续细分；silent 一律静音（silent:true）。
 */
export const KIND_SOUND_TIERS: Readonly<Record<string, NotificationSoundTier>> = {
  // urgent：需要用户立刻处理/知晓（审批等待、失败）
  approval_request: 'urgent',
  orch_run_awaiting_approval: 'urgent',
  orch_run_failed: 'urgent',
  session_failed: 'urgent',
  // normal：常规完成/提醒
  session_done: 'normal',
  session_approval: 'normal',
  orch_run_completed: 'normal',
  orch_run_cancelled: 'normal',
  orch_run_stalled: 'normal',
  scheduled_task: 'normal',
  todo_reminder: 'normal',
  goal: 'normal',
  feedback_reply: 'normal',
  // silent：摘要/后台型（不发声）
  digest: 'silent',
  background_task: 'silent',
  off_peak_task: 'silent',
  project_health: 'silent',
  orch_run_updated: 'silent',
  evolution_task: 'silent',
};

export function resolveSoundTier(kind: string): NotificationSoundTier {
  return KIND_SOUND_TIERS[kind] ?? 'normal';
}

/**
 * session_done 在存在运行中子代理时抑制 —— 后台派发
 * （dispatch_subagents(background=true)）尚未收敛，此时弹「已完成」会误导。
 */
export const SUBAGENT_SUPPRESSED_KINDS: ReadonlySet<string> = new Set(['session_done']);

export interface NotificationRequest {
  /** 通知种类（outbox kind / session_done / approval_request / feedback_reply …）。 */
  kind: string;
  /** 幂等键：TTL 窗口内同键只展示一次。 */
  dedupeKey: string;
  title: string;
  body?: string;
  /** 覆盖 kind 默认声音档。 */
  sound?: NotificationSoundTier;
  /** 覆盖默认 dedupe TTL。 */
  dedupeWindowMs?: number;
  /** session_done 用：该会话仍在跑的子代理数（>0 抑制父完成通知）。 */
  activeSubagents?: number;
  /** 主窗口聚焦时仍展示（S8 会话通知保留 renderer 判定语义）。 */
  allowWhenFocused?: boolean;
  /** 点击回调；由 main 的 display 绑定到 Notification。 */
  onClick?: () => void;
}

export type NotificationSuppressionReason =
  | 'unsupported'
  | 'dedupe'
  | 'subagents-running'
  | 'focused';

export interface NotificationResult {
  shown: boolean;
  reason?: NotificationSuppressionReason;
}

export interface CoordinatorDisplayArgs {
  title: string;
  body: string;
  silent: boolean;
  onClick?: () => void;
}

export interface NotificationCoordinatorDeps {
  isSupported: () => boolean;
  isWindowFocused: () => boolean;
  display: (args: CoordinatorDisplayArgs) => void;
  now?: () => number;
  log?: (event: string, details?: Record<string, unknown>) => void;
}

export interface NotificationCoordinator {
  notify: (req: NotificationRequest) => NotificationResult;
  /** 清空 dedupe 记忆（测试/更换会话窗口场景）。 */
  reset: () => void;
}

interface DedupeEntry {
  firstSeenAt: number;
  windowMs: number;
}

export function createNotificationCoordinator(
  deps: NotificationCoordinatorDeps,
): NotificationCoordinator {
  const now = deps.now ?? (() => Date.now());
  // 插入序 = 首见序（Map 保序），容量超限时从头部驱逐最旧键。
  const seen = new Map<string, DedupeEntry>();

  const pruneExpired = (nowMs: number): void => {
    for (const [key, entry] of seen) {
      if (nowMs - entry.firstSeenAt >= entry.windowMs) {
        seen.delete(key);
      }
    }
  };

  /** 首次见到 key 返回 true（占用成功）；窗口内重复返回 false。 */
  const claimDedupeKey = (key: string, windowMs: number, nowMs: number): boolean => {
    pruneExpired(nowMs);
    if (seen.has(key)) return false;
    seen.set(key, { firstSeenAt: nowMs, windowMs });
    while (seen.size > MAX_DEDUPE_KEYS) {
      const oldest = seen.keys().next().value;
      if (oldest === undefined) break;
      seen.delete(oldest);
    }
    return true;
  };

  return {
    notify(req: NotificationRequest): NotificationResult {
      if (!deps.isSupported()) {
        return { shown: false, reason: 'unsupported' };
      }

      // 去重键在聚焦/子代理抑制之前占用：同一事件即使本轮被抑制，窗口内
      // 也不会在下一轮轮询里反复判定/重弹。
      const at = now();
      const windowMs = req.dedupeWindowMs ?? DEFAULT_DEDUPE_WINDOW_MS;
      if (!claimDedupeKey(req.dedupeKey, windowMs, at)) {
        return { shown: false, reason: 'dedupe' };
      }

      if (SUBAGENT_SUPPRESSED_KINDS.has(req.kind) && (req.activeSubagents ?? 0) > 0) {
        deps.log?.('notification: suppressed (subagents running)', {
          kind: req.kind,
          activeSubagents: req.activeSubagents,
        });
        return { shown: false, reason: 'subagents-running' };
      }

      if (!req.allowWhenFocused && deps.isWindowFocused()) {
        deps.log?.('notification: suppressed (window focused)', { kind: req.kind });
        return { shown: false, reason: 'focused' };
      }

      const tier = req.sound ?? resolveSoundTier(req.kind);
      deps.display({
        title: req.title,
        body: req.body ?? '',
        silent: tier === 'silent',
        ...(req.onClick ? { onClick: req.onClick } : {}),
      });
      return { shown: true };
    },

    reset(): void {
      seen.clear();
    },
  };
}
