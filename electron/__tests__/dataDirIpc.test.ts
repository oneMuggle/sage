// electron/__tests__/dataDirIpc.test.ts
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('electron', () => ({
  app: {
    isPackaged: false,
    getPath: vi.fn((name: string) => {
      if (name === 'userData') return '/mock/electron/userData';
      if (name === 'appData') return '/mock/electron/appData';
      throw new Error(`unexpected getPath(${name}) in test`);
    }),
    setPath: vi.fn(),
  },
}));

import {
  registerDataDirIpc,
  type DataDirAppLike,
  type DataDirIpcDeps,
  type DataDirState,
} from '../dataDirIpc';
import { MigrationTargetNotEmptyError, type MigrationResult } from '../userDataMigration';

const WIN_DEFAULT = 'C:\\Users\\u\\AppData\\Roaming\\Sage';
const WIN_ENV = {
  USERPROFILE: 'C:\\Users\\u',
  WINDIR: 'C:\\Windows',
  PROGRAMFILES: 'C:\\Program Files',
} as NodeJS.ProcessEnv;

const trustedSender = { id: 'trusted' };
const event = { sender: trustedSender } as unknown as Parameters<
  NonNullable<ReturnType<typeof registerDataDirIpc>> extends never ? never : never
>;

type Handler = (evt: unknown, ...args: unknown[]) => unknown;

function setup(overrides: Partial<DataDirIpcDeps> = {}) {
  const handlers = new Map<string, Handler>();
  const ipcMain = {
    handle: (ch: string, h: Handler) => handlers.set(ch, h),
    removeHandler: (ch: string) => handlers.delete(ch),
  };
  const opts: { app: DataDirAppLike } = {
    app: {
      isPackaged: true,
      getPath: (name: 'userData' | 'appData'): string =>
        name === 'userData' ? WIN_DEFAULT : 'C:\\Users\\u\\AppData\\Roaming',
      getAppPath: () => 'C:\\Apps\\Sage\\resources\\app.asar',
    },
  };
  const deps: DataDirIpcDeps = {
    isTrustedRenderer: (sender) => sender === (trustedSender as never),
    getApp: () => opts.app,
    env: { ...WIN_ENV },
    platform: 'win32',
    homedir: () => 'C:\\Users\\u',
    defaultUserDataDir: () => WIN_DEFAULT,
    writePointer: vi.fn(),
    ...overrides,
  };
  const cleanup = registerDataDirIpc(ipcMain as never, deps);
  const call = (channel: string, ...args: unknown[]) =>
    (handlers.get(channel) as Handler)(event, ...args);
  return { deps, call, cleanup, handlers, opts };
}

const okResult: MigrationResult = {
  targetDir: 'D:\\SageData',
  files: 3,
  bytes: 128,
  skippedSymlinks: 0,
  copiedHome: true,
};

describe('data-dir:get-state', () => {
  it('reports the default layout', () => {
    const { call } = setup();
    const state = call('data-dir:get-state') as DataDirState;
    expect(state.isPackaged).toBe(true);
    expect(state.currentUserDataDir).toBe(WIN_DEFAULT);
    expect(state.defaultUserDataDir).toBe(WIN_DEFAULT);
    expect(state.isCustom).toBe(false);
    expect(state.currentHomeDir.endsWith('.sage')).toBe(true);
    expect(state.currentHomeDir).not.toContain('SageData');
    expect(state.envOverride).toBe(false);
  });

  it('reports a custom layout (userData differs from default)', () => {
    const { call, opts } = setup();
    opts.app.getPath = (name: 'userData' | 'appData'): string =>
      name === 'userData' ? 'D:\\SageData' : 'C:\\Users\\u\\AppData\\Roaming';
    const state = call('data-dir:get-state') as DataDirState;
    expect(state.isCustom).toBe(true);
    expect(state.currentHomeDir).toContain('SageData');
    expect(state.currentHomeDir.endsWith('.sage')).toBe(true);
  });

  it('flags SAGE_USER_DATA_DIR env override', () => {
    const { call } = setup({ env: { ...WIN_ENV, SAGE_USER_DATA_DIR: 'E:\\env-data' } });
    const state = call('data-dir:get-state') as DataDirState;
    expect(state.envOverride).toBe(true);
  });
});

describe('data-dir:migrate', () => {
  it('validates, copies and writes the pointer for a valid target', async () => {
    const writePointer = vi.fn();
    const migrate = vi.fn(async () => okResult);
    const { call } = setup({ writePointer, migrate });
    const res = (await call('data-dir:migrate', { targetDir: 'D:\\SageData' })) as {
      ok: boolean;
      targetDir?: string;
      restartRequired?: boolean;
      files?: number;
    };
    expect(res).toMatchObject({
      ok: true,
      targetDir: 'D:\\SageData',
      restartRequired: true,
      files: 3,
    });
    expect(migrate).toHaveBeenCalledWith(
      expect.objectContaining({ targetDir: 'D:\\SageData', currentUserDataDir: WIN_DEFAULT }),
    );
    expect(writePointer).toHaveBeenCalledWith('D:\\SageData');
  });

  it('treats a target equal to the default dir as revert (clears the pointer)', async () => {
    const writePointer = vi.fn();
    const migrate = vi.fn(async () => okResult);
    const { call, opts } = setup({ writePointer, migrate });
    opts.app.getPath = (name: 'userData' | 'appData'): string =>
      name === 'userData' ? 'D:\\SageData' : 'C:\\Users\\u\\AppData\\Roaming';
    const res = (await call('data-dir:migrate', { targetDir: WIN_DEFAULT })) as { ok: boolean };
    expect(res.ok).toBe(true);
    expect(migrate).toHaveBeenCalledWith(expect.objectContaining({ targetDir: WIN_DEFAULT }));
    expect(writePointer).toHaveBeenCalledWith(null);
  });

  it('rejects invalid targets before copying', async () => {
    const migrate = vi.fn(async () => okResult);
    const writePointer = vi.fn();
    const { call } = setup({ migrate, writePointer });
    const res = (await call('data-dir:migrate', { targetDir: 'C:\\Apps\\Sage\\data' })) as {
      ok: boolean;
      code?: string;
    };
    expect(res).toMatchObject({ ok: false, code: 'inside-install-dir' });
    expect(migrate).not.toHaveBeenCalled();
    expect(writePointer).not.toHaveBeenCalled();
  });

  it('is disabled while SAGE_USER_DATA_DIR is set', async () => {
    const migrate = vi.fn(async () => okResult);
    const { call } = setup({
      migrate,
      env: { ...WIN_ENV, SAGE_USER_DATA_DIR: 'E:\\env-data' },
    });
    const res = (await call('data-dir:migrate', { targetDir: 'D:\\SageData' })) as {
      ok: boolean;
      code?: string;
    };
    expect(res).toMatchObject({ ok: false, code: 'env-override' });
    expect(migrate).not.toHaveBeenCalled();
  });

  it('reports target-not-empty without writing the pointer', async () => {
    const writePointer = vi.fn();
    const migrate = vi.fn(async () => {
      throw new MigrationTargetNotEmptyError('D:\\SageData');
    });
    const { call } = setup({ migrate, writePointer });
    const res = (await call('data-dir:migrate', { targetDir: 'D:\\SageData' })) as {
      ok: boolean;
      code?: string;
    };
    expect(res).toMatchObject({ ok: false, code: 'target-not-empty' });
    expect(writePointer).not.toHaveBeenCalled();
  });

  it('rejects concurrent migrations (single-flight)', async () => {
    let release: () => void = () => {};
    const pending = new Promise<MigrationResult>((resolvePromise) => {
      release = () => resolvePromise(okResult);
    });
    const migrate = vi.fn(() => pending);
    const { call } = setup({ migrate, writePointer: vi.fn() });
    const first = call('data-dir:migrate', { targetDir: 'D:\\SageData' }) as Promise<{
      ok: boolean;
    }>;
    const second = (await call('data-dir:migrate', { targetDir: 'D:\\SageData2' })) as {
      ok: boolean;
      code?: string;
    };
    expect(second).toMatchObject({ ok: false, code: 'in-flight' });
    release();
    expect((await first).ok).toBe(true);
  });

  it('rejects untrusted renderers', async () => {
    const { handlers } = setup();
    const handler = handlers.get('data-dir:migrate') as Handler;
    await expect(handler({ sender: { id: 'untrusted' } }, { targetDir: 'D:\\SageData' })).rejects.toThrow(
      '未授权的窗口请求',
    );
  });
});

describe('data-dir:relaunch', () => {
  it('invokes the injected relaunch callback', () => {
    const relaunch = vi.fn();
    const { call } = setup({ relaunch });
    expect(call('data-dir:relaunch')).toEqual({ ok: true });
    expect(relaunch).toHaveBeenCalledTimes(1);
  });

  it('throws when relaunch is not wired', () => {
    const { call } = setup({ relaunch: undefined });
    expect(() => call('data-dir:relaunch')).toThrow('relaunch 未接线');
  });
});

describe('registerDataDirIpc', () => {
  it('removes all channels on cleanup', () => {
    const { cleanup, handlers } = setup();
    expect(handlers.size).toBe(3);
    cleanup();
    expect(handlers.size).toBe(0);
  });
});
