/**
 * release-notes 版本号 ↔ 文件名映射。
 *
 * 回归点：parseChangelog() 产出的版本号本身带 `v` 前缀，而 release-notes
 * 文件名也是 `v{version}.md`。若读路径再拼一次 `v`，会得到 `vv...md`。
 */
import { describe, expect, it } from 'vitest';

import { releaseNotesFileName, releaseNotesVersionFromFile } from '../releaseNotesPaths';

describe('releaseNotesFileName', () => {
  it('adds the v prefix when the version has none', () => {
    expect(releaseNotesFileName('0.4.9-alpha.89')).toBe('v0.4.9-alpha.89.md');
  });

  it('keeps a single v prefix when the version already has one', () => {
    expect(releaseNotesFileName('v0.4.9-alpha.89')).toBe('v0.4.9-alpha.89.md');
  });

  it('handles the win7 tag suffix', () => {
    expect(releaseNotesFileName('v0.4.9-alpha.89-win7')).toBe('v0.4.9-alpha.89-win7.md');
  });

  it('trims surrounding whitespace', () => {
    expect(releaseNotesFileName('  v0.4.9-alpha.89  ')).toBe('v0.4.9-alpha.89.md');
  });
});

describe('releaseNotesVersionFromFile', () => {
  it('keeps the v prefix so it matches the parser output', () => {
    expect(releaseNotesVersionFromFile('v0.4.9-alpha.89.md')).toBe('v0.4.9-alpha.89');
  });

  it('round-trips with releaseNotesFileName', () => {
    const version = 'v0.4.9-alpha.89';
    expect(releaseNotesVersionFromFile(releaseNotesFileName(version))).toBe(version);
  });

  it('rejects files that are not release notes', () => {
    expect(releaseNotesVersionFromFile('README.md')).toBeNull();
    expect(releaseNotesVersionFromFile('CHANGELOG.md')).toBeNull();
    expect(releaseNotesVersionFromFile('v0.4.9-alpha.89.txt')).toBeNull();
  });

  it('rejects a bare v file name', () => {
    expect(releaseNotesVersionFromFile('v.md')).toBeNull();
  });
});
