/**
 * 内置 Agent 浏览器宿主分区单测（P2-2）。
 *
 * mock electron（BrowserWindow / session / app）与 agentBrowserBridge，
 * 验证：窗口按分区创建、子窗口继承分区、分区 session 复用与权限拒绝、
 * 桥会话按对话取分区 cookies、下载目录按实例路由。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const electronMock = vi.hoisted(() => {
  interface FakeSession {
    partition: string;
    cookies: { get: ReturnType<typeof vi.fn>; set: ReturnType<typeof vi.fn> };
    setUserAgent: ReturnType<typeof vi.fn>;
    setPermissionRequestHandler: ReturnType<typeof vi.fn>;
    permissionHandler: ((wc: unknown, permission: string, cb: (v: boolean) => void) => void) | null;
    listeners: Map<string, Array<(...args: unknown[]) => void>>;
    on: ReturnType<typeof vi.fn>;
  }

  let nextWebContentsId = 1;

  class FakeBrowserWindow {
    static instances: FakeBrowserWindow[] = [];
    webContents: Record<string, unknown>;
    windowOpenHandler: ((args: { url: string }) => unknown) | null = null;
    windowHandlers = new Map<string, Array<(...args: unknown[]) => void>>();
    destroyed = false;
    shown = false;
    focused = false;

    constructor(public options: Record<string, unknown>) {
      this.webContents = {
        id: nextWebContentsId++,
        getUserAgent: () => 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/106.0.0.0',
        setUserAgent: vi.fn(),
        setWindowOpenHandler: vi.fn((handler: (args: { url: string }) => unknown) => {
          this.windowOpenHandler = handler;
        }),
        on: vi.fn((event: string, cb: (...args: unknown[]) => void) => {
          const list = this.windowHandlers.get(event) ?? [];
          list.push(cb);
          this.windowHandlers.set(event, list);
        }),
      };
      FakeBrowserWindow.instances.push(this);
    }

    on(event: string, cb: (...args: unknown[]) => void): void {
      const list = this.windowHandlers.get(event) ?? [];
      list.push(cb);
      this.windowHandlers.set(event, list);
    }

    show(): void {
      this.shown = true;
    }

    focus(): void {
      this.focused = true;
    }

    close(): void {
      this.destroyed = true;
      for (const cb of this.windowHandlers.get('closed') ?? []) cb();
    }

    isDestroyed(): boolean {
      return this.destroyed;
    }
  }

  const sessions = new Map<string, FakeSession>();
  const fromPartition = vi.fn((partition: string): FakeSession => {
    const existing = sessions.get(partition);
    if (existing) return existing;
    const listeners = new Map<string, Array<(...args: unknown[]) => void>>();
    const fake: FakeSession = {
      partition,
      cookies: { get: vi.fn(async () => []), set: vi.fn(async () => undefined) },
      setUserAgent: vi.fn(),
      setPermissionRequestHandler: vi.fn(),
      permissionHandler: null,
      listeners,
      on: vi.fn((event: string, cb: (...args: unknown[]) => void) => {
        const list = listeners.get(event) ?? [];
        list.push(cb);
        listeners.set(event, list);
      }),
    };
    fake.setPermissionRequestHandler.mockImplementation(
      (handler: FakeSession['permissionHandler']) => {
        fake.permissionHandler = handler;
      },
    );
    sessions.set(partition, fake);
    return fake;
  });

  return {
    FakeBrowserWindow,
    sessions,
    fromPartition,
    app: { getPath: vi.fn(() => '/tmp/sage-test-downloads') },
    reset() {
      sessions.clear();
      FakeBrowserWindow.instances.length = 0;
      fromPartition.mockClear();
      nextWebContentsId = 1;
    },
  };
});

const bridgeMock = vi.hoisted(() => {
  const state: { deps: Record<string, unknown> | null } = { deps: null };
  return {
    state,
    startAgentBrowserBridge: vi.fn(async (deps: Record<string, unknown>) => {
      state.deps = deps;
      return {
        port: 12345,
        token: 'test-token',
        focus: () => false,
        close: async () => undefined,
      };
    }),
  };
});

vi.mock('electron', () => ({
  app: electronMock.app,
  BrowserWindow: electronMock.FakeBrowserWindow,
  session: { fromPartition: electronMock.fromPartition },
}));

vi.mock('../agentBrowserBridge', () => ({
  startAgentBrowserBridge: bridgeMock.startAgentBrowserBridge,
}));

async function importHost() {
  vi.resetModules();
  return import('../agentBrowserHost');
}

beforeEach(() => {
  electronMock.reset();
  bridgeMock.state.deps = null;
});

describe('createAgentWindow', () => {
  it('creates the window in the given persistent partition', async () => {
    const { createAgentWindow } = await importHost();
    createAgentWindow('persist:sage-agent-conv-aaaaaaaa', false, 'browser-1');

    const win = electronMock.FakeBrowserWindow.instances[0];
    const prefs = (win.options as { webPreferences: Record<string, unknown> }).webPreferences;
    expect(prefs.partition).toBe('persist:sage-agent-conv-aaaaaaaa');
    expect(prefs.sandbox).toBe(true);
    expect(prefs.contextIsolation).toBe(true);
    expect(electronMock.fromPartition).toHaveBeenCalledWith('persist:sage-agent-conv-aaaaaaaa');
    expect(
      electronMock.sessions.get('persist:sage-agent-conv-aaaaaaaa')?.setUserAgent,
    ).toHaveBeenCalled();
  });

  it('lets http(s) popups inherit the same partition and denies other schemes', async () => {
    const { createAgentWindow } = await importHost();
    createAgentWindow('persist:sage-agent-conv-bbbbbbbb', true);

    const win = electronMock.FakeBrowserWindow.instances[0];
    const handler = win.windowOpenHandler;
    expect(handler).not.toBeNull();

    const allowed = handler!({ url: 'https://example.com/login' }) as {
      action: string;
      overrideBrowserWindowOptions?: { webPreferences: Record<string, unknown> };
    };
    expect(allowed.action).toBe('allow');
    expect(allowed.overrideBrowserWindowOptions?.webPreferences.partition).toBe(
      'persist:sage-agent-conv-bbbbbbbb',
    );
    expect(handler!({ url: 'file:///etc/passwd' })).toEqual({ action: 'deny' });
  });

  it('reuses one session per partition and wires permission deny once', async () => {
    const { createAgentWindow } = await importHost();
    createAgentWindow('persist:sage-agent-conv-cccccccc', false);
    createAgentWindow('persist:sage-agent-conv-cccccccc', false);
    createAgentWindow('persist:sage-agent-conv-dddddddd', false);

    expect(electronMock.fromPartition).toHaveBeenCalledTimes(2);
    const sessionA = electronMock.sessions.get('persist:sage-agent-conv-cccccccc');
    expect(sessionA?.setPermissionRequestHandler).toHaveBeenCalledTimes(1);
    const callback = vi.fn();
    sessionA?.permissionHandler?.({}, 'media', callback);
    expect(callback).toHaveBeenCalledWith(false);
  });

  it('registers session id on its webContents for download routing', async () => {
    const { createAgentWindow } = await importHost();
    const sessionsByWebContents = new Map<number, string>();
    const win = createAgentWindow(
      'persist:sage-agent-conv-eeeeeeee',
      false,
      'browser-9',
      sessionsByWebContents,
    );
    const webContentsId = (win.webContents as unknown as { id: number }).id;
    expect(sessionsByWebContents.get(webContentsId)).toBe('browser-9');
  });
});

describe('startAgentBrowserHost', () => {
  it('routes createWindow/getSession through per-conversation partitions', async () => {
    const { startAgentBrowserHost } = await importHost();
    const handle = await startAgentBrowserHost();
    expect(handle).not.toBeNull();
    const deps = bridgeMock.state.deps as {
      createWindow(visible: boolean, session?: string, conversation?: string): unknown;
      getSession(conversation?: string): {
        cookies: { get(): Promise<unknown> };
      };
    };

    deps.createWindow(true, 'browser-1', 'conv-20261128-aaaa');
    const win = electronMock.FakeBrowserWindow.instances[0];
    const prefs = (win.options as { webPreferences: Record<string, unknown> }).webPreferences;
    expect(prefs.partition).toBe('persist:sage-agent-conv-20261128-aaaa');

    // 同对话 → 同一桥会话；无归属 → 旧共享分区
    expect(deps.getSession('conv-20261128-aaaa')).toBe(deps.getSession('conv-20261128-aaaa'));
    expect(deps.getSession()).not.toBe(deps.getSession('conv-20261128-aaaa'));
    expect(electronMock.fromPartition).toHaveBeenCalledWith('persist:sage-agent-browser');
  });

  it('forwards downloads from any partition with instance session id', async () => {
    const { startAgentBrowserHost } = await importHost();
    await startAgentBrowserHost();
    const deps = bridgeMock.state.deps as {
      createWindow(
        visible: boolean,
        session?: string,
        conversation?: string,
      ): {
        webContents: { id: number };
      };
      getSession(conversation?: string): {
        setDownloadPath?(path: string, session?: string): void;
      };
      onDownload(
        handler: (method: string, params: Record<string, unknown>, session?: string) => void,
      ): void;
    };

    const events: Array<{ method: string; params: Record<string, unknown>; session?: string }> = [];
    deps.onDownload((method, params, session) => events.push({ method, params, session }));

    const win = deps.createWindow(false, 'browser-7', 'conv-20261128-bbbb');
    const partition = 'persist:sage-agent-conv-20261128-bbbb';
    deps.getSession('conv-20261128-bbbb').setDownloadPath?.('/tmp/sage-dl-b7', 'browser-7');

    const fakeSession = electronMock.sessions.get(partition);
    const willDownload = fakeSession?.listeners.get('will-download')?.[0];
    expect(willDownload).toBeTypeOf('function');

    const item = {
      getURL: () => 'https://example.com/paper.pdf',
      getFilename: () => 'paper.pdf',
      setSavePath: vi.fn(),
      getReceivedBytes: () => 1,
      getTotalBytes: () => 2,
      on: vi.fn(),
      once: vi.fn(),
    };
    willDownload!({}, item, { id: win.webContents.id });

    expect(item.setSavePath).toHaveBeenCalledWith('/tmp/sage-dl-b7/paper.pdf');
    expect(events[0]).toMatchObject({
      method: 'Browser.downloadWillBegin',
      params: { url: 'https://example.com/paper.pdf', suggestedFilename: 'paper.pdf' },
      session: 'browser-7',
    });
  });
});
