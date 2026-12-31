/**
 * 硬编码 Tailwind 调色板棘轮守卫（2026-12-15，UI 优化批次 2 / P1-8）。
 *
 * 背景：DESIGN.md 要求只用语义 token（bg-surface / text-text-secondary …），
 * 但硬编码调色板 2026-10 审计为 558 处、2026-12 涨到 930 处 / 130 文件
 * （去注释后 929 处 / 129 文件）。
 * 本守卫与 tailwindBgTokens.guard.test.ts 同族：统计 src 生产源码（跳过
 * __tests__ 与 *.test.*）里的 `<utility>-<palette>-<shade>` 类名总数，
 * 断言不超过基线 —— 只降不升。清理存量时请同步下调 BASELINE。
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const SRC_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'src');

/** 2026-12-31 基线：895 处 / 124 文件（UI 去杂乱 P1 批次 B 下调，只允许下调）。 */
const BASELINE = 895;

const PALETTE_INSTANCE =
  /\b(?:bg|text|border|ring|fill|stroke|divide|outline|shadow|accent|caret|placeholder|from|via|to)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}\b/g;

/** 去掉行/块注释（保留换行）——注释里的示例文本不计入基线（如 Button.tsx 注释的 bg-red-500）。 */
function stripComments(source: string): string {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ' '))
    .replace(/(^|[^:])\/\/.*$/gm, (m, p1: string) => p1 + ' '.repeat(m.length - p1.length));
}

function collectSourceFiles(dir: string, acc: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      if (entry !== '__tests__') collectSourceFiles(path, acc);
      continue;
    }
    if (/\.(ts|tsx)$/.test(entry) && !/\.test\./.test(entry) && !/\.spec\./.test(entry)) {
      acc.push(path);
    }
  }
  return acc;
}

describe('硬编码 Tailwind 调色板棘轮守卫', () => {
  it(`生产源码中硬编码调色板类名不超过基线 ${BASELINE} 处（只降不升）`, () => {
    const perFile: Array<{ file: string; count: number }> = [];
    let total = 0;
    for (const path of collectSourceFiles(SRC_DIR)) {
      const source = stripComments(readFileSync(path, 'utf8'));
      const count = source.match(PALETTE_INSTANCE)?.length ?? 0;
      if (count > 0) {
        perFile.push({ file: relative(SRC_DIR, path), count });
        total += count;
      }
    }
    const top = perFile
      .sort((a, b) => b.count - a.count)
      .slice(0, 10)
      .map((e) => `${e.file}(${e.count})`)
      .join(', ');
    expect(
      total,
      `硬编码调色板 ${total} 处，超过基线 ${BASELINE}。请改用语义 token（见 DESIGN.md）。` +
        `当前热点：${top}`,
    ).toBeLessThanOrEqual(BASELINE);
  });
});
