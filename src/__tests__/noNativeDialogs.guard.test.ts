/**
 * 原生阻塞弹窗守卫 —— 禁止生产源码调用 window.confirm / window.alert /
 * window.prompt（以及裸 alert()/prompt()）。
 *
 * 背景（2026-12-14）：Electron 渲染进程不支持 window.prompt()（直接抛错崩溃，
 * 见 PR #3786）；window.confirm/alert 阻塞主线程、不适配主题与 i18n。
 * 2026-10 的 UI 审计宣称已清零，但代码在 2026-12 回潮到 14 处 confirm +
 * 5 处裸 alert()。本守卫与 tailwindBgTokens.guard.test.ts 同族：跑在
 * vitest 全量测试里（CI 门禁），防止再次回潮。
 *
 * 正确替代：
 * - 确认框 → shared/ui/ConfirmDialog 的 confirmDialog()
 * - 提示/报错 → sonner 的 toast.error()
 * - 文本输入 → 受控 <Dialog> 表单
 *
 * 注意：只扫描「去掉注释后的生产源码」（跳过 __tests__ 与 *.test.*）。
 * 裸 confirm() 不检测（存在同名本地方法，如 AddProjectDialog 的 confirm()）。
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const SRC_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'src');

/** window.confirm / window.alert / window.prompt 显式调用 */
const WINDOW_DIALOG = /\bwindow\s*\.\s*(confirm|alert|prompt)\s*\(/g;
/** 裸全局 alert()（前置不能是 . 或标识符字符；裸 prompt 不做检测——英文文案里有 "prompt (…)" 字样会误报） */
const BARE_DIALOG = /(?<![.\w$])alert\s*\(/g;

interface Violation {
  file: string;
  line: number;
  token: string;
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

/** 去掉行/块注释（保留换行以保持行号），避免注释里的示例文本误报。 */
function stripComments(source: string): string {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ' '))
    .replace(/(^|[^:])\/\/.*$/gm, (m, p1: string) => p1 + ' '.repeat(m.length - p1.length));
}

function lineAt(source: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index && i < source.length; i += 1) {
    if (source[i] === '\n') line += 1;
  }
  return line;
}

describe('原生阻塞弹窗守卫', () => {
  it('生产源码不得调用 window.confirm / window.alert / window.prompt / alert()', () => {
    const violations: Violation[] = [];
    for (const path of collectSourceFiles(SRC_DIR)) {
      const source = stripComments(readFileSync(path, 'utf8'));
      for (const pattern of [WINDOW_DIALOG, BARE_DIALOG]) {
        pattern.lastIndex = 0;
        let match: RegExpExecArray | null;
        while ((match = pattern.exec(source)) !== null) {
          violations.push({
            file: relative(SRC_DIR, path),
            line: lineAt(source, match.index),
            token: match[0],
          });
        }
      }
    }
    expect(violations).toEqual([]);
  });
});
