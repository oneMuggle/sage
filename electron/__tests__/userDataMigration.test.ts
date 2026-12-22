// electron/__tests__/userDataMigration.test.ts
import { describe, it, expect } from 'vitest';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import {
  MIGRATION_CACHE_EXCLUDES,
  MigrationTargetNotEmptyError,
  migrateUserData,
  SAGE_USER_DATA_MARKER,
} from '../userDataMigration';

function seedUserData(dir: string): void {
  mkdirSync(join(dir, 'logs'), { recursive: true });
  writeFileSync(join(dir, 'sage.db'), 'db-bytes', 'utf8');
  writeFileSync(join(dir, 'settings.json'), '{"a":1}', 'utf8');
  writeFileSync(join(dir, 'logs', 'app.log'), 'log-bytes', 'utf8');
  // excluded caches
  mkdirSync(join(dir, 'Cache'), { recursive: true });
  writeFileSync(join(dir, 'Cache', 'big.bin'), 'cache', 'utf8');
  mkdirSync(join(dir, 'GPUCache'), { recursive: true });
  writeFileSync(join(dir, 'GPUCache', 'gpu.bin'), 'cache', 'utf8');
}

function seedHome(dir: string): void {
  mkdirSync(join(dir, 'skills', 'demo'), { recursive: true });
  writeFileSync(join(dir, 'SAGE.md'), '# rules', 'utf8');
  writeFileSync(join(dir, 'skills', 'demo', 'SKILL.md'), '# skill', 'utf8');
}

function withTmp(run: (base: string) => Promise<void> | void): Promise<void> {
  const base = mkdtempSync(join(tmpdir(), 'sage-mig-'));
  return Promise.resolve(run(base)).finally(() => {
    rmSync(base, { recursive: true, force: true });
  });
}

describe('migrateUserData', () => {
  it('copies userData (minus top-level caches) and the separate .sage home', () =>
    withTmp(async (base) => {
      const userData = join(base, 'userData');
      const home = join(base, 'home-sage');
      const target = join(base, 'target');
      seedUserData(userData);
      seedHome(home);

      const result = await migrateUserData({
        currentUserDataDir: userData,
        currentHomeDir: home,
        targetDir: target,
      });

      expect(result.files).toBe(5); // sage.db, settings.json, logs/app.log, SAGE.md, SKILL.md
      expect(result.bytes).toBeGreaterThan(0);
      expect(result.copiedHome).toBe(true);
      expect(result.skippedSymlinks).toBe(0);
      expect(readFileSync(join(target, 'sage.db'), 'utf8')).toBe('db-bytes');
      expect(readFileSync(join(target, 'logs', 'app.log'), 'utf8')).toBe('log-bytes');
      expect(readFileSync(join(target, '.sage', 'SAGE.md'), 'utf8')).toBe('# rules');
      expect(readFileSync(join(target, '.sage', 'skills', 'demo', 'SKILL.md'), 'utf8')).toBe(
        '# skill',
      );
      for (const excluded of MIGRATION_CACHE_EXCLUDES) {
        expect(existsSync(join(target, excluded))).toBe(false);
      }
      // source untouched
      expect(existsSync(join(userData, 'sage.db'))).toBe(true);
      expect(existsSync(join(userData, 'Cache', 'big.bin'))).toBe(true);
    }));

  it('copies the nested .sage home via the userData tree when custom layout is active', () =>
    withTmp(async (base) => {
      const userData = join(base, 'customRoot');
      seedUserData(userData);
      seedHome(join(userData, '.sage'));
      const target = join(base, 'target');

      const result = await migrateUserData({
        currentUserDataDir: userData,
        currentHomeDir: join(userData, '.sage'),
        targetDir: target,
      });

      expect(result.copiedHome).toBe(true);
      expect(readFileSync(join(target, '.sage', 'SAGE.md'), 'utf8')).toBe('# rules');
      // copied once (via the tree), not duplicated into target/.sage/.sage
      expect(existsSync(join(target, '.sage', '.sage'))).toBe(false);
    }));

  it('rejects a non-empty target', () =>
    withTmp(async (base) => {
      const userData = join(base, 'userData');
      const home = join(base, 'home-sage');
      const target = join(base, 'target');
      seedUserData(userData);
      mkdirSync(target, { recursive: true });
      writeFileSync(join(target, 'unrelated.txt'), 'x', 'utf8');

      await expect(
        migrateUserData({ currentUserDataDir: userData, currentHomeDir: home, targetDir: target }),
      ).rejects.toBeInstanceOf(MigrationTargetNotEmptyError);
      expect(existsSync(join(target, 'unrelated.txt'))).toBe(true);
    }));

  it('allows a target that only contains the ownership marker', () =>
    withTmp(async (base) => {
      const userData = join(base, 'userData');
      const home = join(base, 'home-sage');
      const target = join(base, 'target');
      seedUserData(userData);
      mkdirSync(target, { recursive: true });
      writeFileSync(join(target, SAGE_USER_DATA_MARKER), 'sage-user-data\n', 'utf8');

      const result = await migrateUserData({
        currentUserDataDir: userData,
        currentHomeDir: home,
        targetDir: target,
      });
      expect(result.files).toBe(3);
    }));

  it('rejects a target equal to or inside the current userData dir', () =>
    withTmp(async (base) => {
      const userData = join(base, 'userData');
      seedUserData(userData);
      await expect(
        migrateUserData({
          currentUserDataDir: userData,
          currentHomeDir: join(base, 'home-sage'),
          targetDir: userData,
        }),
      ).rejects.toThrow();
      await expect(
        migrateUserData({
          currentUserDataDir: userData,
          currentHomeDir: join(base, 'home-sage'),
          targetDir: join(userData, 'nested-target'),
        }),
      ).rejects.toThrow();
    }));

  it('skips symlinks without following them', () =>
    withTmp(async (base) => {
      const userData = join(base, 'userData');
      const outside = join(base, 'outside');
      const target = join(base, 'target');
      seedUserData(userData);
      mkdirSync(outside, { recursive: true });
      writeFileSync(join(outside, 'secret.txt'), 'secret', 'utf8');
      symlinkSync(outside, join(userData, 'linked-dir'));

      const result = await migrateUserData({
        currentUserDataDir: userData,
        currentHomeDir: join(base, 'home-sage'),
        targetDir: target,
      });
      expect(result.skippedSymlinks).toBe(1);
      expect(existsSync(join(target, 'linked-dir'))).toBe(false);
    }));

  it('cleans up a created target on copy failure and keeps the source intact', () =>
    withTmp(async (base) => {
      const userData = join(base, 'userData');
      const target = join(base, 'target');
      seedUserData(userData);
      let copyCalls = 0;
      const failingFs = {
        lstat: async (p: string) => (await import('node:fs/promises')).lstat(p),
        mkdir: async (p: string, o: { recursive: true }) =>
          (await import('node:fs/promises')).mkdir(p, o),
        readdir: async (p: string) => (await import('node:fs/promises')).readdir(p),
        copyFile: async (s: string, d: string) => {
          copyCalls += 1;
          if (copyCalls >= 2) throw new Error('disk full');
          await (await import('node:fs/promises')).copyFile(s, d);
        },
        rm: async (p: string, o: { recursive: boolean; force: boolean }) =>
          (await import('node:fs/promises')).rm(p, o),
      };

      await expect(
        migrateUserData({
          currentUserDataDir: userData,
          currentHomeDir: join(base, 'home-sage'),
          targetDir: target,
          fs: failingFs,
        }),
      ).rejects.toThrow('disk full');
      expect(existsSync(target)).toBe(false);
      expect(existsSync(join(userData, 'sage.db'))).toBe(true);
    }));
});
