import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { beforeEach, describe, expect, it } from 'vitest';

import {
  CSS_THEME_PRELOAD_SNAPSHOT_KEY,
  THEME_PRELOAD_SNAPSHOT_KEY,
  buildPresetVars,
  buildThemePreloadSnapshot,
  clearCssThemePreloadSnapshot,
  readCssThemePreloadSnapshot,
  readThemePreloadSnapshot,
  saveCssThemePreloadSnapshot,
  saveThemePreloadSnapshot,
} from '../preloadSnapshot';
import { DEFAULT_THEME_ID, type ThemeColors } from '../presets';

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
    const html = readFileSync(join(process.cwd(), 'index.html'), 'utf8');
    expect(html).toContain(THEME_PRELOAD_SNAPSHOT_KEY);
    expect(html).toContain('setProperty');
  });

  it('css theme snapshot save/read/clear round-trips and rejects malformed payloads', () => {
    expect(readCssThemePreloadSnapshot()).toBeNull();
    saveCssThemePreloadSnapshot('neon', ':root{--color-bg:#000}');
    expect(readCssThemePreloadSnapshot()).toEqual({ id: 'neon', css: ':root{--color-bg:#000}' });
    clearCssThemePreloadSnapshot();
    expect(readCssThemePreloadSnapshot()).toBeNull();
    localStorage.setItem(CSS_THEME_PRELOAD_SNAPSHOT_KEY, JSON.stringify({ id: 1, css: '' }));
    expect(readCssThemePreloadSnapshot()).toBeNull();
    localStorage.setItem(CSS_THEME_PRELOAD_SNAPSHOT_KEY, JSON.stringify({ id: 'x', css: 42 }));
    expect(readCssThemePreloadSnapshot()).toBeNull();
  });

  it('index.html pre-paint script injects the css theme snapshot style before bundle', () => {
    const html = readFileSync(join(process.cwd(), 'index.html'), 'utf8');
    expect(html).toContain(CSS_THEME_PRELOAD_SNAPSHOT_KEY);
    expect(html).toContain("'theme-' +");
  });
});
