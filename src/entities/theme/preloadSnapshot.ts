/**
 * 主题首屏预注入快照（2026-12-15，UI 优化批次 2 / P1-8 防主题色闪烁）。
 *
 * index.html 的首屏内联脚本读取本快照并直接写 --color-* CSS 变量，
 * 避免非默认预设（或暗色预设）在 ThemeProvider 挂载前先按默认配色渲染。
 * 快照由 ThemeProvider 在应用模式/预设后写入 —— 单一事实来源，index.html
 * 无需重复预设表。
 *
 * 另含 CSS 主题快照（sage-theme-css-snapshot，见文件下半部）：把激活自定义
 * CSS 主题的 id+css 文本落盘，index.html 首屏直接注入 <style id="theme-<id>">
 * （与 backgroundInjector 的 theme-${id} 约定一致），避免 CSS 主题首帧闪默认色。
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

// ─── CSS 主题首屏快照（2026-12-16，UI 优化批次 3）───────────────────────────
// 激活自定义 CSS 主题时，<style> 由 ThemeProvider 异步拉取后才注入 → 首帧闪
// 默认配色。把激活主题的 id + css 文本快照到 localStorage，index.html 首屏
// 直接注入 <style id="theme-<id>">（与 backgroundInjector 的 theme-${id} 约定
// 一致：后续 injectPersistedStyle 复用同一元素，不产生重复 style）。

export const CSS_THEME_PRELOAD_SNAPSHOT_KEY = 'sage-theme-css-snapshot';

export interface CssThemePreloadSnapshot {
  id: string;
  css: string;
}

export function saveCssThemePreloadSnapshot(id: string, css: string): void {
  if (!id || !css) return;
  try {
    localStorage.setItem(CSS_THEME_PRELOAD_SNAPSHOT_KEY, JSON.stringify({ id, css }));
  } catch {
    /* localStorage 不可用 → 首帧按默认配色，由 ThemeProvider 挂载后补注入 */
  }
}

export function readCssThemePreloadSnapshot(): CssThemePreloadSnapshot | null {
  try {
    const raw = localStorage.getItem(CSS_THEME_PRELOAD_SNAPSHOT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CssThemePreloadSnapshot>;
    if (typeof parsed.id === 'string' && parsed.id && typeof parsed.css === 'string' && parsed.css) {
      return { id: parsed.id, css: parsed.css };
    }
  } catch {
    /* 损坏的快照按无快照处理 */
  }
  return null;
}

export function clearCssThemePreloadSnapshot(): void {
  try {
    localStorage.removeItem(CSS_THEME_PRELOAD_SNAPSHOT_KEY);
  } catch {
    /* localStorage 不可用 */
  }
}
