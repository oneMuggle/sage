# Sage UI 优化批次 2（P1 精选）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 落地 2026-12-14 UI 优化建议中 P1 批次经调研后仍存在的 4 个真实缺口：主题预设首屏预注入（防主题色闪烁）、硬编码调色板棘轮守卫（防 token 债务增长）、长文本粘贴自动转文本附件、侧栏/命令面板/Knowledge 视图标题 i18n 补齐。

**Architecture:** 全部改动限定在 `src/` 前端 + `index.html` 内联脚本。沿用既有分层与既有原语：主题快照由 `entities/theme` 纯函数生成、`ThemeProvider` 落盘、`index.html` 首屏回放；调色板守卫仿 `src/__tests__/tailwindBgTokens.guard.test.ts` 的 vitest 源码守卫模式；长文本粘贴在既有 `useFileUpload.handlePaste` 中走既有 `addFile` 附件管道；i18n 扩展现有 `locales/{zh,en}/chatAndSider.ts` 词典并替换三处硬编码中文。

**Tech Stack:** React 18 + TypeScript + Vite、vitest + @testing-library/react（jsdom）、既有 `shared/ui` 与 i18n 轻量词典（`translateStatic` / `useI18n`）。

**Spec/依据:** 2026-12-14 UI 优化建议 P1 项（P1-8 设计 token 债务与门禁、P1-9 附件与文件交互、P1-14 多端同源 i18n 补齐）。调研确认同批建议中的 P1-10（Mermaid 放大预览）、P1-11（设置项级搜索+跳转）已在既有代码落地，不再重复做。

**范围说明：**
- 本批次 4 个任务：Task 1 主题预设首屏快照预注入；Task 2 硬编码调色板棘轮守卫（基线 930 处 / 130 文件，只降不升）；Task 3 长文本粘贴转 `.txt` 附件；Task 4 侧栏导航 / 命令面板 / Knowledge 视图标题 i18n 补齐。
- 不做：调色板 930 处批量清理（单独立项）、自定义 CSS 主题的首屏预注入（依赖异步拉取，留作后续）、transcript 虚拟化 / 命令注册表重构 / Quick Chat 浮窗（P2 或更大批次）。

## Global Constraints

- **工作区**：worktree `/home/fz/project/sage/.worktrees/feat-ui-optimization-p1`，分支 `feat/ui-optimization-p1`（基线 `origin/main@0e12e1854`）。
- **不新增依赖**：`package.json` 不改。
- **样式只用语义 token**（`bg-surface`/`text-text-secondary`/`border-border` 等）；本批次 Task 2 之后新增硬编码调色板会触发守卫失败。
- **架构棘轮**（`node scripts/architecture-check.mjs` 必须通过）：baselined 文件不得增长（`Sidebar.tsx` 776 行、`CommandPalette.tsx` 697 行、`ThemeProvider.tsx` 336 行、`useFileUpload.ts` 约 330 行——均不在 baseline 或余量充足；动手后跑架构检查确认）。新文件 ≤ 800 行。
- **FSD 边界**：`entities` 不可 import `features/widgets/pages`；`shared` 不可 import 任何上层；`widgets` 可 import `features/entities/shared`。
- **i18n**：新增 key 同时写 zh 与 en（`translations.ts` 以 `Record<TranslationKey, string>` 约束 en 必须齐全）。
- **测试**：`export PATH="/home/fz/.nvm/versions/node/v25.9.0/bin:$PATH" && npx vitest run <paths>`；`npm run typecheck`；`npm run lint`；`node scripts/architecture-check.mjs`。
- **TDD**：先写失败测试 → 实现 → 跑绿 → commit（conventional commits）。

---

### Task 1: 主题预设首屏预注入（preset 调色板快照，防主题色闪烁）

**为什么**：`index.html` 首屏脚本只预置了 `data-theme`/`.dark`（防亮暗闪烁），但非默认预设的 `--color-*` CSS 变量仅在 `ThemeProvider` 挂载后才 `setProperty` → 启动首帧先渲染默认 indigo 配色再跳到用户选定预设，出现主题色闪烁。参考 deepseek/opencode「首屏同步注入主题防闪烁」。

**Files:**
- Create: `src/entities/theme/preloadSnapshot.ts`
- Modify: `src/app/providers/ThemeProvider.tsx`（`applyThemeColors` 复用 builder；预设应用 effect 中落快照）
- Modify: `index.html`（首个内联主题脚本追加快照回放）
- Test: `src/entities/theme/__tests__/preloadSnapshot.test.ts`（新建）

**Interfaces:**
- Consumes: `DEFAULT_THEME_ID` / `getThemeById(id)` / `ThemeColors`（`entities/theme/presets.ts`，已有）。
- Produces（新模块导出）：
```ts
export const THEME_PRELOAD_SNAPSHOT_KEY = 'sage-theme-snapshot';
export interface ThemePreloadSnapshot { mode: 'light' | 'dark'; vars: Record<string, string>; }
export function buildPresetVars(colors: ThemeColors): Record<string, string>;
export function buildThemePreloadSnapshot(resolved: 'light' | 'dark', presetId: string): ThemePreloadSnapshot;
export function saveThemePreloadSnapshot(snapshot: ThemePreloadSnapshot): void;
export function readThemePreloadSnapshot(): ThemePreloadSnapshot | null;
```

- [x] **Step 1: 写失败测试** —— 新建 `src/entities/theme/__tests__/preloadSnapshot.test.ts`：

```ts
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { beforeEach, describe, expect, it } from 'vitest';

import { DEFAULT_THEME_ID, type ThemeColors } from '../presets';
import {
  THEME_PRELOAD_SNAPSHOT_KEY,
  buildPresetVars,
  buildThemePreloadSnapshot,
  readThemePreloadSnapshot,
  saveThemePreloadSnapshot,
} from '../preloadSnapshot';

const COLORS: ThemeColors = {
  primary: '#4f46e5',
  primaryHover: '#4338ca',
  secondary: '#10b981',
  accent: '#f59e0b',
  bg: '#ffffff',
  bgMuted: '#f9fafb',
  bgSubtle: '#f3f4f6',
  bgHover: '#f3f4f6',
  bgActive: '#e0e7ff',
  surface: '#ffffff',
  surfaceElevated: '#ffffff',
  text: '#111827',
  textSecondary: '#4b5563',
  textMuted: '#9ca3af',
  textInverse: '#ffffff',
  border: '#e5e7eb',
  borderHover: '#d1d5db',
  success: '#10b981',
  error: '#ef4444',
  warning: '#f59e0b',
  info: '#3b82f6',
  overlay: 'rgba(0, 0, 0, 0.5)',
};

describe('theme preload snapshot', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('buildPresetVars maps camelCase keys to --color-* vars and -rgb tuples', () => {
    const vars = buildPresetVars(COLORS);
    expect(vars['--color-primary']).toBe('#4f46e5');
    expect(vars['--color-primary-rgb']).toBe('79 70 229');
    expect(vars['--color-surface-elevated']).toBe('#ffffff');
    expect(vars['--color-overlay']).toBe('rgba(0, 0, 0, 0.5)');
    // rgba 值不生成 -rgb 变体（与 ThemeProvider 既有 applyThemeColors 语义一致）
    expect(vars['--color-overlay-rgb']).toBeUndefined();
  });

  it('buildThemePreloadSnapshot returns empty vars for the default preset', () => {
    expect(buildThemePreloadSnapshot('dark', DEFAULT_THEME_ID).vars).toEqual({});
  });

  it('buildThemePreloadSnapshot picks light/dark colors for a non-default preset', () => {
    const light = buildThemePreloadSnapshot('light', 'ocean');
    const dark = buildThemePreloadSnapshot('dark', 'ocean');
    expect(light.mode).toBe('light');
    expect(dark.mode).toBe('dark');
    expect(Object.keys(light.vars).length).toBeGreaterThan(0);
    expect(dark.vars['--color-bg']).not.toBe(light.vars['--color-bg']);
  });

  it('save/read round-trips and rejects malformed snapshots', () => {
    expect(readThemePreloadSnapshot()).toBeNull();
    saveThemePreloadSnapshot({ mode: 'dark', vars: { '--color-bg': '#000000' } });
    expect(JSON.parse(localStorage.getItem(THEME_PRELOAD_SNAPSHOT_KEY) ?? '{}').mode).toBe('dark');
    expect(readThemePreloadSnapshot()).toEqual({
      mode: 'dark',
      vars: { '--color-bg': '#000000' },
    });
    localStorage.setItem(THEME_PRELOAD_SNAPSHOT_KEY, '{oops');
    expect(readThemePreloadSnapshot()).toBeNull();
    localStorage.setItem(THEME_PRELOAD_SNAPSHOT_KEY, JSON.stringify({ mode: 'blue', vars: {} }));
    expect(readThemePreloadSnapshot()).toBeNull();
  });

  it('index.html inline pre-paint script replays the snapshot before the bundle loads', () => {
    const html = readFileSync(
      fileURLToPath(new URL('../../../../index.html', import.meta.url)),
      'utf8',
    );
    expect(html).toContain(THEME_PRELOAD_SNAPSHOT_KEY);
    expect(html).toContain('setProperty');
  });
});
```

跑：`npx vitest run src/entities/theme/__tests__/preloadSnapshot.test.ts` → FAIL（模块不存在）。

- [x] **Step 2: 实现新模块** —— 新建 `src/entities/theme/preloadSnapshot.ts`：

```ts
/**
 * 主题首屏预注入快照（2026-12-15，UI 优化批次 2 / P1-8 防主题色闪烁）。
 *
 * index.html 的首屏内联脚本读取本快照并直接写 --color-* CSS 变量，
 * 避免非默认预设（或暗色预设）在 ThemeProvider 挂载前先按默认配色渲染。
 * 快照由 ThemeProvider 在应用模式/预设后写入 —— 单一事实来源，index.html
 * 无需重复预设表。自定义 CSS 主题（异步 <style> 注入）不在本快照范围。
 */
import { DEFAULT_THEME_ID, getThemeById, type ThemeColors } from './presets';

export const THEME_PRELOAD_SNAPSHOT_KEY = 'sage-theme-snapshot';

export interface ThemePreloadSnapshot {
  /** 写入快照时的解析模式；首屏解析结果不一致时不应用 vars（避免错配）。 */
  mode: 'light' | 'dark';
  /** 展开后的 CSS 变量表（`--color-xxx` / `--color-xxx-rgb` → 值）。 */
  vars: Record<string, string>;
}

function camelToCssVar(camel: string): string {
  return `--color-${camel.replace(/([A-Z])/g, '-$1').toLowerCase()}`;
}

function hexToRgbTuple(hex: string): string | null {
  if (!/^#[0-9a-fA-F]{6}$/.test(hex)) return null;
  const clean = hex.slice(1);
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return `${r} ${g} ${b}`;
}

/** 预设颜色表 → CSS 变量表（非 rgba 值附带 -rgb 三元组）。 */
export function buildPresetVars(colors: ThemeColors): Record<string, string> {
  const vars: Record<string, string> = {};
  for (const [key, value] of Object.entries(colors)) {
    const cssVar = camelToCssVar(key);
    vars[cssVar] = value;
    if (!value.startsWith('rgba')) {
      const rgb = hexToRgbTuple(value);
      if (rgb) vars[`${cssVar}-rgb`] = rgb;
    }
  }
  return vars;
}

export function buildThemePreloadSnapshot(
  resolved: 'light' | 'dark',
  presetId: string,
): ThemePreloadSnapshot {
  const preset = presetId !== DEFAULT_THEME_ID ? getThemeById(presetId) : undefined;
  if (!preset) return { mode: resolved, vars: {} };
  return {
    mode: resolved,
    vars: buildPresetVars(resolved === 'dark' ? preset.darkColors : preset.colors),
  };
}

export function saveThemePreloadSnapshot(snapshot: ThemePreloadSnapshot): void {
  try {
    localStorage.setItem(THEME_PRELOAD_SNAPSHOT_KEY, JSON.stringify(snapshot));
  } catch {
    /* localStorage 不可用（隐私模式等）→ 首屏按默认配色，由 ThemeProvider 补 */
  }
}

export function readThemePreloadSnapshot(): ThemePreloadSnapshot | null {
  try {
    const raw = localStorage.getItem(THEME_PRELOAD_SNAPSHOT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ThemePreloadSnapshot>;
    if (
      (parsed.mode === 'light' || parsed.mode === 'dark') &&
      parsed.vars &&
      typeof parsed.vars === 'object'
    ) {
      return { mode: parsed.mode, vars: parsed.vars };
    }
  } catch {
    /* 损坏的快照按无快照处理 */
  }
  return null;
}
```

- [x] **Step 3: ThemeProvider 接线** —— `src/app/providers/ThemeProvider.tsx`：
  1. import 增加：`import { buildPresetVars, buildThemePreloadSnapshot, saveThemePreloadSnapshot } from '../../entities/theme/preloadSnapshot';`
  2. `applyThemeColors` 改用 `buildPresetVars`（保持对 DOM 的行为等价）：
```ts
/** 应用主题预设颜色到 CSS 自定义属性 */
function applyThemeColors(colors: ThemeColors): void {
  if (typeof document === 'undefined') return;
  const vars = buildPresetVars(colors);
  const root = document.documentElement.style;
  for (const [prop, value] of Object.entries(vars)) {
    root.setProperty(prop, value);
  }
}
```
  （同时删除原先的局部 `hexToRgbTuple`/`camelToCssVar` 若因此不再被引用；若仍被其他函数引用则保留。）
  3. 预设应用 effect 改为同时落快照：
```ts
  useEffect(() => {
    if (activeSource.kind !== 'preset') {
      // CSS 主题走自注入 <style>；清掉 preset 快照 vars（保留 mode）防陈旧配色
      saveThemePreloadSnapshot({ mode: resolved, vars: {} });
      return;
    }
    const preset = getThemeById(activeSource.id);
    if (preset && activeSource.id !== DEFAULT_THEME_ID) {
      applyThemeColors(resolved === 'dark' ? preset.darkColors : preset.colors);
      saveThemePreloadSnapshot(buildThemePreloadSnapshot(resolved, activeSource.id));
    } else {
      resetThemeColors();
      saveThemePreloadSnapshot({ mode: resolved, vars: {} });
    }
  }, [resolved, activeSource]);
```

- [x] **Step 4: index.html 首屏脚本回放快照** —— 改首个 `<script>`（在 `document.documentElement.classList.add('dark')` 之后追加，保持 ES5 风格）：

```js
          try {
            var raw = localStorage.getItem('sage-theme-snapshot');
            if (raw) {
              var snap = JSON.parse(raw);
              if (snap && snap.mode === resolved && snap.vars) {
                for (var key in snap.vars) {
                  if (Object.prototype.hasOwnProperty.call(snap.vars, key) && key.indexOf('--color-') === 0) {
                    document.documentElement.style.setProperty(key, snap.vars[key]);
                  }
                }
              }
            }
          } catch (e2) {
            // 快照不可用时静默跳过，ThemeProvider 挂载后会补上主题颜色
          }
```

- [x] **Step 5: 跑绿 + 回归 + 提交**

```bash
npx vitest run src/entities/theme src/app/providers src/__tests__ 2>&1 | tail -15
npm run typecheck && npm run lint
git add -A && git commit -m "feat(theme): 首屏预注入 preset 调色板快照，消除主题预设启动闪烁"
```
（`src/app/providers` 下如有 ThemeProvider 既有测试需确认通过；若测试断言 root style 行为变化，按等价语义核对。）

---

### Task 2: 硬编码 Tailwind 调色板棘轮守卫（token 债务防增长）

**为什么**：2026-10 审计时 558 处硬编码调色板，2026-12 涨到 **930 处 / 130 文件**（违背 `DESIGN.md`「只用语义 token」）。批量清理需单独立项；先上**棘轮守卫**（只降不升），与 `src/__tests__/tailwindBgTokens.guard.test.ts` 同族，随全量 vitest 进 CI。

**Files:**
- Create: `src/__tests__/tailwindPalette.guard.test.ts`

**Interfaces:** 无生产代码改动；守卫断言。

- [x] **Step 1: 写守卫测试（当前即绿，属棘轮型门禁）** —— 新建 `src/__tests__/tailwindPalette.guard.test.ts`：

```ts
/**
 * 硬编码 Tailwind 调色板棘轮守卫（2026-12-15，UI 优化批次 2 / P1-8）。
 *
 * 背景：DESIGN.md 要求只用语义 token（bg-surface / text-text-secondary …），
 * 但硬编码调色板 2026-10 审计为 558 处、2026-12 涨到 930 处 / 130 文件。
 * 本守卫与 tailwindBgTokens.guard.test.ts 同族：统计 src 生产源码（跳过
 * __tests__ 与 *.test.*）里的 `<utility>-<palette>-<shade>` 类名总数，
 * 断言不超过基线 —— 只降不升。清理存量时请同步下调 BASELINE。
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const SRC_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'src');

/** 2026-12-15 基线：930 处 / 130 文件（只允许下调）。 */
const BASELINE = 930;

const PALETTE_INSTANCE =
  /\b(?:bg|text|border|ring|fill|stroke|divide|outline|shadow|accent|caret|placeholder|from|via|to)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}\b/g;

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
      const source = readFileSync(path, 'utf8');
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
```

- [x] **Step 2: 跑绿 + 提交**

```bash
npx vitest run src/__tests__/tailwindPalette.guard.test.ts 2>&1 | tail -8
npm run typecheck && npm run lint
git add -A && git commit -m "test(ui): 新增硬编码 Tailwind 调色板棘轮守卫（基线 930，只降不升）"
```

---

### Task 3: 长文本粘贴自动转文本附件

**为什么**：当前 `useFileUpload.handlePaste` 只处理剪贴板里的文件/图片；粘贴大段文本会把整屏文字灌进 textarea。对标 pi「>10 行 paste 转 `[paste #1 +N lines]` 附件」与 ZCode `chat-long-paste-text-attachment`：超阈值文本自动转成 `.txt` 附件走既有附件管道（chip 可见、可删除、随消息上传）。

**Files:**
- Modify: `src/shared/lib/hooks/useFileUpload.ts`
- Modify: `src/shared/lib/i18n/locales/zh/chatAndSider.ts`、`src/shared/lib/i18n/locales/en/chatAndSider.ts`（新增文件名 key）
- Test: `src/shared/lib/hooks/__tests__/useFileUpload.test.ts`（追加用例）

**Interfaces:**
- Consumes: 既有 `addFile(file: File)`、`filesRef`/`imagesRef`、`translateStatic`（`shared/lib/i18n/translations`，纯 TS，可在 hook 中直接调用）；既有 `CHAT_DOCUMENT_EXTENSIONS`（确认含 `txt`）。
- Produces（从 `useFileUpload.ts` 导出）：
```ts
export const LONG_PASTE_CHAR_THRESHOLD = 2000;
export const LONG_PASTE_LINE_THRESHOLD = 20;
export function shouldConvertPasteToAttachment(text: string): boolean;
export function buildPastedTextFileName(existing: ReadonlyArray<{ name: string }>, baseName: string): string;
```

- [x] **Step 1: 写失败测试**（追加到 `useFileUpload.test.ts`，沿用其 `mockFileReader` / `renderHook` 帮手）：

```ts
  describe('长文本粘贴转附件', () => {
    function pasteEvent(text: string, withFile = false) {
      const preventDefault = vi.fn();
      const items = withFile
        ? [
            {
              kind: 'file',
              type: 'text/plain',
              getAsFile: () => makeFile('clip.txt', 'text/plain'),
            },
          ]
        : [];
      return {
        preventDefault,
        clipboardData: { items, getData: () => text },
      } as unknown as React.ClipboardEvent;
    }

    it('超过阈值的长文本粘贴 → 转成 .txt 附件（走既有 files 通道）并阻止默认粘贴', () => {
      const flush = mockFileReader();
      const { result } = renderHook(() => useFileUpload());
      const evt = pasteEvent('line\n'.repeat(300)); // 1500 字但 300 行 → 触发行阈值
      act(() => {
        result.current.handlePaste(evt);
        flush();
      });
      expect(evt.preventDefault).toHaveBeenCalled();
      expect(result.current.files).toHaveLength(1);
      expect(result.current.files[0].type).toBe('text/plain');
      expect(result.current.files[0].name.endsWith('.txt')).toBe(true);
      expect(result.current.files[0].status).toBe('ready');
    });

    it('短文本粘贴保持默认行为（不拦截、不产生附件）', () => {
      const { result } = renderHook(() => useFileUpload());
      const evt = pasteEvent('hello world');
      act(() => {
        result.current.handlePaste(evt);
      });
      expect(evt.preventDefault).not.toHaveBeenCalled();
      expect(result.current.files).toHaveLength(0);
    });

    it('连续粘贴长文本 → 文件名自动去重（-2 后缀）', () => {
      const flush = mockFileReader();
      const { result } = renderHook(() => useFileUpload());
      act(() => {
        result.current.handlePaste(pasteEvent('x'.repeat(2001)));
        flush();
      });
      act(() => {
        result.current.handlePaste(pasteEvent('y'.repeat(2001)));
        flush();
      });
      expect(result.current.files).toHaveLength(2);
      expect(result.current.files[0].name).not.toBe(result.current.files[1].name);
      expect(result.current.files[1].name).toMatch(/-2\.txt$/);
    });

    it('剪贴板含文件时仍走原文件通道（不受长文本分支影响）', () => {
      const flush = mockFileReader();
      const { result } = renderHook(() => useFileUpload());
      const evt = pasteEvent('x'.repeat(3000), true);
      act(() => {
        result.current.handlePaste(evt);
        flush();
      });
      expect(result.current.files.map((f) => f.name)).toEqual(['clip.txt']);
    });
  });
```

另在文件顶部 import 增加新导出（`LONG_PASTE_CHAR_THRESHOLD`/`shouldConvertPasteToAttachment`/`buildPastedTextFileName`），并补纯函数用例：

```ts
describe('粘贴转换纯函数', () => {
  it('shouldConvertPasteToAttachment: 字数或行数超阈值才转附件', () => {
    expect(shouldConvertPasteToAttachment('a'.repeat(LONG_PASTE_CHAR_THRESHOLD - 1))).toBe(false);
    expect(shouldConvertPasteToAttachment('a'.repeat(LONG_PASTE_CHAR_THRESHOLD))).toBe(true);
    expect(shouldConvertPasteToAttachment('line\n'.repeat(19) + 'line')).toBe(false);
    expect(shouldConvertPasteToAttachment('line\n'.repeat(20))).toBe(true);
    expect(shouldConvertPasteToAttachment('   ')).toBe(false);
  });
  it('buildPastedTextFileName: 撞名时追加 -2/-3 后缀', () => {
    expect(buildPastedTextFileName([], '粘贴文本')).toBe('粘贴文本.txt');
    expect(buildPastedTextFileName([{ name: '粘贴文本.txt' }], '粘贴文本')).toBe('粘贴文本-2.txt');
    expect(
      buildPastedTextFileName([{ name: '粘贴文本.txt' }, { name: '粘贴文本-2.txt' }], '粘贴文本'),
    ).toBe('粘贴文本-3.txt');
  });
});
```

- [x] **Step 2: 实现** —— `src/shared/lib/hooks/useFileUpload.ts`：
  1. import 增加：`import { translateStatic } from '../i18n/translations';`
  2. 模块级常量 + 纯函数（放在 `preflightAttachment` 附近）：
```ts
/** 2026-12-15: 长文本粘贴转文本附件阈值（与 ZCode/pi 的 paste-to-attachment 对齐）。 */
export const LONG_PASTE_CHAR_THRESHOLD = 2000;
export const LONG_PASTE_LINE_THRESHOLD = 20;

export function shouldConvertPasteToAttachment(text: string): boolean {
  if (!text.trim()) return false;
  if (text.length >= LONG_PASTE_CHAR_THRESHOLD) return true;
  return text.split('\n').length >= LONG_PASTE_LINE_THRESHOLD;
}

/** 生成不与已有附件重名的文本附件名：`<base>.txt` → `<base>-2.txt` → … */
export function buildPastedTextFileName(
  existing: ReadonlyArray<{ name: string }>,
  baseName: string,
): string {
  const names = new Set(existing.map((e) => e.name));
  let candidate = `${baseName}.txt`;
  let n = 2;
  while (names.has(candidate)) {
    candidate = `${baseName}-${n}.txt`;
    n += 1;
  }
  return candidate;
}
```
  3. `handlePaste` 改为：
```ts
  // U13: 剪贴板粘贴图片；P2 (2026-11-04) 扩展为任意文件。
  // 2026-12-15 (UI 优化批次 2 / P1-9): 无文件但文本超阈值（≥2000 字或 ≥20 行）
  // 时转成 .txt 附件走既有附件管道，避免大段文本灌满输入框。
  const handlePaste = useCallback(
    (e: React.ClipboardEvent) => {
      const items = Array.from(e.clipboardData?.items ?? []);
      const pastedFiles = items
        .filter((item) => item.kind === 'file')
        .map((item) => item.getAsFile())
        .filter((file): file is File => file !== null);
      if (pastedFiles.length === 0) {
        const text = e.clipboardData?.getData('text/plain') ?? '';
        if (shouldConvertPasteToAttachment(text)) {
          e.preventDefault();
          const baseName = translateStatic('chat.pasted_text_attachment_name');
          const name = buildPastedTextFileName(
            [...filesRef.current, ...imagesRef.current],
            baseName,
          );
          addFile(new File([text], name, { type: 'text/plain' }));
        }
        return;
      }
      e.preventDefault();
      pastedFiles.forEach((file) => {
        if (file.type.startsWith('image/')) addImage(file);
        else addFile(file);
      });
    },
    [addFile, addImage],
  );
```
  4. i18n 双份（`locales/zh/chatAndSider.ts` 与 en 的 chat 区各加一行）：
```ts
  // zh
  'chat.pasted_text_attachment_name': '粘贴文本',
  // en
  'chat.pasted_text_attachment_name': 'pasted-text',
```

- [x] **Step 3: 确认 `.txt` 在白名单** —— 检查 `src/shared/lib/chatAttachmentFormats.ts` 的 `CHAT_DOCUMENT_EXTENSIONS` 含 `txt`（应已含；若不含则加 `txt` 并同步 `CHAT_DOCUMENT_ACCEPT`）。

- [x] **Step 4: 跑绿 + 提交**

```bash
npx vitest run src/shared/lib/hooks/__tests__/useFileUpload.test.ts src/widgets/chat/__tests__/ChatInput* src/widgets/welcome 2>&1 | tail -10
npm run typecheck && npm run lint
git add -A && git commit -m "feat(composer): 长文本粘贴自动转文本附件（≥2000 字或 ≥20 行）"
```

---

### Task 4: i18n 补齐 —— 侧栏导航 / 命令面板 / Knowledge 视图标题

**为什么**：多端/Web 化前提是界面文案可本地化；当前 `Sidebar.tsx` 的导航项（仅 `agents` 有 `labelKey`）、`commandItems.ts` 的导航/操作命令、`Knowledge.tsx` 的 `VIEW_TITLES` 仍是硬编码中文（en 用户看到中文侧栏）。对齐 opencode/deepseek 的「命令注册表带 labelKey」与 ZCode 的 i18n 规范。

**Files:**
- Modify: `src/widgets/layout/Sidebar.tsx`、`src/widgets/command/commandItems.ts`、`src/widgets/command/CommandPalette.tsx`、`src/pages/Knowledge.tsx`
- Modify: `src/shared/lib/i18n/locales/zh/chatAndSider.ts`、`src/shared/lib/i18n/locales/en/chatAndSider.ts`
- Test: 新增 `src/__tests__/navLabels.i18n.test.ts`；既有 `src/widgets/layout/__tests__/*`、`src/widgets/command/__tests__/*` 须保持通过

**Interfaces:**
- `Sidebar.tsx`：`NavItem.labelKey` 从 `'sidebar.nav.agents'` 放宽为 `TranslationKey`；`NavGroupDef` 加 `labelKey: TranslationKey`；`toNavData` 统一 `label: t(item.labelKey)`；group 渲染与 `settingsNavItem` 同样走 `t(labelKey)`。保留 `label`（zh 兜底与现有代码/测试兼容）。
- `commandItems.ts`：`NavCommand` 加 `labelKey: TranslationKey`；`ActionCommand` 加 `labelKey` 与 `descriptionKey: TranslationKey`；保留现有 `label`/`description` 字段。`CommandPalette.tsx` 渲染处改 `t(item.labelKey)` / `t(cmd.labelKey)` / `t(cmd.descriptionKey)`（`value=` 同步用本地化文案）。
- `Knowledge.tsx`：`VIEW_TITLES` → `VIEW_TITLE_KEYS: Record<string, TranslationKey>`；标题渲染 `t(VIEW_TITLE_KEYS[activeView])`（未命中回退 `activeView`）；前缀 `知识库 ·` 走 `t('knowledge.title')`；`当前视图:` 走 `t('knowledge.current_view')`。

**新增 i18n key（zh 值必须与现有硬编码中文逐字一致 → 既有测试不破；en 提供英文）**，全部加在 `locales/{zh,en}/chatAndSider.ts`：
- `sidebar.nav.tasks` 任务 / Tasks · `.projects` 项目工作台 / Project Workbench · `.todos` 待办 / Todos · `.goals` 闲时目标 / Idle Goals · `.office` 文档工作台 / Office · `.design` 设计工作台 / Design Studio · `.research` 科研工作区 / Research · `.scheduled` 定时任务 / Scheduled · `.specialists` 专家 / Specialists · `.orchestration` 编排 / Orchestration · `.help` 帮助 / Help（`.chat/.memory/.knowledge/.agents/.skills/.settings` 已有；`.arena` 文案为 "Arena"，用已有行为不必新增）
- `sidebar.group.core` 核心 / Core · `.tools` 工具 / Tools · `.advanced` 高级 / Advanced
- `commandPalette.nav.<x>`：chat 对话/Chat、memory 记忆/Memory、knowledge 知识库/Knowledge、agents 智能体/Agents、skills 技能/Skills、orchestration 编排/Orchestration、arena `Arena 控制台`/Arena Console、office Office/Office、todos 待办事项/Todos、scheduled 定时任务/Scheduled、models 模型目录/Model Catalog、settings 设置/Settings、help 帮助/Help
- `commandPalette.action.<id>.label` / `.desc`（按 `actionCommands` 实际清单逐条补，Step 3 先 grep 全量 id；至少覆盖 new-chat: 新建对话/创建一个新的对话会话 → New Chat/A start new chat session；toggle-theme: 切换主题/在亮色/暗色之间切换 → Toggle Theme/Switch between light and dark；add-project: 添加项目/选择工作目录并登记为项目 → Add Project/Pick a working directory and register it as a project；toggle-right-panel: 切换右侧面板/打开或关闭右侧面板（进度/产物/变更） → Toggle Right Panel/Open or close the right panel (progress/artifacts/changes)）
- `knowledge.title` 知识库 / Knowledge · `knowledge.current_view` `当前视图:` / `Current view:` · `knowledge.view.browser` 浏览/Browse、`.search` 搜索/Search、`.chat` 对话/Chat、`.graph` 图谱/Graph、`.insights` 洞察/Insights、`.lint` 质量检查/Quality Check、`.review` 内容审核/Content Review、`.sources` 来源文件/Source Files、`.queue` 摄入队列/Ingestion Queue

- [x] **Step 1: 先加词典 key（zh/en 同模块 `chatAndSider.ts`）**
- [x] **Step 2: Sidebar.tsx 改造**
  - `interface NavItem { path: string; label: string; labelKey: TranslationKey; icon: LucideIcon }`
  - 所有 nav items 填 `labelKey`；`NavGroupDef` 加 `labelKey`，`navGroups` 三组填 `sidebar.group.*`；`settingsNavItem` 填 `sidebar.nav.settings`；
  - `toNavData`：`label: t(item.labelKey)`（删除 agents 特判）；
  - group 渲染与设置项 Tooltip/aria-label 处按 `grep -n "group.label\|settingsNavItem.label\|toNavData" Sidebar.tsx` 逐处替换为 `t(...)`；import `type TranslationKey`（若未导入）。
- [x] **Step 3: commandItems.ts + CommandPalette.tsx**
  - `grep -n "id:" src/widgets/command/commandItems.ts` 列出全部 action id；为每条 NavCommand/ActionCommand 补 `labelKey`/`descriptionKey`；
  - `CommandPalette.tsx`：引入/确认 `useI18n` 的 `t`；`navCommands.map` 与 `actionCommands.map` 的 `label`/`description` 渲染与 `value` 改本地化。
- [x] **Step 4: Knowledge.tsx**（如上 Interfaces 所述；`useI18n` 若未导入则补）
- [x] **Step 5: 新增 i18n 一致性测试** —— 新建 `src/__tests__/navLabels.i18n.test.ts`（放 `src/__tests__/` 避免 FSD 限制）：

```ts
import { describe, expect, it } from 'vitest';

import { translations } from '../shared/lib/i18n/translations';
import { actionCommands, navCommands } from '../widgets/command/commandItems';

describe('导航/命令 i18n 词典', () => {
  it('代表 key 在 zh 与 en 都有非空翻译且 en 不回落 key 名', () => {
    const keys = [
      'sidebar.nav.tasks',
      'sidebar.nav.projects',
      'sidebar.nav.office',
      'sidebar.nav.research',
      'sidebar.group.core',
      'knowledge.title',
      'knowledge.view.graph',
      'commandPalette.nav.chat',
    ] as const;
    for (const key of keys) {
      expect(translations.zh[key], key).toBeTruthy();
      expect(translations.en[key], key).toBeTruthy();
      expect(translations.en[key]).not.toBe(key);
    }
  });

  it('commandItems 每条命令都带可翻译 labelKey（及操作命令 descriptionKey）', () => {
    for (const item of navCommands) {
      expect(translations.zh[item.labelKey], item.path).toBeTruthy();
      expect(translations.en[item.labelKey], item.path).toBeTruthy();
    }
    for (const cmd of actionCommands) {
      expect(translations.zh[cmd.labelKey], cmd.id).toBeTruthy();
      expect(translations.en[cmd.labelKey], cmd.id).toBeTruthy();
      expect(translations.zh[cmd.descriptionKey], cmd.id).toBeTruthy();
      expect(translations.en[cmd.descriptionKey], cmd.id).toBeTruthy();
    }
  });
});
```

- [x] **Step 6: 跑绿 + 回归 + 提交**

```bash
npx vitest run src/widgets/layout src/widgets/command src/pages/__tests__ src/__tests__/navLabels.i18n.test.ts 2>&1 | tail -12
npm run typecheck && npm run lint && node scripts/architecture-check.mjs
git add -A && git commit -m "feat(i18n): 侧栏导航/命令面板/Knowledge 视图标题补齐 zh/en 词典"
```

---


## 执行记录（2026-12-15）

- Task 1 `db0ab6dee`：`entities/theme/preloadSnapshot.ts` + `ThemeProvider` 落快照 + `index.html` 首屏回放；测试改用 `process.cwd()` 读 index.html（jsdom 下 `import.meta.url` 非 file 协议）。
- Task 2 `6b69f9b0d`：`src/__tests__/tailwindPalette.guard.test.ts`（基线 930）。
- Task 3 `23dcf2c2e`：`useFileUpload` 长文本粘贴转 `.txt` 附件 + i18n key `chat.pasted_text_attachment_name`（阈值测试 `line\n`×18+line=19 行边界）。
- Task 4 `7540ac173`：Sidebar/commandItems/CommandPalette/Knowledge i18n 补齐；`architecture-baseline.json` 两个 locale 文件补账（en 936→990、zh 973→1026，新增 53 行 key）。

## 批次收尾（全部任务完成后）

- [ ] 全量 `npx vitest run src/` 无回归（环境性 flake 隔离复跑确认）
- [ ] `npm run lint && npm run typecheck && node scripts/architecture-check.mjs`
- [ ] push 分支 + 创建 PR；按批次 1 流程：5 代理代码检阅 → 修复 → 合并 main → cherry-pick release/win7 → 文档归档（main/win7 各自下一编号）并删除计划文件

## 自查记录（writing-plans Self-Review）

- **Spec 覆盖**：P1-8 → Task 1（主题防闪烁）+ Task 2（调色板棘轮门禁）；P1-9 → Task 3（长文本粘贴转附件）；P1-14 → Task 4（i18n 补齐）。已核实「无需做」项：P1-10 Mermaid 放大（`MermaidDiagram.tsx` 已有 zoom/pan/fullscreen）、P1-11 设置项级搜索（`settingsSearchIndex` + `jumpToItem`）。
- **占位符扫描**：实现代码完整给出；Task 4 的 key 清单逐条给 zh/en 文案；`actionCommands` 的完整 id 清单需在 Step 3 用 grep 核对后逐条补齐。
- **类型一致性**：`ThemePreloadSnapshot`/`buildPresetVars` 等导出在 Task 1 测试与实现签名一致；`shouldConvertPasteToAttachment`/`buildPastedTextFileName` 在 Task 3 一致；`TranslationKey` 从 `shared/lib/i18n` 导出（已有）。
- **已知风险**：① ThemeProvider 既有测试若断言 style 写入值，重构为 builder 后语义等价需核对；② index.html 内联脚本保持 ES5；③ 长文本粘贴改变默认粘贴行为（≥2000 字或 ≥20 行转附件）为有意变更；④ Task 4 的 zh 值必须与原硬编码字符串逐字一致，否则既有中文断言测试会挂。
