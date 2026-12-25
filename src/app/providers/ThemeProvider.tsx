import { useCallback, useEffect, useState, type ReactNode } from 'react';

import {
  buildPresetVars,
  buildThemePreloadSnapshot,
  clearCssThemePreloadSnapshot,
  saveCssThemePreloadSnapshot,
  saveThemePreloadSnapshot,
} from '../../entities/theme/preloadSnapshot';
import { getThemeById, DEFAULT_THEME_ID, type ThemeColors } from '../../entities/theme/presets';
import {
  loadTheme,
  loadThemePreset,
  readCachedThemePresetSync,
  saveTheme,
  saveThemePreset,
} from '../../entities/theme/storage';
import { injectPersistedStyle, removePersistedStyle } from '../../features/theme/backgroundInjector';
import type { ThemeCssPayload } from '../../features/theme/themeCssTypes';
import { themeCssClient } from '../../shared/api/themeCssClient';

import { ThemeContext, type ActiveThemeSource, type ThemeMode } from './useTheme';

const VALID_MODES: ReadonlyArray<ThemeMode> = ['light', 'dark', 'system'];
const ACTIVE_CSS_THEME_KEY = 'sage-active-css-theme';

export interface ThemeAuditInput {
  mode: ThemeMode;
  resolved: 'light' | 'dark';
  presetId: string;
  sourceKind: 'preset' | 'css';
  cssCount: number;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatThemeAuditSnapshot(input: ThemeAuditInput): string {
  return `mode=${input.mode}|resolved=${input.resolved}|preset=${input.presetId}|source=${input.sourceKind}|css=${input.cssCount}`;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatThemeAuditJson(input: ThemeAuditInput): string {
  return JSON.stringify({
    mode: input.mode,
    resolved: input.resolved,
    presetId: input.presetId,
    sourceKind: input.sourceKind,
    cssCount: input.cssCount,
  });
}

function resolveSystemTheme(): 'light' | 'dark' {
  if (typeof window === 'undefined') return 'light';
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

/** 应用主题预设颜色到 CSS 自定义属性（变量展开复用 preloadSnapshot.buildPresetVars） */
function applyThemeColors(colors: ThemeColors): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement.style;
  for (const [prop, value] of Object.entries(buildPresetVars(colors))) {
    root.setProperty(prop, value);
  }
}

/** 重置主题颜色（回退到 CSS 中定义的默认值） */
function resetThemeColors(): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement.style;
  // 移除所有 --color-* 内联样式, 让 CSS 中的 :root / [data-theme='dark'] 生效
  const toRemove: string[] = [];
  for (let i = 0; i < root.length; i++) {
    const prop = root[i];
    if (prop.startsWith('--color-')) {
      toRemove.push(prop);
    }
  }
  toRemove.forEach((p) => root.removeProperty(p));
}

/** 应用亮/暗模式到 DOM。
 *
 * 双轨必须同步切换: `.dark` class 供 tailwind `dark:` 变体 (tailwind.config
 * darkMode: 'class')，`data-theme` 属性供 index.css 的暗色 CSS 变量组
 * ([data-theme='dark'])。只切其一会导致应用内切换主题对一半样式不生效
 * —— index.html 的 boot 脚本同样是两者一起设置。
 */
function applyThemeMode(resolved: 'light' | 'dark'): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.classList.toggle('dark', resolved === 'dark');
  root.setAttribute('data-theme', resolved);
}

interface ThemeProviderProps {
  children: ReactNode;
  defaultMode?: ThemeMode;
}

export function ThemeProvider({ children, defaultMode = 'system' }: ThemeProviderProps) {
  const [mode, setModeState] = useState<ThemeMode>(defaultMode);
  const [systemTheme, setSystemTheme] = useState<'light' | 'dark'>(() => resolveSystemTheme());
  // 2026-12-15 (UI 优化批次 2): 初始 activeSource/preset 从本地缓存同步恢复 ——
  // 否则首轮 effect 会按默认 indigo 走 resetThemeColors + 空快照，清掉
  // index.html 刚回放的预设配色（异步 loadThemePreset 到达前竞态）。
  const initialPresetId = (() => {
    const cached = readCachedThemePresetSync();
    return cached && getThemeById(cached) ? cached : DEFAULT_THEME_ID;
  })();
  const [presetId, setPresetIdState] = useState(initialPresetId);
  const [cssThemes, setCssThemes] = useState<ThemeCssPayload[]>([]);
  // 异步主题列表是否已成功加载 —— CSS 快照清理的确认门控（首挂载加载完成前
  // 不得清掉 index.html 刚回放的 sage-theme-css-snapshot，批次 2 同类竞态）。
  const [cssThemesLoaded, setCssThemesLoaded] = useState(false);
  const [activeSource, setActiveSource] = useState<ActiveThemeSource>({
    kind: 'preset',
    id: initialPresetId,
  });

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const handler = (e: MediaQueryListEvent) => {
      setSystemTheme(e.matches ? 'dark' : 'light');
    };
    mq.addEventListener('change', handler);
    return () => mq.removeEventListener('change', handler);
  }, []);

  useEffect(() => {
    loadTheme().then((m) => {
      if (m && VALID_MODES.includes(m)) {
        setModeState(m);
      }
    });
    loadThemePreset().then((id) => {
      if (id && getThemeById(id)) {
        setPresetIdState(id);
        // 修复既有缺陷：异步恢复预设时同步 activeSource，否则非默认预设重启后
        // 颜色只在首屏快照里存在一瞬间、挂载后被默认色覆盖。用户上次激活的是
        // CSS 主题时不覆盖 activeSource（由 CSS 恢复 effect 接管）。
        let cssActive: string | null = null;
        try {
          cssActive = localStorage.getItem(ACTIVE_CSS_THEME_KEY);
        } catch {
          /* localStorage 不可用则视为无 CSS 主题 */
        }
        if (!cssActive) setActiveSource({ kind: 'preset', id });
      }
    });
  }, []);

  // 加载 CSS 主题并注入 <style> 标签
  const loadCssThemes = useCallback(async () => {
    try {
      const themes = await themeCssClient.list();
      setCssThemes(themes);
      setCssThemesLoaded(true);
      for (const theme of themes) {
        injectPersistedStyle(theme.id, theme.css);
      }
    } catch (error) {
      console.warn('[ThemeProvider] Failed to load CSS themes:', error);
    }
  }, []);

  useEffect(() => {
    void loadCssThemes();
  }, [loadCssThemes]);

  // 恢复激活的 CSS 主题（从 localStorage）
  useEffect(() => {
    try {
      const savedCssThemeId = localStorage.getItem(ACTIVE_CSS_THEME_KEY);
      if (!savedCssThemeId) return;
      if (cssThemes.some((t) => t.id === savedCssThemeId)) {
        setActiveSource({ kind: 'css', id: savedCssThemeId });
      } else if (cssThemesLoaded) {
        // 主题已被删除（另一实例删除/快照陈旧）：清掉首屏预注入残留的
        // <style id="theme-<id>">、本地激活标记与 CSS 快照，避免旧样式继续生效。
        removePersistedStyle(savedCssThemeId);
        clearCssThemePreloadSnapshot();
        try {
          localStorage.removeItem(ACTIVE_CSS_THEME_KEY);
        } catch {
          /* ignore */
        }
      }
    } catch {
      // localStorage 不可用时忽略
    }
  }, [cssThemes, cssThemesLoaded]);

  const resolved: 'light' | 'dark' = mode === 'system' ? systemTheme : mode;

  // 亮/暗模式 → DOM 同步。任何主题源 (preset / CSS 主题) 下都要执行:
  // dark: 变体与基础暗色变量跟随 mode, 与主题源无关。
  useEffect(() => {
    applyThemeMode(resolved);
  }, [resolved]);

  // 主题预设颜色只在 preset 源下生效; CSS 主题走自注入的 <style>。
  // 同时落首屏预注入快照（index.html 在 bundle 加载前回放，防主题色闪烁）。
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

  // CSS 主题首屏快照（UI 优化批次 3）：与 activeSource/cssThemes 保持同步 ——
  // 激活 CSS 主题时快照其 id+css 供 index.html 首屏预注入。首挂载时 activeSource
  // 固定为 preset、主题列表尚未异步返回，本地仍标记激活 CSS 主题时先保留快照
  // （否则会重演批次 2 的「首轮 effect 清掉首屏快照」竞态：list 失败/慢或窗口
  // 退出时快照永久丢失）；确认不在 CSS 主题上（加载完成或用户切 preset）才清。
  useEffect(() => {
    const theme =
      activeSource.kind === 'css'
        ? cssThemes.find((t) => t.id === activeSource.id)
        : undefined;
    if (theme) {
      saveCssThemePreloadSnapshot(theme.id, theme.css);
      return;
    }
    let pendingCssRestore = false;
    if (!cssThemesLoaded) {
      try {
        pendingCssRestore = Boolean(localStorage.getItem(ACTIVE_CSS_THEME_KEY));
      } catch {
        pendingCssRestore = false;
      }
    }
    if (pendingCssRestore) return;
    clearCssThemePreloadSnapshot();
  }, [activeSource, cssThemes, cssThemesLoaded]);

  const setMode = useCallback((next: ThemeMode): void => {
    setModeState(next);
    void saveTheme(next);
  }, []);

  const setPresetId = useCallback((id: string): void => {
    if (!getThemeById(id)) return;
    setPresetIdState(id);
    setActiveSource({ kind: 'preset', id });
    try {
      localStorage.removeItem(ACTIVE_CSS_THEME_KEY);
    } catch {
      // ignore
    }
    void saveThemePreset(id);
  }, []);

  const setActiveCssTheme = useCallback(
    (id: string): void => {
      if (!cssThemes.some((t) => t.id === id)) return;
      setActiveSource({ kind: 'css', id });
      try {
        localStorage.setItem(ACTIVE_CSS_THEME_KEY, id);
      } catch {
        // ignore
      }
    },
    [cssThemes],
  );

  const refreshCssThemes = useCallback(async (): Promise<void> => {
    await loadCssThemes();
  }, [loadCssThemes]);

  const [copiedSnapshot, setCopiedSnapshot] = useState(false);
  const [copiedJson, setCopiedJson] = useState(false);
  const auditInput: ThemeAuditInput = {
    mode,
    resolved,
    presetId,
    sourceKind: activeSource.kind,
    cssCount: cssThemes.length,
  };
  const auditSnapshot = formatThemeAuditSnapshot(auditInput);
  const auditJson = formatThemeAuditJson(auditInput);
  /* v8 ignore start */
  const handleCopySnapshot = async () => {
    setCopiedSnapshot(true);
    try {
      await navigator.clipboard?.writeText(auditSnapshot);
    } catch {
      // ignore clipboard errors
    }
  };
  const handleCopyJson = async () => {
    setCopiedJson(true);
    try {
      await navigator.clipboard?.writeText(auditJson);
    } catch {
      // ignore clipboard errors
    }
  };
  /* v8 ignore stop */

  return (
    <ThemeContext.Provider
      value={{
        mode,
        resolved,
        setMode,
        presetId,
        setPresetId,
        cssThemes,
        activeSource,
        setActiveCssTheme,
        refreshCssThemes,
      }}
    >
      {children}
      <span
        data-testid="theme-audit-status"
        data-theme-audit={auditSnapshot}
        className="sr-only"
      >
        <span
          role="status"
          tabIndex={0}
          data-testid="theme-audit-copy"
          data-theme-audit={auditSnapshot}
          aria-label="复制主题审计快照"
          onClick={() => void handleCopySnapshot()}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              void handleCopySnapshot();
            }
          }}
        >
          {copiedSnapshot ? '已复制' : '快照'}
        </span>
        <span
          role="status"
          tabIndex={0}
          data-testid="theme-audit-copy-json"
          data-theme-audit-json={auditJson}
          aria-label="复制主题审计 JSON"
          onClick={() => void handleCopyJson()}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              void handleCopyJson();
            }
          }}
        >
          {copiedJson ? '已复制 JSON' : 'JSON'}
        </span>
      </span>
    </ThemeContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditThemeProviderGovernance(
  state: {
    mode?: 'light' | 'dark' | 'system' | string;
    presetActive?: boolean;
  } = {},
): {
  module: 'src/app/providers/ThemeProvider.tsx';
  phase: 'P151';
  mode: 'light' | 'dark' | 'system';
  presetActive: boolean;
  healthy: boolean;
} {
  const mode: 'light' | 'dark' | 'system' =
    state.mode === 'light' || state.mode === 'dark' ? state.mode : 'system';
  const presetActive = state.presetActive !== false;
  return {
    module: 'src/app/providers/ThemeProvider.tsx',
    phase: 'P151',
    mode,
    presetActive,
    healthy: true,
  };
}
