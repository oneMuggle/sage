// @vitest-environment node
//
// build-release-body.mjs 组合 GitHub Release 正文：头部模板 + 用户友好 release-notes。
// 用 spawn 方式跑真实脚本（fixture 走临时目录的 --notes-file / --out，不碰仓库文件）。
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const SCRIPT = fileURLToPath(new URL('../build-release-body.mjs', import.meta.url));

const NOTES = `# Sage v0.4.9-alpha.101

> 发布日期：2026-12-27 · Alpha 测试版

## ✨ 新功能

### 科研工作区灵活性 P1
用户友好的功能描述。

## 🐛 缺陷修复

- 修复了一个问题。

---

**完整技术变更** → [GitHub CHANGELOG](https://github.com/oneMuggle/sage/blob/main/CHANGELOG.md)
`;

let dir;
let notesFile;
let outFile;

function run(args = []) {
  return spawnSync(process.execPath, [SCRIPT, ...args], {
    encoding: 'utf-8',
    cwd: dir,
  });
}

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'release-body-'));
  notesFile = join(dir, 'notes.md');
  outFile = join(dir, 'body.md');
  writeFileSync(notesFile, NOTES);
});

afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

describe('build-release-body.mjs', () => {
  it('main 变体：tier 提示 + notes 正文（去掉重复 H1）', () => {
    const result = run([
      '--tag',
      'v0.4.9-alpha.101',
      '--notes-file',
      notesFile,
      '--out',
      outFile,
    ]);
    expect(result.status).toBe(0);

    const body = readFileSync(outFile, 'utf-8');
    expect(body).toContain('## 🧪 Sage v0.4.9-alpha.101');
    expect(body).toContain('> **This is a ALPHA release.**');
    expect(body).toContain('⚠️ 仅供 Sage 贡献者使用，可能含已知 bug。');
    // notes 的 H1 标题不重复出现
    expect(body).not.toContain('# Sage v0.4.9-alpha.101');
    // notes 正文保留
    expect(body).toContain('> 发布日期：2026-12-27 · Alpha 测试版');
    expect(body).toContain('### 科研工作区灵活性 P1');
    expect(body).toContain('**完整技术变更**');
  });

  it('win7 变体：保留 win7 模板（下载表/前置/排查/风险）+ notes 追加在后', () => {
    const result = run([
      '--tag',
      'v0.4.9-alpha.101-win7',
      '--notes-file',
      notesFile,
      '--out',
      outFile,
    ]);
    expect(result.status).toBe(0);

    const body = readFileSync(outFile, 'utf-8');
    expect(body).toContain('## Sage v0.4.9-alpha.101-win7 (Win7 LTS) — Windows 7 SP1 x64 ONLY');
    expect(body).toContain('> **Tier**: ALPHA');
    expect(body).toContain('### Downloads — Win7 LTS 提供三个版本');
    expect(body).toContain('`Sage-Setup-*-win7-core.exe`');
    expect(body).toContain('`Sage-Setup-*-win7-cython.exe`');
    expect(body).toContain('### Win7 前置');
    expect(body).toContain('### 风险声明');
    expect(body).toContain(
      'https://github.com/oneMuggle/sage/blob/v0.4.9-alpha.101-win7/docs/technical/31-win7-lts.md',
    );
    expect(body).toContain('## ✨ 新功能');
    // 下载表在 notes 之前（用户先看到模板信息再看到更新内容）
    expect(body.indexOf('### Downloads')).toBeLessThan(body.indexOf('## ✨ 新功能'));
    expect(body).not.toContain('# Sage v0.4.9-alpha.101\n');
  });

  it('-win7 tag 缺省推断为 win7 变体', () => {
    const result = run([
      '--tag',
      'v0.4.9-alpha.101-win7',
      '--notes-file',
      notesFile,
      '--out',
      outFile,
    ]);
    expect(result.status).toBe(0);
    expect(readFileSync(outFile, 'utf-8')).toContain('(Win7 LTS)');
  });

  it('stable tag 用 STABLE 文案，不带预发布提示', () => {
    const result = run([
      '--tag',
      'v1.0.0',
      '--notes-file',
      notesFile,
      '--out',
      outFile,
    ]);
    expect(result.status).toBe(0);
    const body = readFileSync(outFile, 'utf-8');
    expect(body).toContain('> **This is a STABLE release.**');
    expect(body).toContain('✅ 稳定版，推荐所有用户升级。');
    expect(body).not.toContain('ALPHA');
  });

  it('不传 --out 时正文输出到 stdout', () => {
    const result = run(['--tag', 'v0.4.9-beta.1', '--notes-file', notesFile]);
    expect(result.status).toBe(0);
    expect(result.stdout).toContain('## 🧪 Sage v0.4.9-beta.1');
    expect(result.stdout).toContain('⚠️ 公开测试版，欢迎反馈 issue。');
  });

  it('notes 文件缺失时非零退出并指出路径', () => {
    const result = run([
      '--tag',
      'v0.4.9-alpha.101',
      '--notes-file',
      join(dir, 'does-not-exist.md'),
      '--out',
      outFile,
    ]);
    expect(result.status).not.toBe(0);
    expect(result.stderr).toContain('release notes not found');
  });

  it('--repo 覆盖默认仓库地址', () => {
    const result = run([
      '--tag',
      'v0.4.9-alpha.101-win7',
      '--repo',
      'someone/fork',
      '--notes-file',
      notesFile,
      '--out',
      outFile,
    ]);
    expect(result.status).toBe(0);
    const body = readFileSync(outFile, 'utf-8');
    expect(body).toContain('https://github.com/someone/fork/releases');
    expect(body).toContain('https://github.com/someone/fork/blob/v0.4.9-alpha.101-win7/');
  });
});
