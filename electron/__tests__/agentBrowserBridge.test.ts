import { describe, expect, it, vi } from 'vitest';
import WebSocket from 'ws';

import {
  AgentBrowserBridge,
  startAgentBrowserBridge,
  type BridgeDeps,
  type BridgeWindow,
} from '../agentBrowserBridge';

interface FakeWindow extends BridgeWindow {
  destroyed: boolean;
  visible: boolean;
  debuggerCommands: Array<{ method: string; params?: Record<string, unknown> }>;
  url: string;
  focus: ReturnType<typeof vi.fn>;
}

function makeWindow(visible: boolean): FakeWindow {
  const state: FakeWindow = {
    destroyed: false,
    visible,
    debuggerCommands: [],
    url: 'about:blank',
    show: vi.fn(),
    focus: vi.fn(),
    close() {
      state.destroyed = true;
    },
    isDestroyed: () => state.destroyed,
    webContents: {
      debugger: {
        attach: vi.fn(),
        sendCommand: vi.fn(async (method: string, params?: Record<string, unknown>) => {
          state.debuggerCommands.push({ method, params });
          return { method };
        }),
      },
      getURL: () => state.url,
      getTitle: () => 'Sage 浏览器',
      getUserAgent: () => 'Mozilla/5.0 Chrome/106.0.0.0 Safari/537.36',
      loadURL: vi.fn(async (url: string) => {
        state.url = url;
      }),
      capturePage: vi.fn(async () => ({
        toPNG: () => Buffer.from('png-bytes'),
      })),
      isDestroyed: () => state.destroyed,
    },
  };
  return state;
}

function makeDeps(cookieStore: Record<string, unknown>[] = [], failLoad = false) {
  const windows: FakeWindow[] = [];
  const windowSessions: Array<string | undefined> = [];
  const windowConversations: Array<string | undefined> = [];
  const sessionLookups: Array<string | undefined> = [];
  const downloadPaths: Array<{ path: string; session?: string }> = [];
  let counter = 0;
  const deps: BridgeDeps & {
    windows: FakeWindow[];
    windowSessions: Array<string | undefined>;
    windowConversations: Array<string | undefined>;
    sessionLookups: Array<string | undefined>;
    downloadPaths: Array<{ path: string; session?: string }>;
    cookieStore: Record<string, unknown>[];
    downloadHandler:
      | ((method: string, params: Record<string, unknown>, session?: string) => void)
      | null;
  } = {
    windows,
    windowSessions,
    windowConversations,
    sessionLookups,
    downloadPaths,
    cookieStore,
    downloadHandler: null,
    createWindow: (visible: boolean, session?: string, conversation?: string) => {
      windowSessions.push(session);
      windowConversations.push(conversation);
      const win = makeWindow(visible);
      if (failLoad) {
        win.webContents.loadURL = vi.fn(async () => {
          throw new Error('ERR_NAME_NOT_RESOLVED');
        });
      }
      windows.push(win);
      return win;
    },
    getSession: (conversation?: string) => {
      sessionLookups.push(conversation);
      return {
        cookies: {
          get: async () => cookieStore as never,
          set: async (details: Record<string, unknown>) => {
            cookieStore.push(details);
          },
        },
        setDownloadPath: (path: string, session?: string) => {
          downloadPaths.push({ path, session });
        },
      };
    },
    randomId: () => `t${++counter}`,
    log: () => undefined,
    onDownload: (handler) => {
      deps.downloadHandler = handler;
    },
  };
  return deps;
}

describe('AgentBrowserBridge', () => {
  it('keeps headless and visible targets isolated', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);

    const headless = await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://hidden.example/' },
      headless: true,
    });
    const visible = await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://visible.example/' },
      headless: false,
    });

    expect((headless as { targetId: string }).targetId).not.toBe(
      (visible as { targetId: string }).targetId,
    );
    expect(deps.windows.map((win) => win.visible)).toEqual([false, true]);

    const headlessList = await bridge.dispatch({ method: 'Target.getTargets', headless: true });
    const visibleList = await bridge.dispatch({ method: 'Target.getTargets', headless: false });
    expect(headlessList).toEqual({
      targetInfos: [expect.objectContaining({ url: 'https://hidden.example/', type: 'page' })],
    });
    expect(visibleList).toEqual({
      targetInfos: [expect.objectContaining({ url: 'https://visible.example/', type: 'page' })],
    });
  });

  it('attaches a page and forwards Page/Runtime commands to its debugger', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    const created = (await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'about:blank' },
      headless: true,
    })) as { targetId: string };

    const attached = (await bridge.dispatch({
      method: 'Target.attachToTarget',
      params: { targetId: created.targetId },
      headless: true,
    })) as { sessionId: string };
    expect(attached.sessionId).toBe(`sage-${created.targetId}`);

    await bridge.dispatch({
      method: 'Page.navigate',
      params: { url: 'https://example.com/' },
      targetId: created.targetId,
      headless: true,
    });
    await bridge.dispatch({
      method: 'Runtime.evaluate',
      params: { expression: '1+1', returnByValue: true },
      targetId: created.targetId,
      headless: true,
    });

    const commands = deps.windows[0].debuggerCommands.map((entry) => entry.method);
    expect(commands).toEqual(['Page.navigate', 'Runtime.evaluate']);
  });

  it('forwards DOM.setFileInputFiles to the target debugger', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    const created = (await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'about:blank' },
      headless: true,
    })) as { targetId: string };
    await bridge.dispatch({
      method: 'Target.attachToTarget',
      params: { targetId: created.targetId },
      headless: true,
    });

    await bridge.dispatch({
      method: 'DOM.setFileInputFiles',
      params: { files: ['/tmp/sage-upload.txt'], objectId: 'obj-1' },
      targetId: created.targetId,
      headless: true,
    });

    const last = deps.windows[0].debuggerCommands.at(-1);
    expect(last?.method).toBe('DOM.setFileInputFiles');
    expect(last?.params).toEqual({ files: ['/tmp/sage-upload.txt'], objectId: 'obj-1' });
  });

  it('maps Electron cookies to CDP shape and back', async () => {
    const deps = makeDeps([
      {
        name: 'SID',
        value: 'v',
        domain: '.example.com',
        path: '/',
        secure: true,
        httpOnly: true,
        expirationDate: 1800000000,
        sameSite: 'lax',
      },
    ]);
    const bridge = new AgentBrowserBridge(deps);

    const got = (await bridge.dispatch({
      method: 'Storage.getCookies',
      headless: false,
    })) as { cookies: Array<Record<string, unknown>> };
    expect(got.cookies[0]).toMatchObject({
      name: 'SID',
      domain: '.example.com',
      secure: true,
      sameSite: 'Lax',
      expires: 1800000000,
    });

    await bridge.dispatch({
      method: 'Storage.setCookies',
      params: {
        cookies: [
          {
            name: 'T',
            value: '1',
            domain: '.example.com',
            path: '/',
            secure: true,
            sameSite: 'None',
            expires: 1900000000,
          },
        ],
      },
      headless: false,
    });
    const stored = deps.cookieStore[deps.cookieStore.length - 1];
    expect(stored).toMatchObject({
      name: 'T',
      value: '1',
      domain: '.example.com',
      url: 'https://example.com/',
      sameSite: 'no_restriction',
      expirationDate: 1900000000,
    });
  });

  it('captures screenshots via capturePage', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'about:blank' },
      headless: true,
    });
    const shot = (await bridge.dispatch({
      method: 'Page.captureScreenshot',
      params: { format: 'png' },
      headless: true,
    })) as { data: string };
    expect(Buffer.from(shot.data, 'base64').toString()).toBe('png-bytes');
  });

  it('rejects unknown browser-level methods', async () => {
    const bridge = new AgentBrowserBridge(makeDeps());
    await expect(
      bridge.dispatch({ method: 'Browser.crashEverything', headless: false }),
    ).rejects.toThrow('unsupported method');
  });

  it('isolates targets by backend session id', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    const a = (await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://a.example/' },
      headless: false,
      session: 'session-a',
    })) as { targetId: string };
    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://b.example/' },
      headless: false,
      session: 'session-b',
    });

    const aTargets = (await bridge.dispatch({
      method: 'Target.getTargets',
      headless: false,
      session: 'session-a',
    })) as { targetInfos: Array<{ url: string }> };
    expect(aTargets.targetInfos.map((info) => info.url)).toEqual(['https://a.example/']);

    await expect(
      bridge.dispatch({
        method: 'Target.attachToTarget',
        params: { targetId: a.targetId },
        headless: false,
        session: 'session-b',
      }),
    ).rejects.toThrow('unknown targetId');
  });

  it('attaches the target specified in params, not the first one', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    const first = (await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://first.example/' },
      headless: true,
      session: 's1',
    })) as { targetId: string };
    const second = (await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://second.example/' },
      headless: true,
      session: 's1',
    })) as { targetId: string };

    const attached = (await bridge.dispatch({
      method: 'Target.attachToTarget',
      params: { targetId: second.targetId },
      headless: true,
      session: 's1',
    })) as { sessionId: string };
    expect(attached.sessionId).toContain(second.targetId);
    expect(attached.sessionId).not.toContain(first.targetId);
  });

  it('recycles the window when the initial navigation fails', async () => {
    const deps = makeDeps([], true);
    const bridge = new AgentBrowserBridge(deps);
    await expect(
      bridge.dispatch({
        method: 'Target.createTarget',
        params: { url: 'https://unreachable.example/' },
        headless: true,
        session: 's1',
      }),
    ).rejects.toThrow('ERR_NAME_NOT_RESOLVED');
    expect(deps.windows[0].destroyed).toBe(true);
    const list = (await bridge.dispatch({
      method: 'Target.getTargets',
      headless: true,
      session: 's1',
    })) as { targetInfos: unknown[] };
    expect(list.targetInfos).toHaveLength(0);
  });

  it('rejects non-http(s) target urls', async () => {
    const bridge = new AgentBrowserBridge(makeDeps());
    await expect(
      bridge.dispatch({
        method: 'Target.createTarget',
        params: { url: 'file:///etc/passwd' },
        headless: true,
      }),
    ).rejects.toThrow('unsupported url scheme');
  });

  it('forwards download events to attached event clients', () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    const messages: Array<Record<string, unknown>> = [];
    const unsubscribe = bridge.attachEventClient((message) => messages.push(message));

    deps.downloadHandler?.('Browser.downloadWillBegin', { guid: 'g1', url: 'https://x/' });
    expect(messages).toEqual([
      { method: 'Browser.downloadWillBegin', params: { guid: 'g1', url: 'https://x/' } },
    ]);

    unsubscribe();
    deps.downloadHandler?.('Browser.downloadWillBegin', { guid: 'g2' });
    expect(messages).toHaveLength(1);
  });

  it('routes session-tagged download events only to matching clients', () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    const s1: Array<Record<string, unknown>> = [];
    const s2: Array<Record<string, unknown>> = [];
    const all: Array<Record<string, unknown>> = [];
    bridge.attachEventClient((message) => s1.push(message), 's1');
    bridge.attachEventClient((message) => s2.push(message), 's2');
    bridge.attachEventClient((message) => all.push(message));

    deps.downloadHandler?.('Browser.downloadWillBegin', { guid: 'g1' }, 's1');
    deps.downloadHandler?.('Browser.downloadWillBegin', { guid: 'g2' });

    expect(s1.map((m) => m.method)).toEqual([
      'Browser.downloadWillBegin',
      'Browser.downloadWillBegin',
    ]);
    expect(s2.map((m) => m.method)).toEqual(['Browser.downloadWillBegin']); // 仅广播的无 session 事件
    expect(all).toHaveLength(2);
  });

  it('passes the browser session to createWindow and setDownloadPath', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);

    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'about:blank' },
      headless: true,
      session: 's1',
    });
    await bridge.dispatch({
      method: 'Browser.setDownloadBehavior',
      params: { downloadPath: '/tmp/sage-downloads-s1' },
      session: 's1',
    });

    expect(deps.windowSessions).toEqual(['s1']);
    expect(deps.downloadPaths).toEqual([{ path: '/tmp/sage-downloads-s1', session: 's1' }]);
  });

  it('passes conversation to createWindow and reuses it for partition lookups', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);

    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'about:blank' },
      headless: true,
      session: 's1',
      conversation: 'conv-abc12345',
    });
    // 后续请求省略 conversation 时按 session 历史映射回查
    await bridge.dispatch({ method: 'Storage.getCookies', headless: true, session: 's1' });
    await bridge.dispatch({
      method: 'Storage.setCookies',
      params: {
        cookies: [{ name: 'T', value: '1', domain: '.example.com', path: '/' }],
      },
      session: 's1',
    });
    await bridge.dispatch({
      method: 'Browser.setDownloadBehavior',
      params: { downloadPath: '/tmp/dl' },
      session: 's1',
    });

    expect(deps.windowSessions).toEqual(['s1']);
    expect(deps.windowConversations).toEqual(['conv-abc12345']);
    expect(deps.sessionLookups).toEqual(['conv-abc12345', 'conv-abc12345', 'conv-abc12345']);
  });

  it('falls back to the legacy partition when no conversation is known', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    await bridge.dispatch({
      method: 'Storage.getCookies',
      headless: true,
      session: 'render-pool',
    });
    expect(deps.sessionLookups).toEqual(['']);
  });

  it('routes the WS conversation into target creation', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    const sent: Array<Record<string, unknown>> = [];
    await bridge.handleSocketMessage(
      JSON.stringify({
        id: 1,
        method: 'Target.createTarget',
        params: { url: 'about:blank' },
      }),
      's1',
      true,
      (message) => sent.push(message),
      'conv-ws-12345',
    );

    expect(deps.windowSessions).toEqual(['s1']);
    expect(deps.windowConversations).toEqual(['conv-ws-12345']);
    expect(sent[0]).toMatchObject({ id: 1 });
    expect(sent[0].error).toBeUndefined();
  });

  it('routes WS sessionId commands to the target debugger', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'about:blank' },
      headless: true,
      session: 's1',
    });
    const attached = (await bridge.dispatch({
      method: 'Target.attachToTarget',
      params: { targetId: 't1' },
      headless: true,
      session: 's1',
    })) as { sessionId: string };

    const sent: Array<Record<string, unknown>> = [];
    await bridge.handleSocketMessage(
      JSON.stringify({
        id: 7,
        method: 'Page.navigate',
        params: { url: 'https://example.com/' },
        sessionId: attached.sessionId,
      }),
      's1',
      true,
      (message) => sent.push(message),
    );

    expect(sent[0]).toMatchObject({ id: 7, result: { method: 'Page.navigate' } });
    expect(deps.windows[0].debuggerCommands.at(-1)?.method).toBe('Page.navigate');
  });

  it('focuses visible targets of the requested session only', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://visible.example/' },
      headless: false,
      session: 's1',
    });
    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://hidden.example/' },
      headless: true,
      session: 's1',
    });
    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'https://other.example/' },
      headless: false,
      session: 's2',
    });

    const [visible, hidden, other] = deps.windows;
    expect(bridge.focus('s1')).toBe(true);
    expect(visible.visible).toBe(true);
    expect(visible.show).toHaveBeenCalledTimes(1);
    expect(visible.focus).toHaveBeenCalledTimes(1);
    // headless / 其它会话的窗口不聚焦
    expect(hidden.show).not.toHaveBeenCalled();
    expect(hidden.focus).not.toHaveBeenCalled();
    expect(other.show).not.toHaveBeenCalled();
    expect(other.focus).not.toHaveBeenCalled();

    // 未知会话 / 无 visible 窗口 → false
    expect(bridge.focus('missing')).toBe(false);
    expect(bridge.focus('')).toBe(false);
  });

  it('skips destroyed windows when focusing', async () => {
    const deps = makeDeps();
    const bridge = new AgentBrowserBridge(deps);
    await bridge.dispatch({
      method: 'Target.createTarget',
      params: { url: 'about:blank' },
      headless: false,
      session: 's1',
    });
    deps.windows[0].destroyed = true;

    expect(bridge.focus('s1')).toBe(false);
    expect(deps.windows[0].show).not.toHaveBeenCalled();
    expect(deps.windows[0].focus).not.toHaveBeenCalled();
  });
});

describe('startAgentBrowserBridge', () => {
  it('requires the token header and dispatches commands over HTTP', async () => {
    const handle = await startAgentBrowserBridge(makeDeps(), { token: 'secret-token' });
    try {
      const base = `http://127.0.0.1:${handle.port}/command`;
      const unauthorized = await fetch(base, {
        method: 'POST',
        body: JSON.stringify({ method: 'Target.getTargets' }),
      });
      expect(unauthorized.status).toBe(401);

      const ok = await fetch(base, {
        method: 'POST',
        headers: { 'x-sage-bridge-token': 'secret-token' },
        body: JSON.stringify({ method: 'Target.getTargets', headless: true }),
      });
      expect(ok.status).toBe(200);
      expect(await ok.json()).toEqual({ result: { targetInfos: [] } });

      const bad = await fetch(base, {
        method: 'POST',
        headers: { 'x-sage-bridge-token': 'secret-token' },
        body: JSON.stringify({ method: 'Nope.method', headless: true }),
      });
      const payload = (await bad.json()) as { error?: { message: string } };
      expect(payload.error?.message).toContain('unsupported method');
    } finally {
      await handle.close();
    }
  });

  it('exposes focus on the handle and returns false without visible windows', async () => {
    const deps = makeDeps();
    const handle = await startAgentBrowserBridge(deps, { token: 'focus-token' });
    try {
      expect(handle.focus('s1')).toBe(false);

      const base = `http://127.0.0.1:${handle.port}/command`;
      const created = await fetch(base, {
        method: 'POST',
        headers: { 'x-sage-bridge-token': 'focus-token' },
        body: JSON.stringify({
          method: 'Target.createTarget',
          params: { url: 'https://visible.example/' },
          headless: false,
          session: 's1',
        }),
      });
      expect(created.status).toBe(200);

      expect(handle.focus('s1')).toBe(true);
      expect(deps.windows[0].show).toHaveBeenCalledTimes(1);
      expect(deps.windows[0].focus).toHaveBeenCalledTimes(1);
      expect(handle.focus('s2')).toBe(false);
    } finally {
      await handle.close();
    }
  });

  it('accepts WS only with the token and dispatches commands', async () => {
    const handle = await startAgentBrowserBridge(makeDeps(), { token: 'ws-token' });
    const ws = new WebSocket(
      `ws://127.0.0.1:${handle.port}/devtools/browser/embedded?token=ws-token&session=s1&headless=1`,
    );
    try {
      const reply = await new Promise<Record<string, unknown>>((resolve, reject) => {
        ws.once('open', () => ws.send(JSON.stringify({ id: 1, method: 'Target.getTargets' })));
        ws.once('message', (data) => resolve(JSON.parse(String(data)) as Record<string, unknown>));
        ws.once('error', reject);
        setTimeout(() => reject(new Error('ws timeout')), 3000);
      });
      expect(reply).toMatchObject({ id: 1, result: { targetInfos: [] } });
    } finally {
      ws.close();
      await handle.close();
    }
  });

  it('threads the WS conversation query into partition creation', async () => {
    const deps = makeDeps();
    const handle = await startAgentBrowserBridge(deps, { token: 'ws-token' });
    const ws = new WebSocket(
      `ws://127.0.0.1:${handle.port}/devtools/browser/embedded` +
        `?token=ws-token&session=s1&headless=1&conversation=conv-ws-99`,
    );
    try {
      const reply = await new Promise<Record<string, unknown>>((resolve, reject) => {
        ws.once('open', () =>
          ws.send(
            JSON.stringify({
              id: 1,
              method: 'Target.createTarget',
              params: { url: 'https://example.com/' },
            }),
          ),
        );
        ws.once('message', (data) => resolve(JSON.parse(String(data)) as Record<string, unknown>));
        ws.once('error', reject);
        setTimeout(() => reject(new Error('ws timeout')), 3000);
      });
      expect(reply).toMatchObject({ id: 1, result: { targetId: 't1' } });
      expect(deps.windowConversations).toEqual(['conv-ws-99']);
    } finally {
      ws.close();
      await handle.close();
    }
  });

  it('rejects WS without the token', async () => {
    const handle = await startAgentBrowserBridge(makeDeps(), { token: 'ws-token' });
    const ws = new WebSocket(`ws://127.0.0.1:${handle.port}/devtools/browser/embedded?session=s1`);
    try {
      const outcome = await new Promise<string>((resolve) => {
        ws.once('open', () => resolve('open'));
        ws.once('error', () => resolve('error'));
      });
      expect(outcome).toBe('error');
    } finally {
      ws.close();
      await handle.close();
    }
  });
});
