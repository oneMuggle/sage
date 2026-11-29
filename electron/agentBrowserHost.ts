/**
 * 内置 Agent 浏览器宿主（P1/P2-2）：把 Electron BrowserWindow / session 接到
 * `agentBrowserBridge` 的依赖注入接口上。
 *
 * P2-2 起窗口按对话落持久分区（`persist:sage-agent-<conversation>`），cookie /
 * localStorage 不再跨对话共享；无归属调用方（web_fetch 渲染池、旧路径）回落
 * 旧共享分区 `persist:sage-agent-browser`。窗口默认隐藏；visible 模式
 * （browser_login / 交互）显示真实窗口供用户操作。
 */

import { randomBytes } from 'node:crypto';
import { basename, join } from 'node:path';
import { app, BrowserWindow, session } from 'electron';

import {
  startAgentBrowserBridge,
  type AgentBrowserBridgeHandle,
  type BridgeSession,
  type BridgeWindow,
} from './agentBrowserBridge';
import { logger } from './logger';
import { plainChromeUa } from './plainChromeUa';
import { LEGACY_AGENT_PARTITION, agentPartitionFor } from './sessionPartition';

/** 旧共享分区（无归属 / session-only 场景仍使用）。 */
export const AGENT_BROWSER_PARTITION = LEGACY_AGENT_PARTITION;

/** partition → Electron session（首次创建时挂权限拒绝与下载转发）。 */
const partitionSessions = new Map<string, Electron.Session>();
/** webContents.id → 后端 browser_id（下载事件反查所属实例）。 */
const sessionByWebContents = new Map<number, string>();
/** 下载目录按浏览器实例（session）隔离；最后设置值作为无映射兜底。 */
const downloadDirs = new Map<string, string>();
let lastDownloadDir = '';
/** 桥的下载事件订阅者（startAgentBrowserHost 注入）。 */
const downloadHandlers = new Set<
  (method: string, params: Record<string, unknown>, sessionId?: string) => void
>();

function forwardDownload(
  item: Electron.DownloadItem,
  webContents: Electron.WebContents | undefined,
): void {
  // Electron 默认会弹保存对话框（隐藏/受控窗口下无人可点 → 下载卡死）。
  // 后端每个实例通过 Browser.setDownloadBehavior 指定目录；按触发下载的
  // webContents 反查实例，落到该实例目录；未映射（如弹窗子窗口）用最后
  // 一次设置的目录兜底，任何情况下都不允许弹对话框。
  const sessionId = webContents ? sessionByWebContents.get(webContents.id) : undefined;
  const saveDir =
    (sessionId ? downloadDirs.get(sessionId) : undefined) ||
    lastDownloadDir ||
    app.getPath('downloads');
  try {
    item.setSavePath(join(saveDir, basename(item.getFilename())));
  } catch {
    // setSavePath 失败时保持默认行为，不阻断事件上报
  }
  const guid = randomBytes(8).toString('hex');
  const emit = (method: string, extra: Record<string, unknown>): void => {
    for (const handler of downloadHandlers) {
      try {
        handler(method, { guid, ...extra }, sessionId);
      } catch {
        /* 单个订阅者异常不影响其他订阅者 */
      }
    }
  };
  emit('Browser.downloadWillBegin', {
    url: item.getURL(),
    suggestedFilename: item.getFilename(),
  });
  item.on('updated', (_e, state) => {
    emit('Browser.downloadProgress', {
      state: state === 'interrupted' ? 'canceled' : 'inProgress',
      receivedBytes: item.getReceivedBytes(),
      totalBytes: item.getTotalBytes(),
    });
  });
  item.once('done', (_e, state) => {
    emit('Browser.downloadProgress', {
      state: state === 'completed' ? 'completed' : 'canceled',
      receivedBytes: item.getReceivedBytes(),
      totalBytes: item.getTotalBytes(),
    });
  });
}

/** 取（必要时创建）分区 session，并挂一次性的权限拒绝与下载转发处理器。 */
function ensurePartitionSession(partition: string): Electron.Session {
  const existing = partitionSessions.get(partition);
  if (existing) return existing;
  const partitionSession = session.fromPartition(partition);
  partitionSession.setPermissionRequestHandler((_wc, _permission, callback) => {
    callback(false);
  });
  partitionSession.on('will-download', (_event, item, webContents) => {
    forwardDownload(item, webContents);
  });
  partitionSessions.set(partition, partitionSession);
  return partitionSession;
}

function wrapWindow(win: BrowserWindow): BridgeWindow {
  return {
    get webContents() {
      return win.webContents as unknown as BridgeWindow['webContents'];
    },
    show: () => win.show(),
    focus: () => win.focus(),
    close: () => win.close(),
    isDestroyed: () => win.isDestroyed(),
  };
}

/**
 * 在指定持久分区创建 Agent 浏览器窗口（含子窗口分区继承）。
 *
 * partition 由调用方用 `agentPartitionFor(conversation)` 派生；窗口的
 * webPreferences.partition 与 window.open 子窗口均落在同一分区。
 */
export function createAgentWindow(
  partition: string,
  visible: boolean,
  sessionId?: string,
  sessionsByWebContents: Map<number, string> = sessionByWebContents,
): BridgeWindow {
  const partitionSession = ensurePartitionSession(partition);
  const win = new BrowserWindow({
    show: visible,
    width: 1280,
    height: 860,
    title: 'Sage 浏览器',
    webPreferences: {
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
      partition,
    },
  });
  if (sessionId) {
    const webContentsId = win.webContents.id;
    sessionsByWebContents.set(webContentsId, sessionId);
    win.on('closed', () => sessionsByWebContents.delete(webContentsId));
  }
  try {
    const ua = plainChromeUa(win.webContents.getUserAgent());
    partitionSession.setUserAgent(ua);
    win.webContents.setUserAgent(ua);
  } catch {
    // UA 归一化失败不阻断窗口创建（降级为默认 UA）
  }
  // 与主窗口同口径：本地/自定义协议一律拒绝。但 http(s) 弹窗需放行——知网等
  // 检索入口依赖 window.open 的隐藏小窗建立代理会话（随即自行关闭），一律 deny
  // 会让这类站点直接死路（页面提示「弹窗被拦截」）。放行时强制沙箱化子窗口并
  // 继承当前对话分区；页面文本仍按不可信数据处理，站点策略在工具动作前复核域名。
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (!/^https?:\/\//i.test(url)) return { action: 'deny' };
    return {
      action: 'allow',
      overrideBrowserWindowOptions: {
        show: true,
        webPreferences: {
          sandbox: true,
          contextIsolation: true,
          nodeIntegration: false,
          partition,
        },
      },
    };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (!/^https?:\/\//i.test(url)) event.preventDefault();
  });
  return wrapWindow(win);
}

/**
 * 启动内置浏览器桥。返回 null 表示启动失败（调用方不注入 env，回落系统浏览器）。
 */
export async function startAgentBrowserHost(): Promise<AgentBrowserBridgeHandle | null> {
  try {
    /** partition → 桥会话（按需创建；cookies 读写落在对应分区）。 */
    const bridgeSessions = new Map<string, BridgeSession>();
    const bridgeSessionFor = (conversation?: string): BridgeSession => {
      const partition = agentPartitionFor(conversation);
      let bridgeSession = bridgeSessions.get(partition);
      if (!bridgeSession) {
        const partitionSession = ensurePartitionSession(partition);
        bridgeSession = {
          cookies: partitionSession.cookies as unknown as BridgeSession['cookies'],
          setDownloadPath: (path: string, sessionId?: string) => {
            lastDownloadDir = path;
            if (sessionId) downloadDirs.set(sessionId, path);
          },
        };
        bridgeSessions.set(partition, bridgeSession);
      }
      return bridgeSession;
    };
    const handle = await startAgentBrowserBridge({
      createWindow: (visible: boolean, sessionId?: string, conversation?: string) =>
        createAgentWindow(agentPartitionFor(conversation), visible, sessionId),
      getSession: (conversation?: string) => bridgeSessionFor(conversation),
      randomId: () => randomBytes(8).toString('hex'),
      log: (message: string) => logger.debug(message),
      onDownload: (handler) => {
        downloadHandlers.add(handler);
      },
    });
    logger.info('main: embedded agent browser bridge started', { port: handle.port });
    return handle;
  } catch (error) {
    logger.warn('main: embedded agent browser bridge failed to start', {
      error: error instanceof Error ? error.message : String(error),
    });
    return null;
  }
}
