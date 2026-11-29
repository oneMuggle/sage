/**
 * 应用内浏览器面板（P2）：右栏「浏览器」Tab 的 Electron BrowserView 宿主。
 *
 * - P2-2 起按对话落分区（`agentPartitionFor(conversationId)`）：与发起该对话的
 *   agent 浏览器共用同一持久分区，面板里登录一次 agent 立即可复用；不同对话
 *   互相隔离。无 conversationId 时回落旧共享分区 `persist:sage-agent-browser`；
 * - bounds 由渲染层 `getBoundingClientRect` 上报，主进程钳制到窗口内容区域；
 * - 安全基线：sandbox / contextIsolation / no Node / 拒绝权限请求 / 仅 http(s)。
 *
 * 通过 `sage:invoke` 的 `browser_panel` 命令调用（action 参数），避免新增 IPC 通道。
 */

import { BrowserView, BrowserWindow, session, type WebContents } from 'electron';

import { agentPartitionFor } from './sessionPartition';

interface PanelState {
  view: BrowserView;
  /** 当前 view 所在持久分区；切换对话时据此判断是否重建。 */
  partition: string;
  bounds: { x: number; y: number; width: number; height: number };
}

const panels = new WeakMap<BrowserWindow, PanelState>();
/** 已挂过权限拒绝的分区（同一分区只挂一次）。 */
const hardenedPartitions = new Set<string>();

function isHttpUrl(value: string): boolean {
  return /^https?:\/\//i.test(value.trim());
}

function clampRect(
  win: BrowserWindow,
  rect: { x: number; y: number; width: number; height: number },
): { x: number; y: number; width: number; height: number } {
  const [winWidth, winHeight] = win.getContentSize();
  const x = Math.max(0, Math.min(Math.round(rect.x), Math.max(0, winWidth - 1)));
  const y = Math.max(0, Math.min(Math.round(rect.y), Math.max(0, winHeight - 1)));
  const width = Math.max(1, Math.min(Math.round(rect.width), winWidth - x));
  const height = Math.max(1, Math.min(Math.round(rect.height), winHeight - y));
  return { x, y, width, height };
}

function ensurePartitionHardened(partition: string): void {
  if (hardenedPartitions.has(partition)) return;
  session
    .fromPartition(partition)
    .setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
  hardenedPartitions.add(partition);
}

/** 销毁面板 view 并从窗口摘除（分区切换与 hide 共用）。 */
function destroyPanelView(win: BrowserWindow, state: PanelState): void {
  win.removeBrowserView(state.view);
  const contents = state.view.webContents as unknown as {
    close?: () => void;
    destroy?: () => void;
  };
  if (typeof contents.close === 'function') contents.close();
  else contents.destroy?.();
}

function ensurePanel(win: BrowserWindow, partition: string): PanelState {
  // 同一 BrowserWindow 只挂一个 view：对话切换（分区变化）时销毁旧 view 并按
  // 新分区重建；重建沿用旧 bounds，避免新面板先闪一帧 0x0。
  let bounds: PanelState['bounds'] = { x: 0, y: 0, width: 1, height: 1 };
  const existing = panels.get(win);
  if (existing && !existing.view.webContents.isDestroyed()) {
    if (existing.partition === partition) return existing;
    bounds = existing.bounds;
    destroyPanelView(win, existing);
    panels.delete(win);
  } else if (existing) {
    panels.delete(win);
  }

  ensurePartitionHardened(partition);
  const view = new BrowserView({
    webPreferences: {
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
      partition,
    },
  });
  view.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  view.webContents.on('will-navigate', (event, url) => {
    if (!/^https?:\/\//i.test(url)) event.preventDefault();
  });
  view.setAutoResize({ width: true, height: true });

  const state: PanelState = { view, partition, bounds };
  panels.set(win, state);
  return state;
}

function requirePanel(win: BrowserWindow | null): { win: BrowserWindow; state: PanelState } {
  if (!win || win.isDestroyed()) throw new Error('browser panel: no window');
  const state = panels.get(win);
  if (!state || state.view.webContents.isDestroyed()) {
    throw new Error('browser panel: not shown');
  }
  return { win, state };
}

export function handleBrowserPanelCommand(
  sender: WebContents,
  args: Record<string, unknown>,
): unknown {
  const win = BrowserWindow.fromWebContents(sender);
  if (!win || win.isDestroyed()) throw new Error('browser panel: untrusted window');
  const action = String(args.action ?? '');

  switch (action) {
    case 'show': {
      // 渲染层传入当前对话 id；分区与 agent 浏览器一致，切换对话即切换分区。
      const conversationId = String(args.conversationId ?? '').trim();
      const state = ensurePanel(win, agentPartitionFor(conversationId));
      win.setBrowserView(state.view);
      state.view.setBounds(clampRect(win, state.bounds));
      return { ok: true, url: state.view.webContents.getURL() };
    }
    case 'hide': {
      const state = panels.get(win);
      if (state) {
        destroyPanelView(win, state);
        panels.delete(win);
      }
      return { ok: true };
    }
    case 'setBounds': {
      const { state } = requirePanel(win);
      const rect = args.rect as
        | { x?: unknown; y?: unknown; width?: unknown; height?: unknown }
        | undefined;
      if (!rect) throw new Error('browser panel: rect required');
      const raw = {
        x: Number(rect.x),
        y: Number(rect.y),
        width: Number(rect.width),
        height: Number(rect.height),
      };
      if (!Object.values(raw).every((value) => Number.isFinite(value))) {
        throw new Error('browser panel: invalid rect');
      }
      state.bounds = clampRect(win, raw);
      state.view.setBounds(state.bounds);
      return { ok: true };
    }
    case 'navigate': {
      const { state } = requirePanel(win);
      const url = String(args.url ?? '').trim();
      if (!isHttpUrl(url)) throw new Error('browser panel: only http(s) URLs are allowed');
      void state.view.webContents.loadURL(url);
      return { ok: true };
    }
    case 'back': {
      const { state } = requirePanel(win);
      if (state.view.webContents.canGoBack()) state.view.webContents.goBack();
      return { ok: true };
    }
    case 'forward': {
      const { state } = requirePanel(win);
      if (state.view.webContents.canGoForward()) state.view.webContents.goForward();
      return { ok: true };
    }
    case 'reload': {
      const { state } = requirePanel(win);
      state.view.webContents.reload();
      return { ok: true };
    }
    case 'current': {
      const { state } = requirePanel(win);
      return {
        url: state.view.webContents.getURL(),
        title: state.view.webContents.getTitle(),
        canGoBack: state.view.webContents.canGoBack(),
        canGoForward: state.view.webContents.canGoForward(),
      };
    }
    default:
      throw new Error(`browser panel: unsupported action: ${action}`);
  }
}
