/**
 * 浏览器面板按对话分区单测（P2-2）。
 *
 * mock electron（BrowserView / BrowserWindow / session），验证：
 * show 携带 conversationId 时面板落到对应持久分区；同对话复用同一 view；
 * 切换对话销毁旧 view 并按新分区重建（沿用 bounds）；无 conversationId
 * 回落旧共享分区；hide 后再次 show 重新创建。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const electronMock = vi.hoisted(() => {
  let nextId = 1;

  class FakeWebContents {
    id = nextId++;
    destroyed = false;
    windowOpenHandler: (() => unknown) | null = null;
    url = '';
    title = '';
    setWindowOpenHandler = vi.fn((handler: () => unknown) => {
      this.windowOpenHandler = handler;
    });
    on = vi.fn();
    isDestroyed = () => this.destroyed;
    close = vi.fn(() => {
      this.destroyed = true;
    });
    loadURL = vi.fn(async (target: string) => {
      this.url = target;
    });
    getURL = () => this.url;
    getTitle = () => this.title;
    canGoBack = () => false;
    canGoForward = () => false;
    goBack = vi.fn();
    goForward = vi.fn();
    reload = vi.fn();
  }

  class FakeBrowserView {
    static instances: FakeBrowserView[] = [];
    webContents = new FakeWebContents();
    setAutoResize = vi.fn();
    setBounds = vi.fn();
    constructor(public options: Record<string, unknown>) {
      FakeBrowserView.instances.push(this);
    }
  }

  class FakeBrowserWindow {
    static current: FakeBrowserWindow | null = null;
    static fromWebContents = vi.fn(() => FakeBrowserWindow.current);
    attached: FakeBrowserView | null = null;
    setBrowserView = vi.fn((view: FakeBrowserView) => {
      this.attached = view;
    });
    removeBrowserView = vi.fn((view: FakeBrowserView) => {
      if (this.attached === view) this.attached = null;
    });
    getContentSize = () => [1200, 800] as [number, number];
    isDestroyed = () => false;

    constructor() {
      FakeBrowserWindow.current = this;
    }
  }

  const sessions = new Map<string, { setPermissionRequestHandler: ReturnType<typeof vi.fn> }>();
  const fromPartition = vi.fn((partition: string) => {
    const existing = sessions.get(partition);
    if (existing) return existing;
    const fake = { setPermissionRequestHandler: vi.fn() };
    sessions.set(partition, fake);
    return fake;
  });

  return {
    FakeBrowserView,
    FakeBrowserWindow,
    sessions,
    fromPartition,
    reset() {
      FakeBrowserView.instances.length = 0;
      FakeBrowserWindow.current = null;
      sessions.clear();
      fromPartition.mockClear();
      nextId = 1;
    },
  };
});

vi.mock('electron', () => ({
  BrowserView: electronMock.FakeBrowserView,
  BrowserWindow: electronMock.FakeBrowserWindow,
  session: { fromPartition: electronMock.fromPartition },
}));

async function importPanel() {
  vi.resetModules();
  return import('../browserPanel');
}

const sender = {} as never;

function partitionOf(view: InstanceType<typeof electronMock.FakeBrowserView>): unknown {
  return (view.options as { webPreferences: Record<string, unknown> }).webPreferences.partition;
}

beforeEach(() => {
  electronMock.reset();
});

describe('browser panel per-conversation partition', () => {
  it('shows the panel in the conversation partition', async () => {
    const { handleBrowserPanelCommand } = await importPanel();
    new electronMock.FakeBrowserWindow();
    const result = handleBrowserPanelCommand(sender, {
      action: 'show',
      conversationId: 'conv-20261128-aaaa',
    });

    expect(result).toMatchObject({ ok: true });
    const view = electronMock.FakeBrowserView.instances[0];
    expect(partitionOf(view)).toBe('persist:sage-agent-conv-20261128-aaaa');
    expect(electronMock.fromPartition).toHaveBeenCalledWith(
      'persist:sage-agent-conv-20261128-aaaa',
    );
  });

  it('reuses the view when the same conversation shows again', async () => {
    const { handleBrowserPanelCommand } = await importPanel();
    new electronMock.FakeBrowserWindow();
    handleBrowserPanelCommand(sender, { action: 'show', conversationId: 'conv-20261128-aaaa' });
    handleBrowserPanelCommand(sender, { action: 'show', conversationId: 'conv-20261128-aaaa' });

    expect(electronMock.FakeBrowserView.instances).toHaveLength(1);
    expect(electronMock.fromPartition).toHaveBeenCalledTimes(1);
    expect(
      electronMock.sessions.get('persist:sage-agent-conv-20261128-aaaa')
        ?.setPermissionRequestHandler,
    ).toHaveBeenCalledTimes(1);
  });

  it('rebuilds the view in the new partition when the conversation changes', async () => {
    const { handleBrowserPanelCommand } = await importPanel();
    const win = new electronMock.FakeBrowserWindow();
    handleBrowserPanelCommand(sender, { action: 'show', conversationId: 'conv-20261128-aaaa' });
    const first = electronMock.FakeBrowserView.instances[0];
    // 调整 bounds，验证重建沿用旧 bounds（不闪 0x0）
    handleBrowserPanelCommand(sender, {
      action: 'setBounds',
      rect: { x: 10, y: 20, width: 300, height: 400 },
    });

    handleBrowserPanelCommand(sender, { action: 'show', conversationId: 'conv-20261128-bbbb' });
    const second = electronMock.FakeBrowserView.instances[1];

    expect(electronMock.FakeBrowserView.instances).toHaveLength(2);
    expect(first.webContents.close).toHaveBeenCalled();
    expect(win.removeBrowserView).toHaveBeenCalledWith(first);
    expect(win.attached).toBe(second);
    expect(partitionOf(second)).toBe('persist:sage-agent-conv-20261128-bbbb');
    expect(second.setBounds).toHaveBeenCalledWith({ x: 10, y: 20, width: 300, height: 400 });
  });

  it('falls back to the legacy shared partition without a conversation id', async () => {
    const { handleBrowserPanelCommand } = await importPanel();
    new electronMock.FakeBrowserWindow();
    handleBrowserPanelCommand(sender, { action: 'show' });

    const view = electronMock.FakeBrowserView.instances[0];
    expect(partitionOf(view)).toBe('persist:sage-agent-browser');
  });

  it('destroys the view on hide and recreates it on the next show', async () => {
    const { handleBrowserPanelCommand } = await importPanel();
    new electronMock.FakeBrowserWindow();
    handleBrowserPanelCommand(sender, { action: 'show', conversationId: 'conv-20261128-aaaa' });
    const first = electronMock.FakeBrowserView.instances[0];

    handleBrowserPanelCommand(sender, { action: 'hide' });
    expect(first.webContents.close).toHaveBeenCalled();

    handleBrowserPanelCommand(sender, { action: 'show', conversationId: 'conv-20261128-aaaa' });
    expect(electronMock.FakeBrowserView.instances).toHaveLength(2);
  });

  it('keeps popups denied and blocks non-http navigation', async () => {
    const { handleBrowserPanelCommand } = await importPanel();
    new electronMock.FakeBrowserWindow();
    handleBrowserPanelCommand(sender, { action: 'show', conversationId: 'conv-20261128-aaaa' });

    const view = electronMock.FakeBrowserView.instances[0];
    expect(view.webContents.windowOpenHandler?.()).toEqual({ action: 'deny' });
    expect(view.webContents.on).toHaveBeenCalledWith('will-navigate', expect.any(Function));
  });
});
