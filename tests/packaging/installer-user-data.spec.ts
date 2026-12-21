import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

/**
 * Static contract for the user-data-dir lifecycle feature:
 *   install-time optional data dir (NSIS page + registry pointer) and
 *   uninstall-time optional cleanup (prompt + guards + /CLEAN_DATA).
 *
 * NSIS scripts can only be compiled on Windows CI; these assertions lock the
 * load-bearing literals/guards so an accidental edit cannot silently drop
 * them (pointer key/value, upgrade guard, silent flags, ownership marker).
 */

const root = process.cwd();
const read = (rel: string): string => readFileSync(resolve(root, rel), 'utf8');

const installer = read('build/installer.nsh');
const builderYml = read('electron-builder.yml');
const mainTs = read('electron/main.ts');
const bootstrapTs = read('electron/bootstrapUserData.ts');

describe('NSIS installer: user data dir page', () => {
  it('adds a custom page after the install-dir page', () => {
    expect(installer).toContain('!macro customPageAfterChangeDir');
    expect(installer).toContain('Page custom SageDataDirPageShow SageDataDirPageLeave');
  });

  it('persists the choice under HKCU\\Software\\Sage\\UserDataDir', () => {
    expect(installer).toContain('!define SAGE_DATA_REG_KEY "Software\\Sage"');
    expect(installer).toContain('!define SAGE_DATA_REG_VALUE "UserDataDir"');
    expect(installer).toContain('WriteRegStr HKCU "${SAGE_DATA_REG_KEY}" "${SAGE_DATA_REG_VALUE}"');
  });

  it('supports silent installs via /DATADIR=', () => {
    expect(installer).toContain('/DATADIR=');
  });

  it('writes the same ownership marker the Electron bootstrap writes', () => {
    expect(installer).toContain('.sage-userdata');
    expect(bootstrapTs).toContain("SAGE_USER_DATA_MARKER = '.sage-userdata'");
  });

  it('skips the page on updates (--updated guard)', () => {
    const idx = installer.indexOf('Function SageDataDirPageShow');
    expect(idx).toBeGreaterThan(-1);
    const fn = installer.slice(idx, installer.indexOf('FunctionEnd', idx));
    expect(fn).toContain('Call IsUpdatedParam');
    expect(fn).toContain('Abort');
  });
});

describe('NSIS uninstaller: optional user data cleanup', () => {
  it('runs the cleanup from customUnInstall', () => {
    const idx = installer.indexOf('!macro customUnInstall');
    expect(idx).toBeGreaterThan(-1);
    const macro = installer.slice(idx);
    expect(macro).toContain('un.SageCleanupUserData');
  });

  it('never cleans during updates (--updated guard in cleanup)', () => {
    const idx = installer.indexOf('Function un.SageCleanupUserData');
    expect(idx).toBeGreaterThan(-1);
    const fn = installer.slice(idx, installer.indexOf('FunctionEnd', idx));
    expect(fn).toContain('Call un.IsUpdatedParam');
    const guardIdx = fn.indexOf('Call un.IsUpdatedParam');
    const workIdx = fn.indexOf('ReadRegStr');
    if (workIdx !== -1) expect(guardIdx).toBeLessThan(workIdx);
  });

  it('does not expand ${isUpdated} (StdUtils plugin is not registered yet at include time)', () => {
    const code = installer
      .split('\n')
      .filter((line) => !line.trim().startsWith(';'))
      .join('\n');
    expect(code).not.toContain('${isUpdated}');
    // both guard helpers must be present and use the --updated option
    expect(installer).toContain('Function IsUpdatedParam');
    expect(installer).toContain('Function un.IsUpdatedParam');
    expect(installer).toContain('"--updated"');
  });

  it('prompts with No as default and supports /CLEAN_DATA for silent runs', () => {
    expect(installer).toContain('/CLEAN_DATA');
    expect(installer).toContain('MB_DEFBUTTON2');
    expect(installer).toContain('/SD IDNO');
  });

  it('guards deletion (ownership marker, reparse points, protected paths)', () => {
    expect(installer).toContain('Function un.SageDeleteDataDir');
    expect(installer).toContain('Function un.SageCleanupUserData');
    expect(installer).toContain('rd /s /q');
    // reparse-point check via FILE_ATTRIBUTE_REPARSE_POINT (0x400)
    expect(installer).toContain('GetFileAttributesW');
  });
});

describe('electron-builder config', () => {
  it('does not enable the built-in deleteAppDataOnUninstall (no prompt, RMDir /r)', () => {
    expect(builderYml).not.toMatch(/deleteAppDataOnUninstall\s*:\s*true/);
  });
});

describe('launcher .cmd files honor the registry pointer', () => {
  for (const rel of [
    'resources/SageDoctor.cmd',
    'resources/SageWeb.cmd',
    'resources/SageCLI.cmd',
  ]) {
    it(`${rel} reads HKCU\\Software\\Sage\\UserDataDir and exports SAGE_HOME`, () => {
      const content = read(rel);
      expect(content).toContain('HKCU\\Software\\Sage');
      expect(content).toContain('/v UserDataDir');
      expect(content).toContain('SAGE_HOME=%SAGE_POINTER_DIR%\\.sage');
      expect(content).toContain('SAGE_DB_PATH=%SAGE_USER_DATA_DIR%\\sage.db');
    });
  }
});

describe('Electron bootstrap wiring', () => {
  it('imports bootstrapUserData before crashGuard and logger', () => {
    const bootstrapIdx = mainTs.indexOf("from './bootstrapUserData'");
    const crashIdx = mainTs.indexOf("'./crashGuard'");
    const loggerIdx = mainTs.indexOf("from './logger'");
    expect(bootstrapIdx).toBeGreaterThan(-1);
    expect(crashIdx).toBeGreaterThan(bootstrapIdx);
    expect(loggerIdx).toBeGreaterThan(bootstrapIdx);
    // The literal side-effect import must not sneak back in as plain import
    // without the named binding that carries the report getter.
    expect(mainTs).toContain('getUserDataBootstrapReport');
  });

  it('keeps registry key/value + SAGE_HOME env name in sync with the installer', () => {
    expect(bootstrapTs).toContain("SAGE_DATA_REG_KEY = 'HKCU\\\\Software\\\\Sage'");
    expect(bootstrapTs).toContain("SAGE_DATA_REG_VALUE = 'UserDataDir'");
    expect(bootstrapTs).toContain("SAGE_HOME_ENV = 'SAGE_HOME'");
  });
});
