// electron/bootstrapUserData.ts
/**
 * Early userData relocation — reads the installer-written custom data dir
 * pointer (HKCU\Software\Sage\UserDataDir, Windows only) and redirects
 * Electron's userData dir BEFORE ./crashGuard and ./logger are evaluated.
 *
 * Why a side-effect module (import-order contract):
 *   logger.ts resolves app.getPath('userData') at module load
 *   (`const LOG_DIR = resolveLogDir()`), crashGuard.ts does the same on its
 *   first write. Any later redirect would leave logs + the Chromium profile
 *   on the default %APPDATA%\Sage path. So main.ts imports this module as the
 *   FIRST import after 'electron'; applyConfiguredUserDataDir(app) runs at
 *   import time, and main.ts logs getUserDataBootstrapReport() once logger
 *   exists.
 *
 * Modes:
 *   - dev (not packaged): no-op — dev keeps the default userData dir.
 *   - packaged, no pointer: default userData (behaviour unchanged).
 *   - packaged, valid pointer != default: setPath('userData', R), write the
 *     ownership marker `.sage-userdata` into R, export SAGE_HOME=R\.sage so
 *     backend `~/.sage` state (skills, personas, SAGE.md, literature caches)
 *     follows the custom root too.
 *   - packaged, invalid pointer: ignored (fall back to default) + report.
 *
 * The pointer is written by the NSIS installer data-dir page
 * (build/installer.nsh, customPageAfterChangeDir), the in-app 「数据存储位置」
 * setting (electron/dataDirIpc.ts → writeUserDataDirPointer) and read again
 * by the uninstaller — keep the registry key/value names in sync with
 * SAGE_DATA_REG_KEY / SAGE_DATA_REG_VALUE there. Non-Windows platforms use a
 * pointer file <appData>/sage-data-dir instead of the registry.
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import { isAbsolute, join, posix, win32 } from 'node:path';
import { app } from 'electron';

export const SAGE_DATA_REG_KEY = 'HKCU\\Software\\Sage';
export const SAGE_DATA_REG_VALUE = 'UserDataDir';
export const SAGE_USER_DATA_MARKER = '.sage-userdata';
export const SAGE_HOME_ENV = 'SAGE_HOME';
export const SAGE_DATA_POINTER_FILE = 'sage-data-dir';

export type BootstrapSource = 'registry' | 'default' | 'invalid-pointer' | 'not-packaged';

export interface BootstrapReport {
  source: BootstrapSource;
  /** Effective userData dir after bootstrap (null when not packaged). */
  dir: string | null;
  /** Raw pointer value read from the registry, when present. */
  pointer?: string | null;
  /** Why an invalid pointer was rejected. */
  reason?: string;
}

/** Structural subset of Electron's App used here (keeps unit tests mockable). */
export interface BootstrapAppLike {
  isPackaged?: boolean;
  getPath(name: 'userData' | 'appData'): string;
  setPath?(name: 'userData', path: string): void;
  getAppPath?(): string;
}

export interface BootstrapDeps {
  platform?: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
  /** Default: `reg query` on win32 (null elsewhere). */
  readPointer?: () => string | null;
  /** Default: mkdir -p + write ownership marker. */
  ensureDir?: (dir: string) => void;
  /**
   * Install dir used for overlap checks. `undefined` → derive from
   * app.getAppPath() (`<install>/resources/app.asar`); `null` → unknown.
   */
  installDir?: string | null;
}

export interface ValidateUserDataDirOptions {
  defaultUserDataDir: string;
  userProfile: string;
  installDir: string | null;
  platform: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
}

export interface ValidateUserDataDirResult {
  ok: boolean;
  /** Normalized absolute directory when ok. */
  dir?: string;
  reason?: string;
}

let bootstrapReport: BootstrapReport | null = null;
let defaultUserDataDir: string | null = null;

/** Default (pre-redirect) userData dir seen by the last packaged bootstrap, or null in dev. */
export function getDefaultUserDataDir(): string | null {
  return defaultUserDataDir;
}

/**
 * Parse one `reg query KEY /v NAME` output line:
 *   `    UserDataDir    REG_SZ    D:\SageData`
 * Returns the value (spaces preserved) or null.
 */
export function parseRegQueryOutput(valueName: string, stdout: string): string | null {
  const wanted = valueName.toLowerCase();
  for (const line of stdout.split(/\r?\n/)) {
    const match = line.match(/^\s*(\S.*?)\s{2,}(REG_\w+)\s{2,}(.*?)\s*$/);
    if (!match) continue;
    if (match[1].toLowerCase() !== wanted) continue;
    if (match[2].toUpperCase() !== 'REG_SZ') continue;
    const value = match[3].trim();
    return value || null;
  }
  return null;
}

function defaultRegQuery(key: string, valueName: string): string | null {
  if (process.platform !== 'win32') return null;
  try {
    const out = execFileSync('reg', ['query', key, '/v', valueName], {
      encoding: 'utf8',
      windowsHide: true,
      timeout: 5000,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    return parseRegQueryOutput(valueName, out);
  } catch {
    return null;
  }
}

export function readRegistryUserDataDir(
  query: (key: string, valueName: string) => string | null = defaultRegQuery,
): string | null {
  try {
    return query(SAGE_DATA_REG_KEY, SAGE_DATA_REG_VALUE);
  } catch {
    return null;
  }
}

export interface PointerLocation {
  platform?: NodeJS.Platform;
  /** win32: registry query fn; default `reg query`. */
  registryQuery?: (key: string, valueName: string) => string | null;
  /** non-win32: directory holding the pointer file (Electron appData). */
  appDataDir?: string;
}

/** Read the custom data-dir pointer (win32 registry / non-win32 pointer file). */
export function readUserDataDirPointer(loc: PointerLocation = {}): string | null {
  const platform = loc.platform ?? process.platform;
  if (platform === 'win32') return readRegistryUserDataDir(loc.registryQuery);
  if (!loc.appDataDir) return null;
  try {
    const raw = readFileSync(posix.join(loc.appDataDir, SAGE_DATA_POINTER_FILE), 'utf8');
    const first = raw.split(/\r?\n/)[0];
    const value = (first ?? '').trim();
    return value || null;
  } catch {
    return null;
  }
}

export interface WritePointerDeps {
  platform?: NodeJS.Platform;
  /** non-win32: directory holding the pointer file. */
  appDataDir?: string;
  /** win32: runs `reg` with the given args (injectable for tests). */
  execReg?: (args: string[]) => void;
}

function defaultExecReg(args: string[]): void {
  execFileSync('reg', args, {
    encoding: 'utf8',
    windowsHide: true,
    timeout: 5000,
    stdio: ['ignore', 'ignore', 'ignore'],
  });
}

/**
 * Persist (or clear, when `dir` is null) the custom data-dir pointer.
 * win32: `reg add` / `reg delete` under HKCU\Software\Sage\UserDataDir
 * (same key the NSIS installer + uninstaller use). Other platforms: a
 * single-line pointer file <appDataDir>/sage-data-dir.
 */
export function writeUserDataDirPointer(dir: string | null, deps: WritePointerDeps = {}): void {
  const platform = deps.platform ?? process.platform;
  const trimmed = (dir ?? '').trim();
  if (platform === 'win32') {
    const run = deps.execReg ?? defaultExecReg;
    if (trimmed) {
      run([
        'add',
        SAGE_DATA_REG_KEY,
        '/v',
        SAGE_DATA_REG_VALUE,
        '/t',
        'REG_SZ',
        '/d',
        trimmed,
        '/f',
      ]);
    } else {
      try {
        run(['delete', SAGE_DATA_REG_KEY, '/v', SAGE_DATA_REG_VALUE, '/f']);
      } catch {
        // deleting an absent value exits non-zero — idempotent clear.
      }
    }
    return;
  }
  if (!deps.appDataDir) {
    throw new Error('writeUserDataDirPointer requires appDataDir on non-win32');
  }
  const file = posix.join(deps.appDataDir, SAGE_DATA_POINTER_FILE);
  if (!trimmed) {
    try {
      unlinkSync(file);
    } catch {
      // ENOENT — already cleared.
    }
    return;
  }
  mkdirSync(deps.appDataDir, { recursive: true });
  writeFileSync(file, trimmed + '\n', 'utf8');
}

export function validateCustomUserDataDir(
  rawDir: string,
  opts: ValidateUserDataDirOptions,
): ValidateUserDataDirResult {
  const pathImpl = opts.platform === 'win32' ? win32 : posix;
  let dir = (rawDir ?? '').trim();
  if (dir.length >= 2 && dir.startsWith('"') && dir.endsWith('"')) {
    dir = dir.slice(1, -1).trim();
  }
  if (!dir) return { ok: false, reason: 'empty' };

  if (opts.platform === 'win32') {
    if (dir.startsWith('\\\\') || dir.startsWith('//')) {
      return { ok: false, reason: 'unc-path' };
    }
    if (!/^[A-Za-z]:[\\/]/.test(dir)) {
      return { ok: false, reason: 'not-absolute-windows-path' };
    }
  } else if (!isAbsolute(dir)) {
    return { ok: false, reason: 'not-absolute' };
  }

  const stripSep = (p: string) => p.replace(/[\\/]+$/, '');
  const fold = (p: string) => (opts.platform === 'win32' ? p.toLowerCase() : p);
  const resolved = pathImpl.resolve(dir);
  if (opts.platform === 'win32') {
    if (/^[A-Za-z]:[\\/]*$/.test(resolved)) return { ok: false, reason: 'drive-root' };
  } else if (resolved === '/') {
    return { ok: false, reason: 'filesystem-root' };
  }
  const normalized = stripSep(resolved);
  if (!normalized) return { ok: false, reason: 'empty' };

  // Equality-or-containment on normalized paths (case-insensitive on win32).
  const contains = (parent: string, child: string): boolean => {
    const p = fold(stripSep(parent));
    const c = fold(stripSep(child));
    return c === p || c.startsWith(p + pathImpl.sep);
  };

  if (opts.defaultUserDataDir && fold(normalized) === fold(stripSep(opts.defaultUserDataDir))) {
    return { ok: false, reason: 'same-as-default' };
  }
  if (opts.userProfile) {
    if (fold(normalized) === fold(stripSep(opts.userProfile))) {
      return { ok: false, reason: 'is-user-profile' };
    }
    if (contains(normalized, opts.userProfile)) {
      return { ok: false, reason: 'ancestor-of-user-profile' };
    }
  }
  if (opts.defaultUserDataDir && contains(opts.defaultUserDataDir, normalized)) {
    return { ok: false, reason: 'inside-default-user-data' };
  }
  if (opts.defaultUserDataDir && contains(normalized, opts.defaultUserDataDir)) {
    return { ok: false, reason: 'ancestor-of-default-user-data' };
  }
  if (opts.installDir) {
    if (contains(opts.installDir, normalized)) return { ok: false, reason: 'inside-install-dir' };
    if (contains(normalized, opts.installDir)) {
      return { ok: false, reason: 'contains-install-dir' };
    }
  }
  const env = opts.env ?? process.env;
  // ProgramData：所有用户共享目录，普通用户不可写（2026-12-23：安装器在
  // 「所有用户」安装模式曾把 C:\ProgramData\Sage 当默认路径预填）。
  const protectedRoots = [
    env.WINDIR,
    env.PROGRAMFILES,
    env['PROGRAMFILES(X86)'],
    env.ProgramData ?? env.PROGRAMDATA,
  ].filter((p): p is string => Boolean(p && p.trim()));
  for (const root of protectedRoots) {
    if (contains(root, normalized) || contains(normalized, root)) {
      return { ok: false, reason: 'protected-system-path' };
    }
  }
  return { ok: true, dir: normalized };
}

/** Derive the install root from app.getAppPath() (<install>/resources/app.asar → <install>). */
export function resolveInstallDir(
  electronApp: BootstrapAppLike,
  platform: NodeJS.Platform,
): string | null {
  try {
    if (!electronApp.isPackaged || typeof electronApp.getAppPath !== 'function') return null;
    const appPath = electronApp.getAppPath();
    if (!appPath) return null;
    const pathImpl = platform === 'win32' ? win32 : posix;
    const resourcesDir = pathImpl.dirname(appPath); // <install>/resources/app.asar → <install>/resources
    if (pathImpl.basename(resourcesDir).toLowerCase() !== 'resources') return null;
    return pathImpl.dirname(resourcesDir);
  } catch {
    return null;
  }
}

function defaultEnsureDir(dir: string): void {
  mkdirSync(dir, { recursive: true });
  const marker = join(dir, SAGE_USER_DATA_MARKER);
  if (!existsSync(marker)) writeFileSync(marker, 'sage-user-data\n', 'utf8');
}

function safeAppDataDir(electronApp: BootstrapAppLike): string | undefined {
  try {
    return electronApp.getPath('appData') || undefined;
  } catch {
    return undefined;
  }
}

export function applyConfiguredUserDataDir(
  electronApp: BootstrapAppLike,
  deps: BootstrapDeps = {},
): BootstrapReport {
  const report = runBootstrap(electronApp, deps);
  bootstrapReport = report;
  return report;
}

function runBootstrap(electronApp: BootstrapAppLike, deps: BootstrapDeps): BootstrapReport {
  const platform = deps.platform ?? process.platform;
  const env = deps.env ?? process.env;
  if (!electronApp.isPackaged) return { source: 'not-packaged', dir: null };

  const defaultDir = electronApp.getPath('userData');
  defaultUserDataDir = defaultDir;
  const pointerRaw = deps.readPointer
    ? deps.readPointer()
    : readUserDataDirPointer({
        platform,
        appDataDir: platform === 'win32' ? undefined : safeAppDataDir(electronApp),
      });
  if (!pointerRaw || !pointerRaw.trim()) return { source: 'default', dir: defaultDir };

  const validation = validateCustomUserDataDir(pointerRaw, {
    defaultUserDataDir: defaultDir,
    userProfile: env.USERPROFILE ?? env.HOME ?? '',
    installDir:
      deps.installDir !== undefined ? deps.installDir : resolveInstallDir(electronApp, platform),
    platform,
    env,
  });
  if (!validation.ok) {
    if (validation.reason === 'same-as-default') {
      return { source: 'default', dir: defaultDir, pointer: pointerRaw };
    }
    return {
      source: 'invalid-pointer',
      dir: defaultDir,
      pointer: pointerRaw,
      reason: validation.reason,
    };
  }

  const target = validation.dir as string;
  try {
    (deps.ensureDir ?? defaultEnsureDir)(target);
    if (typeof electronApp.setPath !== 'function') {
      return {
        source: 'invalid-pointer',
        dir: defaultDir,
        pointer: pointerRaw,
        reason: 'setPath-missing',
      };
    }
    electronApp.setPath('userData', target);
  } catch (err) {
    return {
      source: 'invalid-pointer',
      dir: defaultDir,
      pointer: pointerRaw,
      reason: `ensure-dir-failed: ${String(err)}`,
    };
  }
  env[SAGE_HOME_ENV] = (platform === 'win32' ? win32 : posix).join(target, '.sage');
  return { source: 'registry', dir: target, pointer: pointerRaw };
}

export function getUserDataBootstrapReport(): BootstrapReport | null {
  return bootstrapReport;
}

// Side effect: runs at import time, before ./crashGuard and ./logger.
applyConfiguredUserDataDir(app as unknown as BootstrapAppLike);
