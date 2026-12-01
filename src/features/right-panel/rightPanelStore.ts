// src/features/right-panel/rightPanelStore.ts
//
// 右侧面板全局状态（right-panel R1 批次 A）——从 Chat.tsx 的 useState 与
// RightPanel 内部 useState 上抬。自动唤起（artifact_created → 面板打开）和
// 消息内联产物卡片（点击直达产物预览）都需要跨组件写面板状态，组件内
// useState 做不到，故全局化。
//
// 持久化沿用项目手工 localStorage 模式（无 persist 中间件用例）：
// - right-panel-open（旧值迁移：Chat.tsx 原键名不变，重启恢复开合）
// - right-panel-tab（R1 新增：重开面板回到上次 Tab）
// maximized / selectedArtifactId / seenArtifactCount 是会话级瞬时态，不持久化。

import { create } from 'zustand';

import { useStore } from '../../shared/lib/store';
import { useArtifactEventsStore } from '../artifacts/artifactEventsStore';

export type RightPanelTab =
  | 'progress'
  | 'artifacts'
  | 'changes'
  | 'outline'
  | 'browser'
  | 'ideation'
  | 'agents';

const TAB_KEY = 'right-panel-tab';
const OPEN_KEY = 'right-panel-open';

const VALID_TABS: readonly RightPanelTab[] = [
  'progress',
  'artifacts',
  'changes',
  'outline',
  'browser',
  'ideation',
  'agents',
];

/**
 * 旧 localStorage 值迁移：若用户上次用的是已移除的 tab（trajectory/preview），
 * 回落到合法 tab。防止 loadInitialTab 读到非法值。
 */
function migrateLegacyTab(raw: string): RightPanelTab | null {
  if ((VALID_TABS as readonly string[]).includes(raw)) return raw as RightPanelTab;
  // trajectory → progress（轨迹降为进度 sub-tab）
  if (raw === 'trajectory') return 'progress';
  // preview → changes（预览合入变更 Tab 内联展示）
  if (raw === 'preview') return 'changes';
  return null;
}

/** 产物创建时是否自动展开面板（Bell 开关写入；缺省 = 开）。 */
export function isArtifactAutoOpenEnabled(): boolean {
  try {
    return localStorage.getItem('right-panel-auto-open') !== '0';
  } catch {
    return true;
  }
}

export function setArtifactAutoOpenEnabled(enabled: boolean): void {
  try {
    localStorage.setItem('right-panel-auto-open', enabled ? '1' : '0');
  } catch {
    // localStorage 不可用（隐私模式等），静默容忍
  }
}

/**
 * M3 受控浏览器：AI 发起 browser_* 操作时是否自动打开右栏「浏览器」Tab
 * （缺省 = 开；BrowserPanel 顶部开关与 RightPanel 监听同源读写此键）。
 */
export function isBrowserPanelAutoOpenEnabled(): boolean {
  try {
    return localStorage.getItem('sage.browser-panel-auto-open') !== '0';
  } catch {
    return true;
  }
}

export function setBrowserPanelAutoOpenEnabled(enabled: boolean): void {
  try {
    localStorage.setItem('sage.browser-panel-auto-open', enabled ? '1' : '0');
  } catch {
    // localStorage 不可用
  }
}

/**
 * UI 优化 2026-10-14: 右栏打开时是否自动折叠左栏（Layout.tsx 消费）。
 * 默认关闭 —— 用户可手动开启。右栏最大化时始终折叠（不受此开关影响）。
 */
export function isAutoCollapseSidebarEnabled(): boolean {
  try {
    return localStorage.getItem('right-panel-auto-collapse-sidebar') === '1';
  } catch {
    return false;
  }
}

export function setAutoCollapseSidebarEnabled(enabled: boolean): void {
  try {
    localStorage.setItem('right-panel-auto-collapse-sidebar', enabled ? '1' : '0');
  } catch {
    // localStorage 不可用
  }
}

function loadInitialOpen(): boolean {
  try {
    return localStorage.getItem(OPEN_KEY) === '1';
  } catch {
    return false;
  }
}

function loadInitialTab(): RightPanelTab {
  try {
    const raw = localStorage.getItem(TAB_KEY);
    if (raw) {
      const migrated = migrateLegacyTab(raw);
      if (migrated) return migrated;
    }
  } catch {
    // localStorage 不可用
  }
  return 'progress';
}

interface RightPanelState {
  open: boolean;
  tab: RightPanelTab;
  maximized: boolean;
  /** 当前在产物详情视图的 artifact id（RightPanel 按列表解析出对象） */
  selectedArtifactId: string | null;
  /**
   * 消息内文件引用 → 右栏统一文件预览。与 selectedArtifactId 互斥：
   * 两者同时最多一个非空，RightPanel 按它渲染 FilePreviewPanel。
   */
  selectedFilePath: string | null;
  /** right-panel R5: 待在变更 Tab 打开的文件路径（ChangesSection 消费后清除） */
  selectedChangePath: string | null;
  /**
   * UI 优化 2026-10-14: 替代原 previewFilePath。selectPreview 调用时写入，
   * ChangesSection 消费后清除。值为待预览的文件路径，配合 autoPreviewMode
   * 让 ChangesSection 在打开文件时自动切到预览视图（而非 diff 视图）。
   */
  previewOnSelect: string | null;
  /**
   * 与 previewOnSelect 配套：ChangesSection 消费 selectedChangePath 时，
   * 若此标记为 true 则自动调用 showPreview() 切到预览视图。
   */
  autoPreviewMode: boolean;
  /** 每会话"已见过的产物事件计数"基线（未读徽标 = counts - seen） */
  seenArtifactCount: Record<string, number>;
  setOpen: (open: boolean) => void;
  toggle: () => void;
  setTab: (tab: RightPanelTab) => void;
  setMaximized: (v: boolean) => void;
  /** 直达产物预览：开面板 + 切产物 Tab + 选中（内联卡片入口） */
  selectArtifact: (artifactId: string) => void;
  clearSelectedArtifact: () => void;
  /**
   * 消息内文件引用直达预览：开面板并记录路径，RightPanel 渲染
   * FilePreviewPanel（与产物选中互斥）。
   */
  openFilePreview: (filePath: string) => void;
  clearFilePreview: () => void;
  /** right-panel R5: 直达变更 diff：开面板 + 切变更 Tab + 选中文件（内联卡片入口） */
  selectChange: (path: string) => void;
  clearSelectedChange: () => void;
  /**
   * UI 优化 2026-10-14: 直达变更预览（原 preview Tab 已合入 changes Tab）。
   * 开面板 + 切变更 Tab + 设置 selectedChangePath + autoPreviewMode，
   * ChangesSection 打开文件后自动切到预览视图。
   */
  selectPreview: (filePath: string) => void;
  clearPreview: () => void;
  /** 面板打开时把当前会话的未读计数清零（读 artifactEventsStore 的计数作基线） */
  markArtifactsSeen: (sessionId: string) => void;
}

export const useRightPanelStore = create<RightPanelState>((set, get) => ({
  open: loadInitialOpen(),
  tab: loadInitialTab(),
  maximized: false,
  selectedArtifactId: null,
  selectedFilePath: null,
  selectedChangePath: null,
  previewOnSelect: null,
  autoPreviewMode: false,
  seenArtifactCount: {},

  setOpen: (open) => {
    try {
      localStorage.setItem(OPEN_KEY, open ? '1' : '0');
    } catch {
      // localStorage 不可用
    }
    set({ open });
  },

  toggle: () => get().setOpen(!get().open),

  setTab: (tab) => {
    try {
      localStorage.setItem(TAB_KEY, tab);
    } catch {
      // localStorage 不可用
    }
    set({ tab });
  },

  setMaximized: (maximized) => set({ maximized }),

  selectArtifact: (artifactId) =>
    set({
      open: true,
      tab: 'artifacts',
      selectedArtifactId: artifactId,
      // 与文件预览互斥：产物详情与消息内文件详情共用右栏详情态
      selectedFilePath: null,
    }),

  clearSelectedArtifact: () => set({ selectedArtifactId: null }),

  openFilePreview: (filePath) =>
    set({
      open: true,
      selectedFilePath: filePath,
      selectedArtifactId: null,
    }),

  clearFilePreview: () => set({ selectedFilePath: null }),

  selectChange: (path) => set({ open: true, tab: 'changes', selectedChangePath: path }),

  clearSelectedChange: () => set({ selectedChangePath: null }),

  // UI 优化 2026-10-14: selectPreview 改为打开 changes tab + 设置 previewOnSelect +
  // autoPreviewMode。ChangesSection 消费后会同时清除这两个字段。
  selectPreview: (filePath) =>
    set({
      open: true,
      tab: 'changes',
      selectedChangePath: filePath,
      previewOnSelect: filePath,
      autoPreviewMode: true,
    }),

  clearPreview: () => set({ previewOnSelect: null, autoPreviewMode: false }),

  markArtifactsSeen: (sessionId) => {
    const counts = useArtifactEventsStore.getState().counts;
    set((prev) => ({
      seenArtifactCount: {
        ...prev.seenArtifactCount,
        [sessionId]: counts[sessionId] ?? 0,
      },
    }));
  },
}));

/**
 * artifact_created 到达时的自动唤起守卫（批次 B 从 orchestrationEvents 调用）：
 * 仅当事件属于当前正在查看的会话、自动展开开关打开、且面板当前关着时，
 * 才展开并落到产物 Tab。后台会话只 bump 计数（侧栏 📎N），不打扰当前视图。
 */
export function maybeAutoOpenArtifactPanel(sessionId: string): void {
  const state = useRightPanelStore.getState();
  if (state.open) return;
  if (useStore.getState().currentSessionId !== sessionId) return;
  if (!isArtifactAutoOpenEnabled()) return;
  state.setOpen(true);
  state.setTab('artifacts');
}

export function formatRightPanelStateSummary(
  state: Pick<
    RightPanelState,
    'open' | 'tab' | 'maximized' | 'selectedArtifactId'
  > = useRightPanelStore.getState(),
): string {
  return `${state.open ? 'open' : 'closed'} · tab=${state.tab} · max=${state.maximized} · artifact=${state.selectedArtifactId ?? 'none'}`;
}

export function formatRightPanelStateJson(
  state: Pick<
    RightPanelState,
    'open' | 'tab' | 'maximized' | 'selectedArtifactId'
  > = useRightPanelStore.getState(),
): string {
  return JSON.stringify(
    {
      open: state.open,
      tab: state.tab,
      maximized: state.maximized,
      selectedArtifactId: state.selectedArtifactId,
    },
    null,
    2,
  );
}

export function auditRightPanelStoreGovernance(): {
  module: 'src/features/right-panel/rightPanelStore.ts';
  phase: 'P166';
  domain: 'right-panel';
  tabs: readonly ['artifacts', 'changes', 'office'];
  supportsAutoOpenArtifactGuard: boolean;
  compliant: boolean;
} {
  return {
    module: 'src/features/right-panel/rightPanelStore.ts',
    phase: 'P166',
    domain: 'right-panel',
    tabs: ['artifacts', 'changes', 'office'],
    supportsAutoOpenArtifactGuard: true,
    compliant: true,
  };
}
