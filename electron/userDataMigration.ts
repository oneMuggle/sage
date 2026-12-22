// electron/userDataMigration.ts
/**
 * In-app data-dir migration core — copies the current Electron userData tree
 * and the user-level `.sage` home into a fresh target directory (ZCode-style
 * copy-then-restart). The pointer flip + restart prompt live in
 * electron/dataDirIpc.ts; this module only copies and never touches the
 * source or the pointer.
 *
 * Rules:
 *   - Target must not exist, or be an empty directory (only the ownership
 *     marker `.sage-userdata` may be present). Refuse everything else so a
 *     migration can never merge into unrelated data.
 *   - Top-level Chromium caches are excluded from the userData copy
 *     (MIGRATION_CACHE_EXCLUDES) — they are rebuilt on next launch and can be
 *     hundreds of MB.
 *   - The `.sage` home goes to `<target>/.sage`. When the current home already
 *     lives inside the current userData dir (custom-root layout), the userData
 *     copy already covers it and the separate home copy is skipped.
 *   - Symlinks are never followed (skipped + counted).
 *   - Any failure removes a target directory created by this call and
 *     rethrows — the source stays untouched.
 */
import { copyFile, lstat, mkdir, readdir, rm } from 'node:fs/promises';
import { join, resolve, sep } from 'node:path';

export const SAGE_USER_DATA_MARKER = '.sage-userdata';

export const MIGRATION_CACHE_EXCLUDES: ReadonlySet<string> = new Set([
  'Cache',
  'Code Cache',
  'GPUCache',
  'DawnCache',
  'DawnGraphiteCache',
  'DawnWebGPUCache',
  'GrShaderCache',
  'ShaderCache',
  'Crashpad',
]);

export class MigrationTargetNotEmptyError extends Error {
  constructor(dir: string) {
    super(`迁移目标目录非空：${dir}`);
    this.name = 'MigrationTargetNotEmptyError';
  }
}

export interface MigrationStat {
  isFile(): boolean;
  isDirectory(): boolean;
  isSymbolicLink(): boolean;
  size: number;
}

export interface MigrationFs {
  lstat(path: string): Promise<MigrationStat>;
  mkdir(path: string, opts: { recursive: true }): Promise<string | undefined>;
  readdir(path: string): Promise<string[]>;
  copyFile(src: string, dst: string): Promise<void>;
  rm(path: string, opts: { recursive: boolean; force: boolean }): Promise<void>;
}

const defaultFs: MigrationFs = {
  lstat: (p) => lstat(p),
  mkdir: (p, o) => mkdir(p, o),
  readdir: (p) => readdir(p),
  copyFile: (s, d) => copyFile(s, d),
  rm: (p, o) => rm(p, o),
};

export interface MigrationOptions {
  currentUserDataDir: string;
  /** Current `.sage` home (custom layout: <userData>/.sage; default: ~/.sage). */
  currentHomeDir: string;
  targetDir: string;
  fs?: MigrationFs;
}

export interface MigrationResult {
  targetDir: string;
  files: number;
  bytes: number;
  skippedSymlinks: number;
  copiedHome: boolean;
}

async function statOrNull(fsImpl: MigrationFs, p: string): Promise<MigrationStat | null> {
  try {
    return await fsImpl.lstat(p);
  } catch {
    return null;
  }
}

function folded(p: string): string {
  const r = resolve(p);
  return process.platform === 'win32' ? r.toLowerCase() : r;
}

function isSameOrUnder(child: string, parent: string): boolean {
  const c = folded(child);
  const p = folded(parent);
  return c === p || c.startsWith(p + sep);
}

interface CopyState {
  files: number;
  bytes: number;
  skippedSymlinks: number;
}

async function copyTree(
  fsImpl: MigrationFs,
  srcDir: string,
  dstDir: string,
  state: CopyState,
  topLevelExcludes: ReadonlySet<string>,
  isTop: boolean,
): Promise<void> {
  await fsImpl.mkdir(dstDir, { recursive: true });
  const entries = await fsImpl.readdir(srcDir);
  for (const name of entries) {
    if (isTop && topLevelExcludes.has(name)) continue;
    const src = join(srcDir, name);
    const dst = join(dstDir, name);
    let st: MigrationStat | null;
    try {
      st = await fsImpl.lstat(src);
    } catch {
      continue; // vanished mid-copy (rotating log etc.) — skip
    }
    if (st.isSymbolicLink()) {
      state.skippedSymlinks += 1;
      continue;
    }
    if (st.isDirectory()) {
      await copyTree(fsImpl, src, dst, state, topLevelExcludes, false);
    } else if (st.isFile()) {
      await fsImpl.copyFile(src, dst);
      state.files += 1;
      state.bytes += st.size;
    }
  }
}

export async function migrateUserData(opts: MigrationOptions): Promise<MigrationResult> {
  const fsImpl = opts.fs ?? defaultFs;
  const userDataDir = resolve(opts.currentUserDataDir);
  const homeDir = resolve(opts.currentHomeDir);
  const targetDir = resolve(opts.targetDir);

  if (folded(targetDir) === folded(userDataDir)) {
    throw new Error('迁移目标与当前数据目录相同');
  }
  if (isSameOrUnder(targetDir, userDataDir)) {
    throw new Error('迁移目标不能位于当前数据目录内部');
  }
  if (isSameOrUnder(homeDir, targetDir) && folded(homeDir) !== folded(targetDir)) {
    throw new Error('当前配置目录位于迁移目标之内，请选择其他位置');
  }
  if (isSameOrUnder(targetDir, homeDir)) {
    throw new Error('迁移目标不能位于当前配置目录内部');
  }

  const targetStat = await statOrNull(fsImpl, targetDir);
  let createdTarget = false;
  if (targetStat) {
    if (!targetStat.isDirectory()) throw new MigrationTargetNotEmptyError(targetDir);
    const existing = (await fsImpl.readdir(targetDir)).filter((e) => e !== SAGE_USER_DATA_MARKER);
    if (existing.length > 0) throw new MigrationTargetNotEmptyError(targetDir);
  }

  const state: CopyState = { files: 0, bytes: 0, skippedSymlinks: 0 };
  let copiedHome = false;
  try {
    if (!targetStat) {
      await fsImpl.mkdir(targetDir, { recursive: true });
      createdTarget = true;
    }
    await copyTree(fsImpl, userDataDir, targetDir, state, MIGRATION_CACHE_EXCLUDES, true);

    const homeNestedInUserData = isSameOrUnder(homeDir, userDataDir);
    if (homeNestedInUserData) {
      // Already copied as part of the userData tree (lands at <target>/.sage).
      copiedHome = (await statOrNull(fsImpl, homeDir))?.isDirectory() ?? false;
    } else {
      const homeStat = await statOrNull(fsImpl, homeDir);
      if (homeStat && homeStat.isDirectory()) {
        await copyTree(fsImpl, homeDir, join(targetDir, '.sage'), state, new Set(), true);
        copiedHome = true;
      }
    }
  } catch (err) {
    if (createdTarget) {
      try {
        await fsImpl.rm(targetDir, { recursive: true, force: true });
      } catch {
        // best-effort cleanup — surface the original failure below
      }
    }
    throw err;
  }

  return {
    targetDir,
    files: state.files,
    bytes: state.bytes,
    skippedSymlinks: state.skippedSymlinks,
    copiedHome,
  };
}
