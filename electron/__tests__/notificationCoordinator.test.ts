/**
 * notificationCoordinator — 主进程统一通知协调器（P2-Z）。
 *
 * 覆盖四件事：
 *   1. dedupeKey TTL 去重（含 per-request 窗口覆盖与容量驱逐）
 *   2. 主窗口聚焦抑制 + allowWhenFocused 豁免
 *   3. 子代理在跑抑制 session_done（不影响 failed 等其他 kind）
 *   4. 按 kind 声音档 → display 的 silent 布尔
 */
import { describe, expect, it, vi } from 'vitest';

import {
  createNotificationCoordinator,
  DEFAULT_DEDUPE_WINDOW_MS,
  MAX_DEDUPE_KEYS,
  resolveSoundTier,
  type CoordinatorDisplayArgs,
  type NotificationCoordinatorDeps,
} from '../notificationCoordinator';

function makeDeps(overrides: Partial<NotificationCoordinatorDeps> = {}) {
  let clock = 1_000_000;
  const displayed: CoordinatorDisplayArgs[] = [];
  const deps = {
    isSupported: vi.fn(() => true),
    isWindowFocused: vi.fn(() => false),
    display: vi.fn((args: CoordinatorDisplayArgs) => {
      displayed.push(args);
    }),
    now: vi.fn(() => clock),
    log: vi.fn(),
    ...overrides,
  } satisfies NotificationCoordinatorDeps;
  return {
    deps,
    displayed,
    advance: (ms: number) => {
      clock += ms;
    },
  };
}

describe('resolveSoundTier', () => {
  it('按 kind 映射三档声音，未知 kind 回退 normal', () => {
    expect(resolveSoundTier('approval_request')).toBe('urgent');
    expect(resolveSoundTier('orch_run_failed')).toBe('urgent');
    expect(resolveSoundTier('session_done')).toBe('normal');
    expect(resolveSoundTier('scheduled_task')).toBe('normal');
    expect(resolveSoundTier('digest')).toBe('silent');
    expect(resolveSoundTier('background_task')).toBe('silent');
    expect(resolveSoundTier('some_unknown_kind')).toBe('normal');
  });
});

describe('notify 基础展示', () => {
  it('支持平台 + 未聚焦 + 新键 → display 一次且按档静音', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);

    const r1 = c.notify({
      kind: 'session_done',
      dedupeKey: 'session:s1:done',
      title: '会话完成',
      body: '你好',
    });
    expect(r1).toEqual({ shown: true });
    expect(displayed).toHaveLength(1);
    expect(displayed[0]).toMatchObject({ title: '会话完成', body: '你好', silent: false });

    const r2 = c.notify({
      kind: 'digest',
      dedupeKey: 'digest:goal:1',
      title: '摘要',
      body: 'x',
    });
    expect(r2.shown).toBe(true);
    expect(displayed[1].silent).toBe(true);
  });

  it('body 缺省为空串，onClick 透传给 display', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);
    const onClick = vi.fn();
    c.notify({ kind: 'goal', dedupeKey: 'k1', title: 'T', onClick });
    expect(displayed[0].body).toBe('');
    expect(displayed[0].onClick).toBe(onClick);
  });

  it('request.sound 可覆盖 kind 默认档', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);
    c.notify({
      kind: 'session_done',
      dedupeKey: 'k2',
      title: 'T',
      sound: 'silent',
    });
    expect(displayed[0].silent).toBe(true);
  });

  it('平台不支持通知时跳过（reason=unsupported），不占用 dedupe 键', () => {
    const { deps, displayed } = makeDeps({ isSupported: vi.fn(() => false) });
    const c = createNotificationCoordinator(deps);
    const r = c.notify({ kind: 'goal', dedupeKey: 'k3', title: 'T' });
    expect(r).toEqual({ shown: false, reason: 'unsupported' });
    expect(displayed).toHaveLength(0);
  });
});

describe('dedupeKey TTL 去重', () => {
  it('窗口内同键第二次被抑制，窗口过后恢复展示', () => {
    const { deps, displayed, advance } = makeDeps();
    const c = createNotificationCoordinator(deps);
    const req = { kind: 'goal', dedupeKey: 'goal:g1', title: 'T' };

    expect(c.notify(req).shown).toBe(true);
    advance(DEFAULT_DEDUPE_WINDOW_MS - 1);
    expect(c.notify(req)).toEqual({ shown: false, reason: 'dedupe' });
    expect(displayed).toHaveLength(1);

    advance(1);
    expect(c.notify(req).shown).toBe(true);
    expect(displayed).toHaveLength(2);
  });

  it('不同键互不影响', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);
    c.notify({ kind: 'goal', dedupeKey: 'a', title: 'T' });
    c.notify({ kind: 'goal', dedupeKey: 'b', title: 'T' });
    expect(displayed).toHaveLength(2);
  });

  it('per-request dedupeWindowMs 覆盖默认 TTL', () => {
    const { deps, displayed, advance } = makeDeps();
    const c = createNotificationCoordinator(deps);
    const req = { kind: 'session_done', dedupeKey: 's:1', title: 'T', dedupeWindowMs: 3_000 };

    expect(c.notify(req).shown).toBe(true);
    advance(2_999);
    expect(c.notify(req).reason).toBe('dedupe');
    advance(1);
    expect(c.notify(req).shown).toBe(true);
    expect(displayed).toHaveLength(2);
  });

  it('被聚焦抑制的键仍被占用：窗口内重复请求判 dedupe 而非反复聚焦判定', () => {
    const { deps, displayed } = makeDeps({ isWindowFocused: vi.fn(() => true) });
    const c = createNotificationCoordinator(deps);
    const req = { kind: 'goal', dedupeKey: 'g-focus', title: 'T' };
    expect(c.notify(req)).toEqual({ shown: false, reason: 'focused' });
    expect(c.notify(req)).toEqual({ shown: false, reason: 'dedupe' });
    expect(displayed).toHaveLength(0);
  });

  it('dedupe 记忆超过上限时驱逐最旧键', () => {
    const { deps } = makeDeps();
    const c = createNotificationCoordinator(deps);
    for (let i = 0; i < MAX_DEDUPE_KEYS; i += 1) {
      c.notify({ kind: 'goal', dedupeKey: `old-${i}`, title: 'T' });
    }
    // 超限插入驱逐最旧键 old-0
    expect(c.notify({ kind: 'goal', dedupeKey: 'newest', title: 'T' }).shown).toBe(true);
    expect(c.notify({ kind: 'goal', dedupeKey: 'old-0', title: 'T' }).shown).toBe(true);
    // 最近插入的仍在窗口内
    expect(c.notify({ kind: 'goal', dedupeKey: 'newest', title: 'T' }).reason).toBe('dedupe');
  });

  it('reset 清空 dedupe 记忆', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);
    const req = { kind: 'goal', dedupeKey: 'g-reset', title: 'T' };
    c.notify(req);
    c.reset();
    expect(c.notify(req).shown).toBe(true);
    expect(displayed).toHaveLength(2);
  });
});

describe('窗口聚焦抑制', () => {
  it('主窗口聚焦时普通通知被抑制（reason=focused）', () => {
    const { deps, displayed } = makeDeps({ isWindowFocused: vi.fn(() => true) });
    const c = createNotificationCoordinator(deps);
    const r = c.notify({ kind: 'orch_run_completed', dedupeKey: 'run:1', title: 'T' });
    expect(r).toEqual({ shown: false, reason: 'focused' });
    expect(displayed).toHaveLength(0);
    expect(deps.log).toHaveBeenCalled();
  });

  it('urgent 档同样受聚焦抑制（审批对话框 in-app 已可见）', () => {
    const { deps } = makeDeps({ isWindowFocused: vi.fn(() => true) });
    const c = createNotificationCoordinator(deps);
    const r = c.notify({ kind: 'approval_request', dedupeKey: 'ap:1', title: 'T' });
    expect(r).toEqual({ shown: false, reason: 'focused' });
  });

  it('allowWhenFocused 显式豁免聚焦抑制（S8 会话通知）', () => {
    const { deps, displayed } = makeDeps({ isWindowFocused: vi.fn(() => true) });
    const c = createNotificationCoordinator(deps);
    const r = c.notify({
      kind: 'session_done',
      dedupeKey: 'session:s1:done',
      title: 'T',
      allowWhenFocused: true,
    });
    expect(r.shown).toBe(true);
    expect(displayed).toHaveLength(1);
  });
});

describe('子代理在跑抑制父完成通知', () => {
  it('session_done + activeSubagents>0 → 抑制（reason=subagents-running）', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);
    const r = c.notify({
      kind: 'session_done',
      dedupeKey: 'session:s1:done',
      title: '已完成',
      activeSubagents: 2,
    });
    expect(r).toEqual({ shown: false, reason: 'subagents-running' });
    expect(displayed).toHaveLength(0);
    expect(deps.log).toHaveBeenCalled();
  });

  it('session_done + activeSubagents=0 或缺省 → 正常展示', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);
    expect(
      c.notify({ kind: 'session_done', dedupeKey: 's:1', title: 'T', activeSubagents: 0 }).shown,
    ).toBe(true);
    expect(c.notify({ kind: 'session_done', dedupeKey: 's:2', title: 'T' }).shown).toBe(true);
    expect(displayed).toHaveLength(2);
  });

  it('只抑制 session_done：session_failed 即使有子代理在跑也展示', () => {
    const { deps, displayed } = makeDeps();
    const c = createNotificationCoordinator(deps);
    expect(
      c.notify({ kind: 'session_failed', dedupeKey: 's:3', title: 'T', activeSubagents: 2 }).shown,
    ).toBe(true);
    expect(displayed).toHaveLength(1);
  });

  it('被抑制的键仍被占用：同键窗口内重复请求判 dedupe', () => {
    const { deps } = makeDeps();
    const c = createNotificationCoordinator(deps);
    const req = {
      kind: 'session_done',
      dedupeKey: 's:4',
      title: 'T',
      activeSubagents: 1,
      dedupeWindowMs: 3_000,
    };
    expect(c.notify(req).reason).toBe('subagents-running');
    expect(c.notify(req).reason).toBe('dedupe');
  });
});
