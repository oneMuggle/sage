// electron/__tests__/bootstrapUserData.test.ts
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

/**
 * Lock down the installer-pointer bootstrap (custom user data dir):
 *   - registry pointer read/parse (`reg query` output, values with spaces)
 *   - validation guards (drive root, UNC, profile/install/system overlaps)
 *   - apply: setPath('userData', R) + SAGE_HOME=R\.sage + marker, or safe
 *     fallback to the default dir on any invalid pointer.
 *
 * The module runs applyConfiguredUserDataDir(app) at import time with this
 * mock in place; `isPackaged` defaults to false so the import-time call is a
 * not-packaged no-op and never touches the mock's getPath.
 */

let isPackagedRef = false;

vi.mock('electron', () => ({
  app: {
    get isPackaged() {
      return isPackagedRef;
    },
    getPath: vi.fn((name: string) => {
      if (name === 'userData') return '/mock/electron/userData';
      throw new Error(`unexpected getPath(${name}) in test`);
    }),
    setPath: vi.fn(),
    getAppPath: () => '/mock/install/resources/app.asar',
  },
}));

type Mod = typeof import('../bootstrapUserData');
let mod: Mod;

const WIN_DEFAULT = 'C:\\Users\\u\\AppData\\Roaming\\Sage';
const WIN_ENV = {
  USERPROFILE: 'C:\\Users\\u',
  WINDIR: 'C:\\Windows',
  PROGRAMFILES: 'C:\\Program Files',
} as NodeJS.ProcessEnv;

function makeFakeApp(overrides: Partial<Record<string, unknown>> = {}) {
  const setPath = vi.fn();
  const app = {
    isPackaged: true,
    getPath: vi.fn((name: string) => {
      if (name === 'userData') return WIN_DEFAULT;
      throw new Error(`unexpected getPath(${name})`);
    }),
    setPath,
    getAppPath: () => 'C:\\Apps\\Sage\\resources\\app.asar',
    ...overrides,
  };
  return { app: app as unknown as import('../bootstrapUserData').BootstrapAppLike, setPath };
}

beforeEach(async () => {
  isPackagedRef = false;
  mod = await import('../bootstrapUserData');
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('parseRegQueryOutput', () => {
  it('parses a standard reg query line', () => {
    const out = [
      '',
      'HKEY_CURRENT_USER\\Software\\Sage',
      '    UserDataDir    REG_SZ    D:\\SageData',
      '',
    ].join('\r\n');
    expect(mod.parseRegQueryOutput('UserDataDir', out)).toBe('D:\\SageData');
  });

  it('preserves internal spaces in the value', () => {
    const out = '    UserDataDir    REG_SZ    D:\\My Data\\Sage\r\n';
    expect(mod.parseRegQueryOutput('UserDataDir', out)).toBe('D:\\My Data\\Sage');
  });

  it('ignores non-REG_SZ and other value names', () => {
    const out = [
      '    OtherValue    REG_SZ    D:\\Nope',
      '    UserDataDir    REG_EXPAND_SZ    D:\\Expand',
      '',
    ].join('\r\n');
    expect(mod.parseRegQueryOutput('UserDataDir', out)).toBeNull();
  });

  it('returns null on empty output', () => {
    expect(mod.parseRegQueryOutput('UserDataDir', '')).toBeNull();
  });
});

describe('readRegistryUserDataDir', () => {
  it('delegates to the query fn and returns its value', () => {
    const query = vi.fn(() => 'D:\\SageData');
    expect(mod.readRegistryUserDataDir(query)).toBe('D:\\SageData');
    expect(query).toHaveBeenCalledWith('HKCU\\Software\\Sage', 'UserDataDir');
  });

  it('returns null when the query throws', () => {
    const query = vi.fn(() => {
      throw new Error('reg not found');
    });
    expect(mod.readRegistryUserDataDir(query)).toBeNull();
  });
});

describe('validateCustomUserDataDir (win32)', () => {
  const base = {
    defaultUserDataDir: WIN_DEFAULT,
    userProfile: 'C:\\Users\\u',
    installDir: 'C:\\Apps\\Sage',
    platform: 'win32' as const,
    env: WIN_ENV,
  };

  it('accepts a normal absolute dir (quoted + trailing backslash tolerated)', () => {
    expect(mod.validateCustomUserDataDir('D:\\SageData', base)).toMatchObject({
      ok: true,
      dir: 'D:\\SageData',
    });
    expect(mod.validateCustomUserDataDir('"D:\\My Data\\Sage"', base)).toMatchObject({
      ok: true,
      dir: 'D:\\My Data\\Sage',
    });
    expect(mod.validateCustomUserDataDir('D:\\SageData\\', base)).toMatchObject({
      ok: true,
      dir: 'D:\\SageData',
    });
  });

  it('accepts a dir inside the profile as long as it does not overlap default data', () => {
    expect(mod.validateCustomUserDataDir('C:\\Users\\u\\SageData', base)).toMatchObject({
      ok: true,
    });
  });

  it('rejects relative paths and UNC paths', () => {
    expect(mod.validateCustomUserDataDir('SageData', base)).toMatchObject({
      ok: false,
      reason: 'not-absolute-windows-path',
    });
    expect(mod.validateCustomUserDataDir('\\\\server\\share\\Sage', base)).toMatchObject({
      ok: false,
      reason: 'unc-path',
    });
  });

  it('rejects drive roots', () => {
    expect(mod.validateCustomUserDataDir('D:\\', base)).toMatchObject({
      ok: false,
      reason: 'drive-root',
    });
  });

  it('treats the default dir (any case, trailing sep) as same-as-default', () => {
    expect(
      mod.validateCustomUserDataDir('c:\\users\\u\\appdata\\roaming\\sage\\', base),
    ).toMatchObject({ ok: false, reason: 'same-as-default' });
  });

  it('rejects ancestors of the default user data dir', () => {
    expect(mod.validateCustomUserDataDir('C:\\Users\\u\\AppData\\Roaming', base)).toMatchObject({
      ok: false,
      reason: 'ancestor-of-default-user-data',
    });
  });

  it('rejects the user profile itself and its ancestors', () => {
    expect(mod.validateCustomUserDataDir('C:\\Users\\u', base)).toMatchObject({
      ok: false,
      reason: 'is-user-profile',
    });
    expect(mod.validateCustomUserDataDir('C:\\Users', base)).toMatchObject({
      ok: false,
      reason: 'ancestor-of-user-profile',
    });
  });

  it('rejects dirs inside or containing the install dir', () => {
    expect(mod.validateCustomUserDataDir('C:\\Apps\\Sage\\data', base)).toMatchObject({
      ok: false,
      reason: 'inside-install-dir',
    });
    expect(mod.validateCustomUserDataDir('C:\\APPS\\SAGE', base)).toMatchObject({
      ok: false,
      reason: 'inside-install-dir',
    });
    expect(mod.validateCustomUserDataDir('C:\\Apps', base)).toMatchObject({
      ok: false,
      reason: 'contains-install-dir',
    });
  });

  it('rejects protected system paths (equal, inside, or ancestor)', () => {
    expect(mod.validateCustomUserDataDir('C:\\Windows', base)).toMatchObject({
      ok: false,
      reason: 'protected-system-path',
    });
    expect(mod.validateCustomUserDataDir('C:\\Windows\\Temp', base)).toMatchObject({
      ok: false,
      reason: 'protected-system-path',
    });
    expect(mod.validateCustomUserDataDir('C:\\Program Files\\SageData', base)).toMatchObject({
      ok: false,
      reason: 'protected-system-path',
    });
    expect(mod.validateCustomUserDataDir('C:\\', base)).toMatchObject({ ok: false });
  });
});

describe('validateCustomUserDataDir (posix)', () => {
  const base = {
    defaultUserDataDir: '/home/u/.config/Sage',
    userProfile: '/home/u',
    installDir: null,
    platform: 'linux' as const,
    env: {} as NodeJS.ProcessEnv,
  };

  it('accepts an absolute non-overlapping dir', () => {
    expect(mod.validateCustomUserDataDir('/data/sage', base)).toMatchObject({
      ok: true,
      dir: '/data/sage',
    });
  });

  it('rejects relative paths, root, and the profile', () => {
    expect(mod.validateCustomUserDataDir('data/sage', base)).toMatchObject({
      ok: false,
      reason: 'not-absolute',
    });
    expect(mod.validateCustomUserDataDir('/', base)).toMatchObject({
      ok: false,
      reason: 'filesystem-root',
    });
    expect(mod.validateCustomUserDataDir('/home/u', base)).toMatchObject({
      ok: false,
      reason: 'is-user-profile',
    });
  });
});

describe('applyConfiguredUserDataDir', () => {
  it('is a no-op when not packaged', () => {
    const { app, setPath } = makeFakeApp({ isPackaged: false });
    const report = mod.applyConfiguredUserDataDir(app, {
      platform: 'win32',
      env: { ...WIN_ENV },
      readPointer: () => 'D:\\SageData',
    });
    expect(report).toEqual({ source: 'not-packaged', dir: null });
    expect(setPath).not.toHaveBeenCalled();
  });

  it('keeps the default dir when there is no pointer', () => {
    const { app, setPath } = makeFakeApp();
    const env = { ...WIN_ENV } as NodeJS.ProcessEnv;
    const report = mod.applyConfiguredUserDataDir(app, {
      platform: 'win32',
      env,
      readPointer: () => null,
    });
    expect(report).toEqual({ source: 'default', dir: WIN_DEFAULT });
    expect(setPath).not.toHaveBeenCalled();
    expect(env.SAGE_HOME).toBeUndefined();
  });

  it('treats a pointer equal to default as default (no redirect, no SAGE_HOME)', () => {
    const { app, setPath } = makeFakeApp();
    const env = { ...WIN_ENV } as NodeJS.ProcessEnv;
    const report = mod.applyConfiguredUserDataDir(app, {
      platform: 'win32',
      env,
      readPointer: () => WIN_DEFAULT.toLowerCase(),
    });
    expect(report.source).toBe('default');
    expect(setPath).not.toHaveBeenCalled();
    expect(env.SAGE_HOME).toBeUndefined();
  });

  it('redirects userData + exports SAGE_HOME on a valid pointer', () => {
    const { app, setPath } = makeFakeApp();
    const env = { ...WIN_ENV } as NodeJS.ProcessEnv;
    const ensureDir = vi.fn();
    const report = mod.applyConfiguredUserDataDir(app, {
      platform: 'win32',
      env,
      readPointer: () => 'D:\\SageData',
      ensureDir,
    });
    expect(report).toMatchObject({ source: 'registry', dir: 'D:\\SageData' });
    expect(ensureDir).toHaveBeenCalledWith('D:\\SageData');
    expect(setPath).toHaveBeenCalledWith('userData', 'D:\\SageData');
    expect(env.SAGE_HOME).toBe('D:\\SageData\\.sage');
  });

  it('ignores an invalid pointer (inside install dir) and falls back', () => {
    const { app, setPath } = makeFakeApp();
    const env = { ...WIN_ENV } as NodeJS.ProcessEnv;
    const report = mod.applyConfiguredUserDataDir(app, {
      platform: 'win32',
      env,
      readPointer: () => 'C:\\Apps\\Sage\\data',
      ensureDir: vi.fn(),
    });
    expect(report).toMatchObject({
      source: 'invalid-pointer',
      dir: WIN_DEFAULT,
      reason: 'inside-install-dir',
    });
    expect(setPath).not.toHaveBeenCalled();
    expect(env.SAGE_HOME).toBeUndefined();
  });

  it('derives the install dir from app.getAppPath() when not injected', () => {
    const { app, setPath } = makeFakeApp();
    const env = { ...WIN_ENV } as NodeJS.ProcessEnv;
    // getAppPath() → C:\Apps\Sage\resources\app.asar → install dir C:\Apps\Sage
    const report = mod.applyConfiguredUserDataDir(app, {
      platform: 'win32',
      env,
      readPointer: () => 'C:\\Apps\\Sage\\data',
      ensureDir: vi.fn(),
    });
    expect(report.reason).toBe('inside-install-dir');
    expect(setPath).not.toHaveBeenCalled();
  });

  it('falls back when ensureDir fails', () => {
    const { app, setPath } = makeFakeApp();
    const env = { ...WIN_ENV } as NodeJS.ProcessEnv;
    const report = mod.applyConfiguredUserDataDir(app, {
      platform: 'win32',
      env,
      readPointer: () => 'D:\\SageData',
      ensureDir: () => {
        throw new Error('EACCES');
      },
    });
    expect(report.source).toBe('invalid-pointer');
    expect(report.reason).toContain('ensure-dir-failed');
    expect(setPath).not.toHaveBeenCalled();
  });

  it('default ensureDir creates the dir and writes the ownership marker', () => {
    const base = mkdtempSync(join(tmpdir(), 'sage-boot-'));
    try {
      const target = join(base, 'SageData');
      const setPath = vi.fn();
      const app = {
        isPackaged: true,
        getPath: vi.fn(() => join(base, 'default-userData')),
        setPath,
      };
      const env = { HOME: base } as NodeJS.ProcessEnv;
      const report = mod.applyConfiguredUserDataDir(
        app as unknown as import('../bootstrapUserData').BootstrapAppLike,
        {
          platform: 'linux',
          env,
          readPointer: () => target,
        },
      );
      expect(report).toMatchObject({ source: 'registry', dir: target });
      expect(setPath).toHaveBeenCalledWith('userData', target);
      expect(existsSync(join(target, '.sage-userdata'))).toBe(true);
      expect(readFileSync(join(target, '.sage-userdata'), 'utf8')).toContain('sage-user-data');
      expect(env.SAGE_HOME).toBe(join(target, '.sage'));
    } finally {
      rmSync(base, { recursive: true, force: true });
    }
  });
});
