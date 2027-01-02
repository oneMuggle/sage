#!/usr/bin/env node
/**
 * Generate a user-friendly release-notes draft from CHANGELOG.md.
 *
 * Usage: node scripts/generate-release-notes.mjs [version]
 *   - version omitted → newest dated entry in CHANGELOG.md
 *   - output → release-notes/v{version}.md
 *
 * The output is a DRAFT: it regroups technical changelog entries into
 * user-facing sections. A human reviews and polishes it before merge.
 */

<<<<<<< HEAD
import { readFileSync, writeFileSync, existsSync, mkdirSync, unlinkSync } from 'fs';
=======
import { readFileSync, writeFileSync, existsSync, mkdirSync } from 'fs';
>>>>>>> origin/main
import { join, dirname, resolve } from 'path';
import { fileURLToPath } from 'url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const rootDir = join(__dirname, '..');

// Commit types that carry no user-visible meaning.
const INTERNAL_TYPES = new Set(['chore', 'docs', 'test', 'ci', 'build', 'style', 'revert']);

const CONVENTIONAL_RE = /^(feat|fix|perf|refactor|chore|docs|test|ci|build|style|revert)(\([^)]+\))?(!)?:\s*(.+)$/;

function main() {
  const targetVersion = process.argv[2] || null;
  const changelogPath = join(rootDir, 'CHANGELOG.md');
  const releaseNotesDir = join(rootDir, 'release-notes');

  const changelog = readFileSync(changelogPath, 'utf-8');
  const entries = parseChangelog(changelog);

  if (entries.length === 0) {
    console.error('No dated versions found in CHANGELOG.md');
    process.exit(1);
  }

  const entry = targetVersion
    ? entries.find((e) => e.version === targetVersion || e.version === `v${targetVersion}`)
    : entries[0];

  if (!entry) {
    console.error(`Version ${targetVersion} not found in CHANGELOG.md`);
    console.error('Available versions:', entries.map((e) => e.version).join(', '));
    process.exit(1);
  }

  const version = entry.version.replace(/^v/, '');
<<<<<<< HEAD
  // win7 独有：没有用户可见变更的版本跳过生成并清理残留草稿。
  const hasContent =
    entry.major.length + entry.improvements.length + entry.fixes.length + entry.other.length > 0;
  if (!hasContent) {
    const existing = join(releaseNotesDir, `v${version}.md`);
    if (existsSync(existing)) unlinkSync(existing);
    console.log(`Skipped release notes for v${version}: no user-facing changes`);
    return;
  }
=======
>>>>>>> origin/main
  const releaseNotes = generateReleaseNotes(entry);

  if (!existsSync(releaseNotesDir)) {
    mkdirSync(releaseNotesDir, { recursive: true });
  }

  const outputPath = join(releaseNotesDir, `v${version}.md`);
  writeFileSync(outputPath, releaseNotes, 'utf-8');

  console.log(`Generated release notes: release-notes/v${version}.md`);
  console.log('---');
  console.log(releaseNotes);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}

// ─── Parsing ────────────────────────────────────────────────────────────────

export function parseChangelog(markdown) {
  const entries = [];
  const versionRegex = /^## \[([^\]]+)\] - (\d{4}-\d{2}-\d{2})\s*$/gm;
  const matches = Array.from(markdown.matchAll(versionRegex));

  for (let i = 0; i < matches.length; i++) {
    const match = matches[i];
    const endIndex = i + 1 < matches.length ? matches[i + 1].index : markdown.length;
    const body = markdown.slice(match.index + match[0].length, endIndex);

    entries.push({
      version: match[1],
      date: match[2],
      ...classifyBody(body),
    });
  }

  return entries;
}

/** Split a version body into `### Section` blocks. */
function splitSections(body) {
  const sections = [];
  const headerRegex = /^###\s+(.+?)\s*$/gm;
  const headers = Array.from(body.matchAll(headerRegex));

  for (let i = 0; i < headers.length; i++) {
    const start = headers[i].index + headers[i][0].length;
    const end = i + 1 < headers.length ? headers[i + 1].index : body.length;
    // "### Added(office)" → section name "Added"
    const name = headers[i][1].replace(/\(.*?\)\s*$/, '').trim();
    sections.push({ name, body: body.slice(start, end) });
  }

  return sections;
}

/**
 * Bucket every changelog bullet into major / improvements / fixes / other.
 * A bullet prefixed with a conventional-commit type wins over its section.
 */
function classifyBody(body) {
  const buckets = { major: [], improvements: [], fixes: [], other: [] };
  const seen = new Set();

  for (const section of splitSections(body)) {
    for (const raw of parseBulletPoints(section.body)) {
      const classified = classifyBullet(raw, section.name);
      if (!classified) continue;

      const key = `${classified.bucket}|${classified.text.toLowerCase()}`;
      if (seen.has(key)) continue;
      seen.add(key);

      buckets[classified.bucket].push(classified.text);
    }
  }

  return buckets;
}

function classifyBullet(raw, sectionName) {
  const text = raw.trim();
  const match = text.match(CONVENTIONAL_RE);

  if (match) {
    const [, type, , , description] = match;
    if (INTERNAL_TYPES.has(type)) return null;

    const cleaned = cleanText(description);
    if (!cleaned) return null;

    if (type === 'feat') return { bucket: 'major', text: cleaned };
    if (type === 'perf' || type === 'refactor') return { bucket: 'improvements', text: cleaned };
    if (type === 'fix') return { bucket: 'fixes', text: cleaned };
    return null;
  }

  // No conventional prefix — fall back to the section it lives in.
  const cleaned = cleanText(text);
  if (!cleaned) return null;

  switch (sectionName) {
    case 'Added':
      return { bucket: 'major', text: cleaned };
    case 'Fixed':
      return { bucket: 'fixes', text: cleaned };
    case 'Changed':
      return { bucket: 'other', text: cleaned };
    default:
      return null;
  }
}

function parseBulletPoints(sectionBody) {
  const items = [];
  for (const line of sectionBody.split('\n')) {
    const trimmed = line.trim();
    if (!trimmed.startsWith('-') && !trimmed.startsWith('*')) continue;
    const text = trimmed.slice(1).trim();
    if (text) items.push(text);
  }
  return items;
}

/** Strip PR references, markdown links and leftover empty brackets. */
function cleanText(text) {
  return text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[#\d+\]/g, '')
    .replace(/#\d+/g, '')
    .replace(/[(（][\s,，、]*[)）]/g, '')
    .replace(/\[\s*\]/g, '')
    .replace(/\s{2,}/g, ' ')
    .replace(/\s+([,.;:，。；：])/g, '$1')
    .trim();
}

// ─── Rendering ──────────────────────────────────────────────────────────────

export function generateReleaseNotes(entry) {
  const version = entry.version.replace(/^v/, '');
  const lines = [];

  lines.push(`# Sage v${version}`);
  lines.push('');
  lines.push(`> 发布日期：${entry.date} · ${releaseTypeOf(version)}`);
  lines.push('');

  if (entry.major.length > 0) {
    lines.push('## ✨ 新功能');
    lines.push('');
    let inList = false;
    for (const item of entry.major) {
      const name = featureName(item);
      if (name === item.trim()) {
        lines.push(`- ${sentence(item)}`);
        inList = true;
        continue;
      }
      if (inList) {
        lines.push('');
        inList = false;
      }
      lines.push(`### ${name}`);
      lines.push(sentence(item));
      lines.push('');
    }
    if (inList) lines.push('');
  }

  if (entry.improvements.length > 0) {
    lines.push('## 🔧 改进');
    lines.push('');
    for (const item of entry.improvements) {
      lines.push(`- ${sentence(item)}`);
    }
    lines.push('');
  }

  if (entry.fixes.length > 0) {
    lines.push('## 🐛 修复');
    lines.push('');
    for (const item of entry.fixes) {
      lines.push(`- ${sentence(item)}`);
    }
    lines.push('');
  }

  if (entry.other.length > 0) {
    lines.push('## 📦 其他');
    lines.push('');
    for (const item of entry.other) {
      lines.push(`- ${sentence(item)}`);
    }
    lines.push('');
  }

  lines.push('---');
  lines.push('');
  lines.push(
    `**完整技术变更** → [GitHub CHANGELOG](https://github.com/oneMuggle/sage/blob/${changelogBranch(version)}/CHANGELOG.md)`,
  );

  return lines.join('\n');
}

function releaseTypeOf(version) {
  if (version.includes('-alpha')) return 'Alpha 测试版';
  if (version.includes('-beta')) return 'Beta 测试版';
  if (version.includes('-rc')) return '候选发布版';
  return '稳定版';
}

/** Win7 版本的 CHANGELOG 位于 release/win7 分支。 */
function changelogBranch(version) {
  return version.includes('-win7') ? 'release/win7' : 'main';
}

/** Short heading for a feature entry. */
export function featureName(text) {
  // 中文破折号 `——`（无空格）与全角冒号也是常见分隔符。
  const parts = text.split(/\s*[—–]{2,}\s*|\s+[—–]\s+|\s*[:：]\s*|\s*[,，]\s*/);
  let name = (parts[0] || text).trim();
  if (!isBalanced(name)) name = text.trim();
  if (name.length > 48 && isBalanced(name.slice(0, 48))) name = `${name.slice(0, 48).trim()}…`;
  return name;
}

/** 括号是否配对——切分点落在括号内部时回退到完整文本。 */
function isBalanced(text) {
  const open = (text.match(/[（(]/g) || []).length;
  const close = (text.match(/[）)]/g) || []).length;
  return open === close;
}

/** Ensure the entry reads as a complete sentence. */
function sentence(text) {
  if (/[。.!！?？]$/.test(text)) return text;
  return `${text}。`;
}
