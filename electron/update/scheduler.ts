// electron/update/scheduler.ts
import { logger } from '../logger';
import type { UpdateManager } from '../updateManager';

export const DEFAULT_INITIAL_DELAY_MS = 60_000;
const HOUR_MS = 60 * 60 * 1000;
/** Node setTimeout 上限 (2^31 - 1 ms)；超出会溢出为 1ms 并触发检查循环。 */
const MAX_TIMEOUT_MS = 2_147_483_647;

export interface UpdateSchedulerOptions {
  /** Delay before the first automatic check after start() (default 60s). */
  initialDelayMs?: number;
}

/**
 * 2026-12-22: periodic update-check scheduler (main process).
 *
 * - start(): first check after `initialDelayMs`, then every
 *   `config.checkIntervalHours` hours.
 * - `checkIntervalHours <= 0` disables the scheduler entirely.
 * - reschedule(): re-arms the timer after config mutations (UpdateManager
 *   fires onConfigChange on setStrategy/setChannel/setConfigPatch).
 * - Failures are logged, never thrown — an offline machine must not produce
 *   error dialogs.
 */
export class UpdateScheduler {
  private updateManager: UpdateManager;
  private initialDelayMs: number;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private unsubscribeConfig: (() => void) | null = null;
  private started = false;
  private generation = 0;

  constructor(updateManager: UpdateManager, opts: UpdateSchedulerOptions = {}) {
    this.updateManager = updateManager;
    this.initialDelayMs = opts.initialDelayMs ?? DEFAULT_INITIAL_DELAY_MS;
  }

  async start(): Promise<void> {
    this.stop();
    this.started = true;
    this.unsubscribeConfig = this.updateManager.onConfigChange(() => {
      void this.reschedule();
    });
    if ((await this.nextDelayMs()) <= 0) return; // checkIntervalHours <= 0: disabled
    await this.arm(this.initialDelayMs);
  }

  /** Re-arm the timer using the persisted config (no initial delay). */
  async reschedule(): Promise<void> {
    if (!this.started) return;
    this.generation += 1;
    this.clearTimer();
    const delayMs = await this.nextDelayMs();
    if (delayMs <= 0) return;
    await this.arm(delayMs);
  }

  stop(): void {
    this.started = false;
    this.generation += 1;
    this.clearTimer();
    this.unsubscribeConfig?.();
    this.unsubscribeConfig = null;
  }

  private async nextDelayMs(): Promise<number> {
    const config = await this.updateManager.getConfig();
    const hours = config.checkIntervalHours;
    return Number.isFinite(hours) && hours > 0 ? hours * HOUR_MS : 0;
  }

  private async arm(delayMs: number): Promise<void> {
    this.clearTimer();
    if (!this.started) return;
    const generation = this.generation;
    const chunk = Math.min(delayMs, MAX_TIMEOUT_MS);
    this.timer = setTimeout(() => {
      if (!this.started || generation !== this.generation) return;
      if (delayMs > chunk) {
        // 超长间隔分段重排（不提前检查、不溢出成 1ms 循环）。
        void this.arm(delayMs - chunk);
        return;
      }
      void this.fire(generation);
    }, chunk);
    // Never keep the app alive just for an update check.
    const maybeUnref = this.timer as unknown as { unref?: () => void };
    maybeUnref.unref?.();
  }

  private async fire(generation: number): Promise<void> {
    this.timer = null;
    if (!this.started || generation !== this.generation) return;
    try {
      await this.updateManager.checkForUpdates();
    } catch (err) {
      logger.warn('update scheduler: automatic check failed', { error: String(err) });
    }
    if (!this.started || generation !== this.generation) return;
    const delayMs = await this.nextDelayMs();
    if (delayMs <= 0) return;
    await this.arm(delayMs);
  }

  private clearTimer(): void {
    if (this.timer) {
      clearTimeout(this.timer);
      this.timer = null;
    }
  }
}
