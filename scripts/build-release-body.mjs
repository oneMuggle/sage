#!/usr/bin/env node
/**
 * Compose the GitHub Release body from a header template + user-friendly
 * release-notes file (release-notes/v{version}.md).
 *
 * Usage: node scripts/build-release-body.mjs --tag v0.4.9-alpha.101
 *          [--variant main|win7] [--repo oneMuggle/sage]
 *          [--notes-file <path>] [--out <path>]
 *
 *   - variant defaults to win7 when the tag carries the `-win7` suffix
 *   - notes file defaults to release-notes/v{version}.md (missing → exit 1;
 *     the release workflow generates a draft before calling this script)
 *   - without --out the body is printed to stdout
 *
 * The notes file supplies the user-facing content; this script only adds the
 * release header (tier banner + win7 downloads/pre-flight template) so the
 * GitHub Release page leads with user-friendly notes instead of the
 * auto-generated PR list (which GitHub appends below the body).
 */

import { readFileSync, writeFileSync } from 'fs';
import { join, dirname, resolve } from 'path';
import { fileURLToPath } from 'url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const rootDir = join(__dirname, '..');

export function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i];
    if (!flag.startsWith('--')) continue;
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) {
      throw new Error(`Missing value for ${flag}`);
    }
    args[flag.slice(2)] = value;
    i++;
  }
  return args;
}

export function releaseTierOf(tag) {
  if (tag.includes('-alpha')) return 'alpha';
  if (tag.includes('-beta')) return 'beta';
  if (tag.includes('-rc')) return 'rc';
  return 'stable';
}

const MAIN_TIER_BANNER = {
  alpha: { label: 'ALPHA', line: '⚠️ 仅供 Sage 贡献者使用，可能含已知 bug。' },
  beta: { label: 'BETA', line: '⚠️ 公开测试版，欢迎反馈 issue。' },
  rc: { label: 'RELEASE CANDIDATE', line: '✅ 准稳定版，推荐广泛测试。' },
  stable: { label: 'STABLE', line: '✅ 稳定版，推荐所有用户升级。' },
};

const WIN7_TIER_LINE = {
  alpha: '⚠️ 仅供 Sage 贡献者使用。',
  beta: '⚠️ 公开测试版。',
  rc: '✅ 准稳定版。',
  stable: '✅ 稳定版，推荐 Win7 用户升级。',
};

/** Drop the notes file's leading `# Sage ...` H1 (the body has its own header). */
export function stripLeadingTitle(markdown) {
  const lines = markdown.trim().split('\n');
  if (lines[0]?.startsWith('# ')) {
    lines.shift();
    while (lines[0] !== undefined && lines[0].trim() === '') lines.shift();
  }
  return lines.join('\n').trim();
}

export function buildMainBody({ tag, notes }) {
  const tier = MAIN_TIER_BANNER[releaseTierOf(tag)];
  return [
    `## 🧪 Sage ${tag}`,
    '',
    `> **This is a ${tier.label} release.**`,
    `> ${tier.line}`,
    '',
    stripLeadingTitle(notes),
    '',
  ].join('\n');
}

export function buildWin7Body({ tag, repo, notes }) {
  const tier = releaseTierOf(tag);
  return [
    `## Sage ${tag} (Win7 LTS) — Windows 7 SP1 x64 ONLY`,
    '',
    '> ⚠️ **此版本专为 Windows 7 SP1 x64 设计**。',
    `> Win10+ 用户请改用 [main release](https://github.com/${repo}/releases)。`,
    '',
    `> **Tier**: ${tier === 'stable' ? 'STABLE' : tier.toUpperCase()}`,
    `> ${WIN7_TIER_LINE[tier]}`,
    '',
    '### Downloads — Win7 LTS 提供三个版本',
    '',
    '| File | 模式 | 备注 |',
    '| --- | --- | --- |',
    '| `Sage-Setup-*-win7.exe` | 源码模式 | ✅ **推荐**，含内置模型，离线即开即用 |',
    '| `Sage-Setup-*-win7-core.exe` | 源码模式（无模型） | 轻量；安装后需通过设置页「组件管理」或 SageDoctor 导入 `.sagepkg` 以启用语义检索/OCR |',
    '| `Sage-Setup-*-win7-cython.exe` | Cython 代码保护 | ⚠️ **实验性**，代码保护但有打包风险 |',
    '| `embedding-bge-small-zh-*.sagepkg` | 离线组件包 | 配合 core 包必选；语义嵌入模型，签名可在设置页「组件管理」导入 |',
    '| `ocr-models-ppocr-*.sagepkg` | 离线组件包 | 可选；OCR 模型组件包 |',
    '',
    '如果不确定该选哪个，请优先使用源码模式（`-win7.exe`，无 `-cython` / `-core` 后缀）。',
    '',
    '### Win7 前置',
    '',
    '- **KB3033929** (SHA-2 代码签名支持, 2016 年发布) — Win7 SP1 必装, 否则 Sage.exe 启动被拒',
    '- x64 only (Electron 21 不支持 Win7 32-bit)',
    '',
    '### 启动失败排查',
    '',
    '启动后白屏/闪退？Sage 在 `%AppData%\\Sage\\diagnostic-*.log` 写入诊断报告，',
    '请将最近一份附到 GitHub Issue。',
    '',
    '### 风险声明',
    '',
    '⚠️ 本分支基于 EOL 技术栈 (Electron 21.4.4 + Python 3.8 + Chromium 106)。',
    `详见 [\`docs/technical/31-win7-lts.md\`](https://github.com/${repo}/blob/${tag}/docs/technical/31-win7-lts.md) §6。`,
    '',
    '---',
    '',
    stripLeadingTitle(notes),
    '',
  ].join('\n');
}

export function buildReleaseBody({ tag, variant, repo, notes }) {
  const resolvedVariant = variant || (tag.endsWith('-win7') ? 'win7' : 'main');
  if (resolvedVariant === 'win7') return buildWin7Body({ tag, repo, notes });
  if (resolvedVariant === 'main') return buildMainBody({ tag, notes });
  throw new Error(`Unknown variant: ${resolvedVariant} (expected main|win7)`);
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const tag = args.tag;
  if (!tag) {
    console.error('Usage: node scripts/build-release-body.mjs --tag <tag> [--variant main|win7]');
    process.exit(1);
  }
  const version = tag.replace(/^v/, '');
  const repo = args.repo || 'oneMuggle/sage';
  const notesFile = resolve(args['notes-file'] || join(rootDir, 'release-notes', `v${version}.md`));

  let notes;
  try {
    notes = readFileSync(notesFile, 'utf-8');
  } catch {
    console.error(`release notes not found: ${notesFile}`);
    process.exit(1);
  }
  if (!notes.trim()) {
    console.error(`release notes empty: ${notesFile}`);
    process.exit(1);
  }

  const body = buildReleaseBody({ tag, variant: args.variant, repo, notes });
  if (args.out) {
    writeFileSync(resolve(args.out), body, 'utf-8');
    console.log(`Wrote release body: ${args.out}`);
  } else {
    process.stdout.write(body);
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
