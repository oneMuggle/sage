/**
 * 弹窗基座收敛棘轮守卫（2026-12-31，UI 去杂乱 P1 批次 B）。
 *
 * 背景：弹窗实现分散在 @headlessui/react（8 个文件）、手写 `fixed inset-0`
 * 遮罩（40 处）与 Radix Dialog 三套并存，遮罩 / Esc / 焦点陷阱行为不一致。
 * 本批把 shared/ui/Modal 基座与 3 个独立弹窗收敛到 Radix Dialog
 * （shared/ui/Dialog），模式同 notifyGuard / tailwindPalette 守卫同族：只降不升。
 *
 * 1. 生产源码 import '@headlessui/react' 的文件集合 ⊆ HEADLESSUI_BASELINE
 *    （剩余 4 个抽屉待后续批次迁移，迁移一个从名单删一行）。
 * 2. 生产源码 `fixed inset-0` 出现总数 ≤ FIXED_INSET_BASELINE。
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const SRC_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'src');

/** 2026-12-31 基线：4 个抽屉文件（只允许下调）。 */
const HEADLESSUI_BASELINE = new Set<string>([
  'features/rules/AiRulePatchDrawer.tsx',
  'features/rules/EffectiveRulesDrawer.tsx',
  'features/rules/RuleEditorShell.tsx',
  'widgets/sidebar/sections/GitDiffDrawer.tsx',
]);

/** 2026-12-31 基线：31 处（只允许下调）。 */
const FIXED_INSET_BASELINE = 31;

const HEADLESSUI_IMPORT = /^[ \t]*import\b[^\n]*\bfrom[ \t]*['"]@headlessui\/react['"]/m;
const FIXED_INSET = /fixed inset-0/g;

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

describe('弹窗基座收敛棘轮守卫', () => {
  it("生产源码 import '@headlessui/react' 的文件必须在基线名单内（只降不升）", () => {
    const offenders: string[] = [];
    for (const path of collectSourceFiles(SRC_DIR)) {
      if (!HEADLESSUI_IMPORT.test(readFileSync(path, 'utf8'))) continue;
      const rel = relative(SRC_DIR, path).split('\\').join('/');
      if (!HEADLESSUI_BASELINE.has(rel)) offenders.push(rel);
    }
    expect(
      offenders,
      `新增了 import '@headlessui/react' 的文件：${offenders.join(', ')}。` +
        '请改用 shared/ui/Dialog（Radix Dialog）或 shared/ui/Modal。',
    ).toEqual([]);
  });

  it('生产源码手写 fixed inset-0 遮罩总数不超过基线（只降不升）', () => {
    const counts: Array<{ file: string; count: number }> = [];
    let total = 0;
    for (const path of collectSourceFiles(SRC_DIR)) {
      const matches = readFileSync(path, 'utf8').match(FIXED_INSET);
      if (!matches) continue;
      const rel = relative(SRC_DIR, path).split('\\').join('/');
      counts.push({ file: rel, count: matches.length });
      total += matches.length;
    }
    counts.sort((a, b) => b.count - a.count);
    const top = counts
      .slice(0, 10)
      .map((c) => `${c.file} (${c.count})`)
      .join(', ');
    expect(
      total,
      `手写 fixed inset-0 遮罩共 ${total} 处，超过基线 ${FIXED_INSET_BASELINE}。` +
        `热点：${top}。新弹窗请用 shared/ui/Dialog（Radix）或 shared/ui/Modal。`,
    ).toBeLessThanOrEqual(FIXED_INSET_BASELINE);
  });
});
