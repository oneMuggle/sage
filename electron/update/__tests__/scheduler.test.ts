// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('electron', () => ({
  app: { getPath: () => '/tmp/sage-scheduler-test', getVersion: () => '1.0.0' },
}));

import { UpdateScheduler } from '../../../electron/update/scheduler';

const HOUR_MS = 60 * 60 * 1000;

function makeManager(opts: { hours?: number; checkImpl?: () => Promise<unknown> } = {}) {
  let hours = opts.hours ?? 24;
  const listeners = new Set<() => void>();
  return {
    getConfig: vi.fn(async () => ({ checkIntervalHours: hours })),
    checkForUpdates: vi.fn(opts.checkImpl ?? (async () => ({ updateAvailable: false }))),
    onConfigChange: vi.fn((listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    }),
    __setHours(next: number) {
      hours = next;
    },
    __emitConfigChange() {
      for (const listener of listeners) listener();
    },
  };
}

describe('UpdateScheduler', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('runs the first check only after the initial delay', async () => {
    const manager = makeManager();
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();

    expect(manager.checkForUpdates).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(999);
    expect(manager.checkForUpdates).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);
    scheduler.stop();
  });

  it('re-arms every checkIntervalHours after a check', async () => {
    const manager = makeManager({ hours: 2 });
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();

    await vi.advanceTimersByTimeAsync(1000);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(2 * HOUR_MS - 1);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(2);
    scheduler.stop();
  });

  it('does nothing when checkIntervalHours <= 0', async () => {
    const manager = makeManager({ hours: 0 });
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();

    await vi.advanceTimersByTimeAsync(48 * HOUR_MS);
    expect(manager.checkForUpdates).not.toHaveBeenCalled();
    scheduler.stop();
  });

  it('re-arms with the new interval when config changes', async () => {
    const manager = makeManager({ hours: 24 });
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();

    await vi.advanceTimersByTimeAsync(1000);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);

    // User shortens the interval to 1h after the first check.
    manager.__setHours(1);
    manager.__emitConfigChange();
    await vi.advanceTimersByTimeAsync(HOUR_MS);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(2);
    scheduler.stop();
  });

  it('stops scheduling when the interval is disabled via config change', async () => {
    const manager = makeManager({ hours: 1 });
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();

    await vi.advanceTimersByTimeAsync(1000);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);

    manager.__setHours(0);
    manager.__emitConfigChange();
    await vi.advanceTimersByTimeAsync(10 * HOUR_MS);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);
    scheduler.stop();
  });

  it('swallows check failures and keeps scheduling', async () => {
    const manager = makeManager({
      hours: 1,
      checkImpl: async () => {
        throw new Error('offline');
      },
    });
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();

    await vi.advanceTimersByTimeAsync(1000);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(HOUR_MS);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(2);
    scheduler.stop();
  });

  it('chunks delays beyond the setTimeout maximum instead of overflowing to 1ms', async () => {
    const MAX_TIMEOUT_MS = 2_147_483_647;
    const hours = 800; // 2,880,000,000 ms > MAX_TIMEOUT_MS
    const manager = makeManager({ hours });
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();

    await vi.advanceTimersByTimeAsync(1000);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);

    // First chunk elapses — must NOT fire a check yet.
    await vi.advanceTimersByTimeAsync(MAX_TIMEOUT_MS);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(1);

    // Remaining chunk completes the full 800h delay → second check fires.
    await vi.advanceTimersByTimeAsync(hours * HOUR_MS - MAX_TIMEOUT_MS);
    expect(manager.checkForUpdates).toHaveBeenCalledTimes(2);
    scheduler.stop();
  });

  it('stop() cancels pending timers and unsubscribes from config changes', async () => {
    const manager = makeManager({ hours: 1 });
    const scheduler = new UpdateScheduler(manager as never, { initialDelayMs: 1000 });
    await scheduler.start();
    scheduler.stop();

    await vi.advanceTimersByTimeAsync(10 * HOUR_MS);
    expect(manager.checkForUpdates).not.toHaveBeenCalled();

    manager.__emitConfigChange();
    await vi.advanceTimersByTimeAsync(10 * HOUR_MS);
    expect(manager.checkForUpdates).not.toHaveBeenCalled();
  });
});
