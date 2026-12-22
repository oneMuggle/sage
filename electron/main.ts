/**
 * Electron main process — Sage desktop shell
 *
 * NOTE: ESLint flat config disabled for this file — uses Node.js globals
 * (require/process/console/__dirname) and CommonJS-style require() that the
 * browser-targeted eslint.config.js rejects. main process is Node, not
 * browser, so these are legitimate. If eslint.config.js is later extended
 * with a Node-flavored block for `electron/**`, remove this top-level
 * disable.
 *
 * Phase 1 (2026-06-13): Win7 tech-stack replacement
 * - Replaces Tauri 2.1.1 (which hard-depends on WebView2 = Win10+)
 * - Electron 21.4.4 ships bundled Chromium 106, the last Electron
 *   with official Windows 7 support (Electron 22+ drops Win7/8/8.1)
 *
 * Responsibilities:
 *   1. Spawn FastAPI Python backend (conda env `sage-backend`) on port 8765
 *   2. Wait for backend /health to be ready
 *   3. Create BrowserWindow loading Vite dev URL (dev) or dist/index.html (prod)
 *   4. Bridge IPC invoke/listen between renderer and backend HTTP/SSE
 *   5. Cleanly shut down backend subprocess on app quit
 *
 * Win7 compat flags (Phase 3 will tune further):
 *   - app.disableHardwareAcceleration() (Win7 GPU drivers flaky)
 *   - --no-sandbox (Win7 SUID-less chrome-sandbox)
 *   - --disable-gpu (compositor fallback)
 */
// Logger MUST be the first import — it must be initialized before the GPU
// compat flags below so any throw from `app.disableHardwareAcceleration()`
// or `app.commandLine.appendSwitch(...)` is captured to the NDJSON log file.
//
// NOTE: `electron` is imported FIRST so `app.isPackaged` (used in the
// initial log line below) is resolvable in the compiled CommonJS output.
// TypeScript preserves source order of imports; if `./logger` is required
// before `electron`, the `app.isPackaged` reference throws a TDZ error at
// runtime even though tsc --noEmit is happy.
import {
  app,
  BrowserWindow,
  clipboard,
  dialog,
  globalShortcut,
  ipcMain,
  Notification,
  shell,
} from 'electron';
// MUST stay before ./crashGuard and ./logger: logger.ts resolves
// app.getPath('userData') at module load, so the custom data-dir redirect
// (HKCU\Software\Sage\UserDataDir) has to happen first.
import { getUserDataBootstrapReport } from './bootstrapUserData';
import './crashGuard';
import { logger } from './logger';
import { release as osRelease } from 'node:os';
import { registerEditableContextMenu } from './contextMenu';
import { setupTrayAndGlobalShortcut } from './tray';
import { disposePet, getPetController, initPet } from './pet';
import { registerPetPackProtocol, registerPetPackScheme } from './pet/packProtocol';
import { petPacksDir } from './pet/packStore';
import {
  registerPreviewIpc,
  registerPreviewProtocol,
  registerPreviewScheme,
} from './previewProtocol';
import { closeSplashWindow, createSplashWindow, updateSplashStage } from './splash';
import {
  registerSageFileProtocol,
  registerWorkspaceRoot,
  unregisterWorkspaceRoot,
  registerAllowedPaths,
  unregisterAllowedPaths,
} from './sageFileProtocol';
import { extractSageUrlFromArgv, parseSageDeepLink, SAGE_PROTOCOL } from './deepLink';
import { loadFileWithRetry } from './loadFileRetry';
import { getCloseToTrayPath, readCloseToTray, writeCloseToTray } from './closeToTray';
import {
  getNotificationPrefsPath,
  isWithinQuietHours,
  QUIET_HOURS_END_HOUR,
  QUIET_HOURS_START_HOUR,
  readNotificationPrefs,
  writeNotificationPrefs,
  type NotificationPrefs,
} from './notificationPrefs';
import {
  SCHEDULER_NOTIFICATION_POLL_MS,
  startSchedulerNotificationPoller,
  type PendingNotificationsPayload,
} from './schedulerNotifications';
import { createWebhookDeliver } from './webhookDelivery';
import { showPendingNotification } from './orchNotifications';
import { createNotificationCoordinator } from './notificationCoordinator';
import { applyTaskbarAttention, decideTaskbarAttention } from './notifyOverlay';
import { readLogTimezone, writeLogTimezone } from './logTimezone';
import { setLogTimezone } from './logger';
import { detectProjectRoot } from './projectDetector';
import { registerProjectIpc } from './projectIpc';
import { releaseNotesFileName, releaseNotesVersionFromFile } from './releaseNotesPaths';
import { installPermissionPolicy } from './permissionPolicy';
import { createBackendReadyQueue } from './backendReadyQueue';
logger.info('main: process started', {
  pid: process.pid,
  electronVer: process.versions.electron,
  platform: process.platform,
  packaged: app.isPackaged,
});
logger.info('main: userData bootstrap', getUserDataBootstrapReport());

import { spawn, ChildProcess } from 'node:child_process';
import { randomBytes, randomUUID } from 'node:crypto';
import { basename, join, dirname, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
import {
  constants as fsConstants,
  lstatSync,
  statSync,
  existsSync,
  openSync,
  closeSync,
  writeSync,
  writeFileSync,
  readFileSync,
  readdirSync,
  realpathSync,
  mkdirSync,
  renameSync,
  unlinkSync,
} from 'node:fs';
import http from 'node:http';
import fetch from 'node-fetch';

import {
  relayChatStream,
  relayNdjsonToEvent,
  relayOrchEventsStream,
  relayShellStream,
  relaySkillNotifications,
  relaySseToEvent,
  WIKI_STREAM_ERROR,
} from './relay';
import { streamControllers } from './commands';
import { registerSkillsIpc } from './skillsIpc';
import { registerSpecialistIpc } from './specialistIpc';
import { registerRemoteMcpIpc, type RemoteMcpController } from './remoteMcpIpc';
import { RemoteTunnel } from './remoteTunnel';
import { registerOfficeIpc } from './officeIpc';
import { isPathWithinWorkspace } from './officePaths';
import { registerMediaIpc } from './mediaIpc';
import { buildApplicationMenu } from './menu';
import { showStartupFailureDialog } from './showStartupFailureDialog';
import { cleanupOlderThan } from './logRotate';
import { registerLogIpc } from './ipc/logIpc';
import { registerModelDownloadIpc } from './modelDownloadIpc';
import { registerComponentsIpc } from './componentsIpc';
import { registerArenaTokenWindow } from './arenaTokenWindow';
import type { AgentBrowserBridgeHandle } from './agentBrowserBridge';
import { startAgentBrowserHost } from './agentBrowserHost';
import { handleBrowserPanelCommand } from './browserPanel';
import { registerUpdateIpc } from './updateIpc';
import { registerDataDirIpc } from './dataDirIpc';
import { UpdateScheduler } from './update/scheduler';
import { ChangelogService } from './remoteChangelog';
import { registerFeedbackIpc } from './feedback/feedbackIpc';
import { getFeedbackConfig } from './feedback/feedbackConfig';
import { getGlobalSyncer, initGlobalFeedbackSyncer } from './feedback/feedbackSyncer';
import { UpdateManager } from './updateManager';
import { ProviderStore } from './update/providerStore';
import { ProviderRegistry } from './update/providers/registry';
import { registerProviderIpc } from './update/providerIpc';
import { createGenericHttpProvider } from './update/providers/genericHttp';
import { createGithubReleasesProvider } from './update/providers/github';
import { createGiteeReleasesProvider } from './update/providers/gitee';
import { createGitlabReleasesProvider } from './update/providers/gitlab';
import { ENABLE_UPDATE_PROVIDERS_UI } from './update/featureFlag';
import { resolveBackendLaunchCommand, resolveDoctorLaunchCommand } from './backendLauncher';
import { loadBuildManifest, ownsBackend, type BackendHealthEnvelope } from './buildManifest';
import { isCurrentGeneration, type BackendGeneration } from './backendSupervisor';
import { parseOrchEventName } from './eventRouting';
import { killOrphanedBackendOnPort } from './orphanBackendKiller';
import { createIncrementalUtf8Decoder } from './incrementalUtf8Decoder';
import { BackendNotReadyError, invokeBackend } from './invoke';
import { runDoctorCheck } from './doctor';
import { runRuntimeChecks, showRuntimeMissingDialog, isLegacyWindows } from './runtime-check';
import { resolveSageDbPath, resolveSageModelsDir, resolveSageUserDataDir } from './userDataPaths';
import { appendCrashEvent, buildCrashEvent } from './crashJournal';
import {
  bumpLevel,
  effectiveAppFeatures,
  effectiveFlags,
  newProfile,
  readCompatProfile,
  writeCompatProfile,
} from './compatProfile';
import {
  advanceStage,
  classifyPrevious,
  createRunState,
  markEnded,
  readLastRun,
  writeLastRun,
} from './lastRunState';
import { createHeartbeatMonitor } from './heartbeat';
import { fetchStartupStatus } from './startupStatus';
import type { StartupStatusSnapshot } from './startupStatus';
import { openRescueTool, runRescueReport, showCrashRecoveryDialog } from './rescueDialogs';
import { installDefaultWebContentsHardening } from './webContentsHardening';
import { mainWindow, setMainWindow } from './mainWindow';
import {
  initDiagnosticExport,
  runDiagnosticExport,
  runDiagnosticPreview,
} from './diagnosticExport';

const BACKEND_PORT = Number(process.env.PYTHON_BACKEND_PORT ?? 8765);
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const BACKEND_HEALTH = `${BACKEND_URL}/health/proof`;
// Progressive readiness：后端存活后轮询的逐模块 warmup 快照（纯内存端点）。
const BACKEND_READY_STATUS = `${BACKEND_URL}/health/ready`;
const STARTUP_STATUS_POLL_INTERVAL_MS = 1000;
const STARTUP_STATUS_POLL_DEADLINE_MS = 120_000;
const isDev = process.env.NODE_ENV !== 'production' && !app.isPackaged;
const VITE_DEV_URL =
  process.env.VITE_DEV_SERVER_URL ?? `http://localhost:${process.env.VITE_DEV_PORT ?? 1420}`;
const buildManifest = loadBuildManifest(
  process.resourcesPath ? join(process.resourcesPath, 'build-manifest.json') : '',
  // CRITICAL: guard app.getVersion() for vitest environments where the
  // `electron` module mock (`vi.mock('electron', () => ({ app: { ... } }))`)
  // does not include `getVersion`. Production Electron always provides it,
  // but the test_backend_auto_restart.test.ts suite loads main.ts for
  // module-level side effects (loading buildManifest triggers parseLogPaths,
  // which spawns fs calls that error out in jsdom), so we cannot mock
  // `loadBuildManifest` away cleanly. Optional-chaining + a stable fallback
  // lets tests pass without forking the load path.
  { version: typeof app.getVersion === 'function' ? app.getVersion() : 'unknown' },
);

// A process-wide single-instance lock prevents two Electron supervisors from
// racing over the same backend port and database.
//
// CRITICAL: guard app.requestSingleInstanceLock() for vitest environments
// where the `electron` module mock in test_backend_auto_restart.test.ts
// doesn't provide requestSingleInstanceLock. Production Electron always
// provides it; the vitest mock intentionally exposes only the surface the
// suite actually exercises. Same rationale as the app.getVersion() guard at
// line 84 above.
const gotSingleInstanceLock =
  typeof app.requestSingleInstanceLock === 'function' ? app.requestSingleInstanceLock() : true;
// E-1 (round5 批次 E): sage:// 深链协议注册。Windows/Linux 生效于注册表
// （第二实例带 URL 参数走 second-instance）; macOS 走 open-url 事件。
// vitest guard 同 requestSingleInstanceLock —— 测试 mock 不提供该 API。
if (typeof app.setAsDefaultProtocolClient === 'function') {
  try {
    app.setAsDefaultProtocolClient(SAGE_PROTOCOL);
  } catch {
    /* 注册失败不阻断启动（如便携模式无注册表写权限） */
  }
}

if (!gotSingleInstanceLock) {
  // CRITICAL: short-circuit ALL subsequent initialization, not just app.quit().
  //
  // app.quit() schedules an async shutdown (next-tick); without a hard cutover
  // the rest of this module would still execute on the next tick — building a
  // second BrowserWindow, registering IPC handlers, spawning a second backend
  // on the same port, clashing with the running supervisor. process.exit(0)
  // is the synchronous terminator that prevents the duplicate-state race the
  // previous "app.quit(); (continue)" pattern caused.
  app.quit();
  process.exit(0);
}

// 二次启动时聚焦/还原已有主窗口。没有这个处理器, 双击图标会静默退出,
// 用户观感是"点了没反应"。
app.on('second-instance', (_event, argv) => {
  const petController = getPetController();
  // Prefer the real main window; the pet overlay (focusable:false) and the
  // built-in browser are windows too, so never focus them as "the app".
  const fallback = BrowserWindow.getAllWindows().find(
    (candidate) => !petController?.isPetSender(candidate.webContents),
  );
  const win = mainWindow ?? fallback ?? null;
  // E-1: 第二实例可能携带 sage:// 深链 —— 聚焦窗口并跳转到目标会话
  const sageUrl = extractSageUrlFromArgv(Array.isArray(argv) ? argv : []);
  if (sageUrl) {
    const link = parseSageDeepLink(sageUrl);
    if (link && win) {
      if (win.isMinimized()) win.restore();
      if (!win.isVisible()) win.show();
      win.focus();
      win.webContents.send('sage:event:session-notify-click', { sessionId: link.sessionId });
      return;
    }
  }
  if (!win) return;
  if (win.isMinimized()) win.restore();
  if (!win.isVisible()) win.show();
  win.focus();
});

// E-1: macOS 深链入口（open-url 仅 macOS 触发）
app.on('open-url', (event, url) => {
  event.preventDefault();
  const link = parseSageDeepLink(typeof url === 'string' ? url : '');
  if (!link) return;
  const win = mainWindow ?? BrowserWindow.getAllWindows()[0];
  if (!win) return;
  if (win.isMinimized()) win.restore();
  if (!win.isVisible()) win.show();
  win.focus();
  win.webContents.send('sage:event:session-notify-click', { sessionId: link.sessionId });
});

// Window dimensions
const DEFAULT_WINDOW_WIDTH = 1280;
const DEFAULT_WINDOW_HEIGHT = 800;
const MIN_WINDOW_WIDTH = 1024;
const MIN_WINDOW_HEIGHT = 640;

// Timeouts (milliseconds)
// 2026-08-26: bump 30_000 → 90_000 — 实测 conda wrapper + Python + uvicorn 在
// Linux 上启动 + bind 8765 需要 ~50-65s (60s 仍然卡边界超时). 90s 给后端充足
// 启动窗口, 避免触发"startup failed"对话框. 用户实测在 60s 边界 listen 8765,
// 后端实际可用但 Electron poll 已先 timeout.
const BACKEND_HEALTH_TIMEOUT_MS = 90_000;
const BACKEND_SHUTDOWN_TIMEOUT_MS = 3_000;
const HTTP_REQUEST_TIMEOUT_MS = 1_000;

// 2026-11-09 (startup perf): 主窗口「有内容才显示」的兜底时限。
// 正常放行路径是 ready-to-show 或渲染层 first-paint 任一满足，
// 只有渲染层彻底起不来（老平台 ready-to-show 不触发）才落到这个兜底。
// 不用 dom-ready：它早于首帧（实测 2.6s），等于把白屏放回来。
// dev 用 120s：Vite 冷启动要按需 transform 整个模块图（实测 70s+），
// 此时渲染层既没 ready-to-show 也没 first-paint，兜底太早会把白屏放出来；
// 生产是静态资源，15s 足够，任何异常都不该让用户等更久。
const MAIN_WINDOW_SHOW_FALLBACK_MS = isDev ? 120_000 : 15_000;

// V8 heap limit (MB) - Win7 compat: cap V8 heap to 2GB so Win7 systems
// with 4GB RAM don't OOM-kill during chat streaming
const V8_MAX_OLD_SPACE_SIZE_MB = 2048;

// Win7 compat: disable GPU + sandbox BEFORE app ready.
// Order matters — these flags must be set before `whenReady()`.
//
// Why each flag:
//   - disableHardwareAcceleration: Win7 GPU drivers are flaky under V8/Blink;
//     falling back to software compositing is more reliable on legacy GPUs.
//   - --no-sandbox: Win7 lacks the SUID chrome-sandbox helper (chmod 4755
//     chrome-sandbox), so Electron refuses to launch sandboxed.
//   - --disable-gpu: forces CPU compositor path; Win7 D3D11 drivers
//     often crash Electron's GPU process.
//   - --disable-software-rasterizer: opt out of Skia software rasterizer
//     to avoid Win7 GPU driver DLL conflicts.
//   - --in-process-gpu: keep GPU in main process (Win7 multi-process model
//     is more crash-prone than single-process).
//   - --disable-features=VizDisplayCompositor: skip Chromium's Viz
//     display compositor; Win7 D3D11 not feature-complete.
//   - --js-flags=--max-old-space-size=${V8_MAX_OLD_SPACE_SIZE_MB}: cap V8 heap to 2GB so Win7
//     systems with 4GB RAM don't OOM-kill during chat streaming.
//
// S2 (P3 安全批次): sandbox 按平台条件化。--no-sandbox 此前无条件生效,
// Win10/11 用户白白失去渲染进程隔离。现在仅旧版 Windows (6.x, 即 Win7/8
// 的 SUID-less chrome-sandbox 场景) 与 SAGE_NO_SANDBOX=1 显式逃生门关闭
// sandbox; 现代平台恢复 Chromium sandbox —— preload 只依赖 electron 运行
// 时 API (contextBridge/ipcRenderer), 满足 sandboxed preload 约束。
// GPU 系 flag 仍保留 (Electron 升级专项统一重审)。
const NEEDS_NO_SANDBOX = isLegacyWindows() || process.env.SAGE_NO_SANDBOX === '1';
installDefaultWebContentsHardening((url) => openExternalSafely(url)); // Electron 21 公告缓解，见模块注释
app.disableHardwareAcceleration();
if (NEEDS_NO_SANDBOX) {
  app.commandLine.appendSwitch('no-sandbox');
}
app.commandLine.appendSwitch('disable-gpu');
app.commandLine.appendSwitch('disable-software-rasterizer');
app.commandLine.appendSwitch('in-process-gpu');
// 2026-09-17: Win7 内网闪退缓解 — 缺 KB2670838 / KB3033929 时 Chromium 106
// 找不到 DirectWrite/Vulkan 支持, 关 SkiaRenderer + ChromeOS 视频解码 + Vulkan
// 后降级到软件渲染路径。注意 Chromium 的 appendSwitch('disable-features', ...)
// 多次调用以最后一次为准, 所以 Win7 分支必须把全部禁用的 feature 写在同一
// 个 appendSwitch 里, 否则会被后面的 switch 覆盖。
// 2026-11-11: Win7 桌宠透明实验 — 默认保留 VizDisplayCompositor（它是 Win7 启动
// 稳定性的关键缓解项，关闭曾修复内网闪退）。仅当显式设置
// SAGE_PET_TRANSPARENCY_EXPERIMENT=1 时才移除它，供真机验证透明窗口是否恢复；
// 验证失败可直接取消该环境变量回滚，不影响普通用户的启动稳定性。
const PET_DISABLE_FEATURES_BASE =
  'Vulkan,UseSkiaRenderer,CalculateNativeWinOcclusion,UseChromeOSDirectVideoDecoder';
const petTransparencyExperiment =
  isLegacyWindows() && process.env.SAGE_PET_TRANSPARENCY_EXPERIMENT === '1';
const disableFeaturesList = petTransparencyExperiment
  ? PET_DISABLE_FEATURES_BASE
  : `VizDisplayCompositor,${PET_DISABLE_FEATURES_BASE}`;
app.commandLine.appendSwitch('disable-features', disableFeaturesList);
app.commandLine.appendSwitch('js-flags', `--max-old-space-size=${V8_MAX_OLD_SPACE_SIZE_MB}`);
app.commandLine.appendSwitch('force-webrtc-ip-handling-policy', 'disable_non_proxied_udp');
// P3 (plan §5.9): arena token 窗口反节流 —— 隐藏窗口被 Chromium 判为后台/
// 被遮挡时会节流定时器, grecaptcha 长时间不回调 (reference token_server.py
// 实测必需)。CalculateNativeWinOcclusion 已并入上面的 disable-features
// (appendSwitch 同名后写覆盖, 不能二次单独追加)。
app.commandLine.appendSwitch('disable-background-timer-throttling');
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');
app.commandLine.appendSwitch('disable-renderer-backgrounding');
// Win7 旧版 Windows 进一步降级: 关闭 GPU 合成 + GPU sandbox + /dev/shm
// (Chromium 在 Win7 上 /dev/shm 不存在会 fallback 到 tmp, 提前关掉减少日志噪音)
// 桌宠透明实验模式 (SAGE_PET_TRANSPARENCY_EXPERIMENT=1) 跳过 disable-gpu-compositing，
// 否则窗口合成器无 per-pixel alpha，透明注定失败；sandbox/dev-shm 与透明无关，照常关闭。
if (isLegacyWindows()) {
  if (!petTransparencyExperiment) {
    app.commandLine.appendSwitch('disable-gpu-compositing');
  }
  app.commandLine.appendSwitch('disable-gpu-sandbox');
  app.commandLine.appendSwitch('disable-dev-shm-usage');
}

// ── 2026-11-08: 启动看门狗 / 兼容档位 / 崩溃 journal ─────────────────────────
// 任何写入失败都 fail-open：诊断是增强能力，绝不能反过来阻断启动。
const DIAG_DIR = join(resolveSageUserDataDir(), 'diagnostics');
const LAST_RUN_FILE = join(DIAG_DIR, 'last-run.json');
const CRASH_JOURNAL_FILE = join(DIAG_DIR, 'crash-journal.jsonl');
const COMPAT_PROFILE_FILE = join(DIAG_DIR, 'compat.json');
const DOCTOR_LAST_FILE = join(DIAG_DIR, 'doctor-last.json');
const BOOT_ID = `${new Date().toISOString()}-${randomUUID().slice(0, 8)}`;

let compatProfile = readCompatProfile(COMPAT_PROFILE_FILE);
const safeModeEnv = process.env.SAGE_SAFE_MODE ?? '';
const forcedSafeModeActive = /^[0-3]$/.test(safeModeEnv);
if (forcedSafeModeActive) {
  compatProfile = newProfile(Number.parseInt(safeModeEnv, 10), 'env: SAGE_SAFE_MODE');
}
const previousRun = readLastRun(LAST_RUN_FILE);
const previousKind = classifyPrevious(previousRun);
const bootCrashCount = previousKind === 'unclean' ? 1 : 0;
if (!forcedSafeModeActive && previousKind === 'clean' && compatProfile.level > 0) {
  // 自愈：连续 3 次正常启动后自动降一档，避免一次误判导致永久降级。
  const stable = (compatProfile.stableBoots ?? 0) + 1;
  if (stable >= 3) {
    compatProfile = newProfile(
      Math.max(0, compatProfile.level - 1),
      '3 stable boots: downgrade one level',
    );
    compatProfile.stableBoots = 0;
  } else {
    compatProfile = { ...compatProfile, stableBoots: stable };
  }
  try {
    writeCompatProfile(COMPAT_PROFILE_FILE, compatProfile);
  } catch (err) {
    logger.warn('main: write compat stable counter failed', { err: String(err) });
  }
}
if (!forcedSafeModeActive && previousKind === 'unclean' && compatProfile.level < 3) {
  compatProfile = bumpLevel(
    compatProfile,
    `previous run unclean (${previousRun?.endReason ?? 'unknown'})`,
    new Date().toISOString(),
  );
  compatProfile = { ...compatProfile, stableBoots: 0 };
  try {
    writeCompatProfile(COMPAT_PROFILE_FILE, compatProfile);
  } catch (err) {
    logger.warn('main: write compat profile failed', { err: String(err) });
  }
}
for (const flag of effectiveFlags(compatProfile)) {
  app.commandLine.appendSwitch(flag);
}
const compatAppFeatures = effectiveAppFeatures(compatProfile);

let runState = createRunState({
  bootId: BOOT_ID,
  appVersion: app.getVersion(),
  electron: process.versions.electron ?? 'unknown',
  safeModeLevel: compatProfile.level,
  nowIso: new Date().toISOString(),
  nowMs: Date.now(),
});

function persistRunState(): void {
  try {
    writeLastRun(LAST_RUN_FILE, runState);
  } catch (err) {
    logger.warn('main: write last-run failed', { err: String(err) });
  }
}

function markBootStage(stage: string): void {
  runState = advanceStage(runState, stage, Date.now());
  persistRunState();
}

persistRunState();

// 心跳超时阈值：默认 120s（原 60s 在内存压力下易误判）。
// 可通过 SAGE_HEARTBEAT_TIMEOUT_MS 环境变量覆盖（便于测试）。
const rendererHeartbeat = createHeartbeatMonitor({
  timeoutMs: process.env.SAGE_HEARTBEAT_TIMEOUT_MS
    ? parseInt(process.env.SAGE_HEARTBEAT_TIMEOUT_MS, 10)
    : 120_000,
});
let recoveryDialogShown = false;

async function handleRendererRecovery(reason: string): Promise<void> {
  if (recoveryDialogShown) return;
  recoveryDialogShown = true;
  try {
    const choice = await showCrashRecoveryDialog({
      crashCount: Math.max(1, bootCrashCount),
      reason,
      safeModeLevel: compatProfile.level,
    });
    if (choice === 'safe-mode') {
      try {
        const next = bumpLevel(
          compatProfile,
          `user chose safe mode after ${reason}`,
          new Date().toISOString(),
        );
        writeCompatProfile(COMPAT_PROFILE_FILE, next);
      } catch (err) {
        logger.warn('main: write compat profile failed before relaunch', { err: String(err) });
      }
      // 标记本次运行已处理：app.exit() 不触发 before-quit，若不标记，
      // 下次启动会把本次 unclean 再升一档（双重升档）。
      runState = markEnded(runState, 'clean', 'safe-mode-restart', new Date().toISOString());
      persistRunState();
      try {
        await shutdownBackend();
      } catch (err) {
        logger.warn('main: shutdownBackend before relaunch failed', { err: String(err) });
      }
      app.relaunch();
      app.exit(0);
      return;
    }
    if (choice === 'repair-tool') {
      await openRescueTool();
      return;
    }
    if (choice === 'report') {
      const result = await runRescueReport();
      await dialog.showMessageBox({
        type: result.ok ? 'info' : 'error',
        title: '诊断包',
        message: result.ok ? '诊断包已生成' : '诊断包生成失败',
        detail: result.message,
        buttons: ['确定'],
        noLink: true,
      });
      return;
    }
    app.quit();
  } catch (err) {
    logger.warn('main: renderer recovery dialog failed', { err: String(err) });
  }
}

/**
 * 渲染层首帧回调 —— createMainWindow() 注册，用于放行主窗口显示。
 *
 * 2026-11-09 (startup perf): 主窗口改为「有内容才显示」。渲染层 React 挂载后
 * 两个 rAF 上报 sage:boot:first-paint，此刻页面已经有内容；dev 模式 Vite 要
 * 按需 transform 整个模块图（实测 70s+），此时既没有 ready-to-show 也没有
 * first-paint，提前放行窗口只会让用户盯着白屏。
 */
let onRendererFirstPaint: (() => void) | null = null;

function startHeartbeatWatchdog(): void {
  // 首帧上报始终启用（诊断需要），心跳监控可单独关闭。
  ipcMain.on('sage:boot:first-paint', () => {
    markBootStage('first_paint');
    onRendererFirstPaint?.();
  });
  // CI stub / demo 模式 / 显式关闭：不启用心跳超时监控，避免误弹恢复对话框。
  if (process.env.SAGE_HEARTBEAT_DISABLED === '1' || process.env.SAGE_SKIP_BACKEND === '1') {
    return;
  }
  ipcMain.on('sage:heartbeat', () => rendererHeartbeat.beat());
  const timer = setInterval(() => {
    if (!rendererHeartbeat.check()) return;
    // 心跳超时 ≠ 渲染进程死亡。内存压力下 setInterval 会被 OS 节流，
    // 渲染进程可能只是响应慢而非崩溃。先验证实际状态再决定是否标记 unclean，
    // 避免误弹"前端进程异常退出"对话框。
    const win = mainWindow;
    if (win && !win.isDestroyed()) {
      const wc = win.webContents;
      if (!wc.isDestroyed() && !wc.isCrashed()) {
        // 渲染进程仍存活 — 只是心跳慢，重置监视器，不标记 unclean
        logger.info('heartbeat timeout but renderer alive, skipping unclean mark', {
          pid: wc.getOSProcessId(),
        });
        rendererHeartbeat.reset();
        return;
      }
    }
    runState = markEnded(runState, 'unclean', 'frontend-heartbeat-lost', new Date().toISOString());
    persistRunState();
    appendCrashEvent(CRASH_JOURNAL_FILE, {
      ts: new Date().toISOString(),
      bootId: BOOT_ID,
      event: 'frontend-heartbeat-lost',
      safeModeLevel: compatProfile.level,
    });
    void handleRendererRecovery('frontend heartbeat lost');
  }, 15_000);
  timer.unref?.();
}

// 2026-10-31: sage-pet:// serves imported pet packs from <userData>/pets/.
// Scheme privileges must be declared before `app.whenReady()` resolves; the
// handler itself is registered inside the whenReady chain below.
registerPetPackScheme();
// 2026-11-04: sage-preview:// scheme 特权声明（在 app.whenReady 之前），
// 协议处理器与 IPC 在 whenReady 链里注册。
registerPreviewScheme();

let backendProc: ChildProcess | null = null;
let backendGeneration = 0;
let currentBackend: BackendGeneration | null = null;
let backendLifecycle: 'idle' | 'starting' | 'ready' | 'stopping' = 'idle';
let backendAuthToken: string | null = null;
// Progressive readiness：最近一次 /health/ready 快照 + 轮询定时器。
let lastStartupStatus: StartupStatusSnapshot | null = null;
let startupStatusPollTimer: ReturnType<typeof setInterval> | null = null;
// L3 收尾定时器提升为模块级：旧轮询周期遗留的收尾定时器不得杀掉新一轮。
let startupStatusSettleTimer: ReturnType<typeof setTimeout> | null = null;
// 轮询周期代号：每次启动/停止自增，in-flight 请求返回后据此丢弃过期结果。
let startupStatusEpoch = 0;

/**
 * PR #2976 让主窗口先于后端 ready 展示；窗口期（约 10s+）内渲染层的首屏
 * IPC 请求若被 readiness gate 直接拒绝，组件没有重试路径（loadSessions、
 * workspace bind 等一次性请求），导致侧边栏会话列表为空、文档工作台常驻
 * "后端服务尚未就绪"横幅。这里的队列把窗口期请求暂存，lifecycle 变 ready
 * 后 flush；仅在终止状态（退出 / 自动重启耗尽）rejectAll。
 */
const backendReadyQueue = createBackendReadyQueue({
  logger: { warn: (message, meta) => logger.warn(message, meta) },
});

/**
 * 后端已进入不可恢复的失败状态：自动重启次数耗尽且没有待执行的重启。
 * 此时排队请求没有未来，应立即拒绝（与旧行为一致）。
 */
function isBackendTerminallyFailed(): boolean {
  return restartCount >= MAX_RESTART_ATTEMPTS && !restartTimer;
}

/**
 * 内置 Agent 浏览器桥（P1）。仅 Win7 / SAGE_FORCE_EMBEDDED_BROWSER=1 时启动；
 * 端口与 token 通过 env 传给后端，后端 browser_* 工具据此使用 Sage 自带 Chromium。
 */
let agentBrowserHandle: AgentBrowserBridgeHandle | null = null;
let updateManager: UpdateManager | null = null;
// P2 (2026-10-19): detected project root from startup cwd — used as fallback
// auto-bind target for new sessions when no lastWorkspace is stored.
let detectedProjectRoot: string | null = null;
async function reportUpdateStartupFailure(reason: string): Promise<boolean> {
  try {
    return (await updateManager?.onAppStartupFailure(reason)) ?? false;
  } catch (err) {
    logger.warn('main: startup recovery failed', { error: String(err) });
    return false;
  }
}

let cleanupUpdateIpc: (() => void) | null = null;
let cleanupProviderIpc: (() => void) | null = null;
// 2026-12-22: 周期更新检查调度器（启动延迟首查 + checkIntervalHours 周期）。
let updateScheduler: UpdateScheduler | null = null;
// 2026-12-22: 更新日志拉取服务（lazy 构造，首次 IPC 调用时初始化）。
let changelogService: ChangelogService | null = null;

/** 2026-12-22: 打包内 CHANGELOG.md 读取（离线兜底 + sage:changelog:read）。 */
function readLocalChangelogFile(): string {
  const isPackaged = app.isPackaged;
  const filePath = isPackaged
    ? join(process.resourcesPath, 'CHANGELOG.md')
    : join(__dirname, '..', '..', 'CHANGELOG.md');
  return readFileSync(filePath, 'utf-8');
}

function getChangelogService(): ChangelogService {
  if (!changelogService) {
    changelogService = new ChangelogService({
      repoResolver: async () => (updateManager ? updateManager.getActiveGithubRepo() : null),
      localReader: async () => {
        try {
          return readLocalChangelogFile();
        } catch {
          return null;
        }
      },
    });
  }
  return changelogService;
}

// PR-B: backend auto-restart state
//
// When the backend subprocess exits unexpectedly (crash, OOM-kill, broken
// installer re-spawn) we retry up to MAX_RESTART_ATTEMPTS times with
// exponential backoff (RESTART_BASE_DELAY_MS * 2^n, capped at
// RESTART_MAX_DELAY_MS) so a transient conda hiccup doesn't white-screen
// the app. After MAX_RESTART_ATTEMPTS exhausted, the renderer is told via
// `backend:disconnected { attempt: -1 }` to show a "please restart Sage"
// banner.
//
// `appIsQuitting` is set true in `before-quit` so the user-initiated quit
// path doesn't trigger a fresh restart loop.
let restartCount = 0;
let restartTimer: NodeJS.Timeout | null = null;
let appIsQuitting = false;
// 2026-11-09: 窗口失去焦点的时间戳，M2 recap 自动触发（5 分钟回归检测）。null=当前聚焦。
let lastBlurAtMs: number | null = null;
const MAX_RESTART_ATTEMPTS = 3;
const RESTART_BASE_DELAY_MS = 1000;
const RESTART_MAX_DELAY_MS = 8000;

/**
 * 演示模式持久化 (2026-08-27): 用户在 Settings → 通用 里打开"演示模式"
 * 开关后, renderer 通过 IPC 写入 <userData>/sage-demo-mode.json。
 * main 启动时读取该文件: true → 跳过 Python 后端 spawn, 镜像
 * SAGE_DEMO_MODE=1 环境变量分支 (electron/main.ts:1329). 关掉开关
 * 用户下次启动即恢复正常 LLM 路径。
 *
 * 文件位置选择: 与 SAGE_DB_PATH / SAGE_USER_DATA_DIR 的用户级写入策略
 * 一致 (见 spawnBackend() 注释 line 213-215), packaged 模式用
 * app.getPath('userData'), dev 模式用 <project>/data。
 */
function getDemoModePath(): string {
  if (app.isPackaged) return join(app.getPath('userData'), 'sage-demo-mode.json');
  return join(process.cwd(), 'data', 'sage-demo-mode.json');
}

function readDemoMode(): boolean {
  try {
    const raw = readFileSync(getDemoModePath(), 'utf-8');
    const parsed = JSON.parse(raw) as { demoMode?: unknown };
    return parsed.demoMode === true;
  } catch {
    // 文件不存在/JSON 损坏 → 默认 false (正常 LLM 路径)
    return false;
  }
}

// E-2 (round5 批次 E): 关闭即隐藏到托盘（默认关，保持既有用户预期）
let closeToTrayEnabled = false;
try {
  closeToTrayEnabled = readCloseToTray(
    getCloseToTrayPath(app.isPackaged, app.getPath('userData'), process.cwd()),
  );
} catch {
  closeToTrayEnabled = false;
}

// 2026-11-05: 通知偏好（主进程持有 JSON，同 closeToTray）。读取失败保持默认开启，
// 升级用户不会被静默静音。发 OS 通知前统一读这个内存态。
let notificationPrefs: NotificationPrefs = {
  enabled: true,
  backgroundTasks: true,
  offPeakTasks: true,
  quietHoursEnabled: false,
  webhookUrl: '',
  slackWebhookUrl: '',
  webhookSecret: '',
};
try {
  notificationPrefs = readNotificationPrefs(
    getNotificationPrefsPath(app.isPackaged, app.getPath('userData'), process.cwd()),
  );
} catch {
  // 保持 DEFAULT（全开）
}

// P2-Z (round5 批次 D): 主进程统一通知协调器 —— outbox 轮询器 / 会话通知 /
// 审批通知 / 反馈回复四条 OS 通知路径共用同一决策点：dedupeKey TTL 去重、
// 主窗口聚焦抑制、子代理在跑抑制父完成通知、按 kind 声音档。
const notificationCoordinator = createNotificationCoordinator({
  isSupported: () => Notification.isSupported(),
  isWindowFocused: () => {
    const win = mainWindow;
    return !!win && !win.isDestroyed() && win.isFocused();
  },
  display: ({ title, body, silent, onClick }) => {
    const notification = new Notification({ title, body, silent });
    if (onClick) notification.on('click', onClick);
    notification.show();
  },
  log: (event, details) => logger.warn(event, details),
});

let demoModeFromSettings = false;
try {
  demoModeFromSettings = readDemoMode();
  if (demoModeFromSettings) {
    logger.info('main: demo mode active (persisted settings) — backend spawn suppressed');
  }
} catch (err) {
  logger.warn('main: failed to read demo mode settings', { error: String(err) });
}

// 日志时区 (2026-09-17): 从 userData JSON 读取, 应用到 Electron logger + 传给 Python 后端.
let logTimezoneFromSettings = 'local';
try {
  logTimezoneFromSettings = readLogTimezone();
  setLogTimezone(logTimezoneFromSettings);
  // 同时设置 env 变量, spawnBackend 会传给 Python 后端.
  process.env.SAGE_LOG_TIMEZONE = logTimezoneFromSettings;
} catch (err) {
  logger.warn('main: failed to read log timezone settings', { error: String(err) });
}

// Set by spawnBackend() when the resolver reports a broken installer, so the
// startup-failure path in app.whenReady() can SKIP its own dialog (which
// would otherwise show a misleading "port 8765 occupied / conda not installed"
// message 30s after the user already saw the accurate broken-installer dialog).
//
// Without this sentinel the user would see two stacked modal dialogs: a
// correct one immediately, then a misleading one ~30s later.
let reportedBrokenInstaller = false;

/**
 * Locate and spawn the Python interpreter that runs the FastAPI backend.
 *
 * Decision logic lives in `electron/backendLauncher.ts` (pure, unit-tested).
 * This wrapper:
 *   1. Computes SAGE_DB_PATH (uses electron's userData when packaged).
 *   2. Calls the resolver.
 *   3. spawns the returned cmd, OR — if the resolver says the installer is
 *      broken (bundled Python missing, macOS unsupported, etc.) — surfaces a
 *      user-friendly error dialog and returns a no-op stub process that exits
 *      immediately.
 *
 * Why "broken installer" → dialog instead of "spawn conda as fallback":
 *   The previous implementation fell back to `spawn('conda', ...)` when
 *   bundled Python was missing. End-user machines have no conda, so this
 *   produced an opaque "spawn conda ENOENT" JavaScript crash in the main
 *   process — the actual cause (missing bundled Python) was hidden.
 *   We now refuse the fallback in packaged mode and tell the user what to do.
 */
/**
 * Optional bundled Tesseract (Win7/Linux): resources/tesseract/tesseract[.exe].
 * Release builders can drop the binary there; dev env stays unaffected and an
 * explicit SAGE_TESSERACT_PATH always wins.
 */
function resolveBundledTesseract(): string | null {
  if (process.env.SAGE_TESSERACT_PATH) return null;
  const resourcesPath = process.resourcesPath;
  if (!resourcesPath) return null;
  const exeName = process.platform === 'win32' ? 'tesseract.exe' : 'tesseract';
  const candidates = [
    join(resourcesPath, 'tesseract', exeName),
    join(resourcesPath, 'tesseract', 'bin', exeName),
  ];
  return candidates.find((candidate) => existsSync(candidate)) ?? null;
}

function spawnBackend(): ChildProcess {
  // Resolve SAGE_DB_PATH and SAGE_USER_DATA_DIR once so both packaged and
  // dev spawn paths share them. Backend prefers these env vars; falls back to:
  //   - Dev (running from repo): <repo>/data/* (project-local so developers
  //     see their existing session history during `npm run electron:dev`).
  //   - Packaged app: <userData>/* (per-user writable location, ALWAYS —
  //     critical for Win installs to C:\Program Files\Sage which is a
  //     system-protected directory and rejects writes from non-admin users).
  // SAGE_DB_PATH / SAGE_USER_DATA_DIR env vars always win (for CI / override).
  //
  // 2026-09-08 (Win7 launch incident): extracted into `./userDataPaths.ts`
  // so the doctor spawn path can use the same resolver. The previous inline
  // logic was duplicated between backend spawn (here) and doctor spawn
  // (in `app.whenReady`), and the doctor copy silently dropped the
  // `app.isPackaged` branch, producing three false-positive CRITICAL
  // doctor checks on Win7.
  const sageDbPath = resolveSageDbPath();
  const sageUserDataDir = resolveSageUserDataDir();

  const plan = resolveBackendLaunchCommand({
    env: process.env,
    resourcesPath: process.resourcesPath,
    platform: process.platform,
    isPackaged: app.isPackaged,
    sageDbPath,
    sageUserDataDir,
    port: BACKEND_PORT,
  });

  if (plan.kind === 'broken-installer') {
    logger.error('main: broken installer — bundled Python missing', {
      reason: plan.reason,
      detail: plan.detail,
    });
    // Mark so the health-timeout branch in app.whenReady() suppresses its
    // own (misleading) "port occupied / conda" dialog 30s later. Without
    // this, the user sees two stacked modal dialogs about the same problem.
    reportedBrokenInstaller = true;
    updateSplashStage('安装包不完整，无法启动后端');
    void reportUpdateStartupFailure('broken-installer').then(async (rolledBack) => {
      if (!rolledBack) await showStartupFailureDialog({ reason: plan.title, detail: plan.detail });
    });
    // Return a no-op stub proc that exits immediately so the rest of the
    // startup flow (health probe → timeout) still works predictably.
    return spawnStubProcess(plan.reason);
  }

  // plan.kind === 'spawn' — happy path
  if (backendProc && backendLifecycle !== 'idle') {
    return backendProc;
  }
  const generation = ++backendGeneration;
  const ownershipToken = randomUUID();
  backendAuthToken = process.env.SAGE_LOCAL_AUTH_TOKEN ?? randomBytes(32).toString('base64url');
  currentBackend = { generation, pid: -1, ownershipToken };
  backendLifecycle = 'starting';
  // Task 0 review round 1, finding #6: tell the renderer the new lifecycle
  // state so BackendStatusBanner can show "starting…" before the first
  // health probe lands.
  // 2026-09-13: 通道名必须带 `sage:event:` 前缀 — preload 的 listen shim
  // 只在 `sage:event:<event>` 上注册 (preload.ts)，裸通道永远到不了渲染端，
  // BackendStatusBanner 的 5 个订阅此前全部收不到事件（横幅失效）。
  mainWindow?.webContents.send('sage:event:backend:starting', { generation });

  // ── Orphan cleanup (Windows only) ──────────────────────────────────────
  // A previous Electron main process may have crashed without running
  // shutdownBackend(), leaving a Python backend still listening on
  // BACKEND_PORT. On Windows (SO_REUSEADDR) both old and new backends
  // would bind the same port, and HTTP requests from the frontend may
  // be routed to the stale process whose DB state is inconsistent —
  // causing 500 errors and a white screen. Kill any such orphan before
  // spawning our own backend. No-op on non-Windows platforms.
  const killResult = killOrphanedBackendOnPort({
    port: BACKEND_PORT,
    platform: process.platform,
    selfPid: process.pid,
  });
  if (killResult.kind === 'killed') {
    logger.info('main: killed orphaned backend process(es) on port', {
      port: BACKEND_PORT,
      pids: killResult.pids,
    });
  }

  const bundledTesseract = resolveBundledTesseract();
  const proc = spawn(plan.command, plan.args, {
    cwd: plan.cwd,
    env: {
      ...process.env,
      ...plan.env,
      ...plan.extraEnv,
      SAGE_BUILD_ID: buildManifest.buildId,
      SAGE_BUILD_COMMIT: buildManifest.commit,
      SAGE_BUILD_BRANCH: buildManifest.branch,
      SAGE_BUILD_VERSION: buildManifest.version,
      SAGE_ELECTRON_VERSION: buildManifest.electronVersion,
      SAGE_PYTHON_VERSION: buildManifest.pythonVersion,
      SAGE_BACKEND_GENERATION: String(generation),
      SAGE_BACKEND_OWNERSHIP_TOKEN: ownershipToken,
      SAGE_LOCAL_AUTH_TOKEN: backendAuthToken,
      // 本地 AI 模型路径解析：
      // 1. SAGE_OCR_MODEL_DIR / SAGE_EMBEDDING_MODEL_DIR — 用户显式覆盖（最高优先）
      // 2. SAGE_BUNDLED_MODELS_DIR — 安装包内置模型目录（打包态）
      // 3. 后端自行推导（userData > repo > 包内默认）
      // 用户如在 userData/models/ 放置了更新版本，后端会优先使用。
      ...(() => {
        const userOcrDir = join(resolveSageModelsDir(), 'rapidocr');
        const bundledModelsDir = app.isPackaged ? join(process.resourcesPath, 'models') : null;
        const bundledOcrDir = bundledModelsDir ? join(bundledModelsDir, 'rapidocr') : null;
        const ocrModelDir = existsSync(userOcrDir)
          ? userOcrDir
          : bundledOcrDir && existsSync(bundledOcrDir)
            ? bundledOcrDir
            : undefined;
        return {
          ...(ocrModelDir ? { SAGE_OCR_MODEL_DIR: ocrModelDir } : {}),
          ...(bundledModelsDir ? { SAGE_BUNDLED_MODELS_DIR: bundledModelsDir } : {}),
        };
      })(),
      // Sage 内置文档目录（sage-guide 专家知识源）。打包态必须显式指向
      // extraResources 里的 docs/；开发态不设，让后端按仓库布局
      // (<repo>/docs) 自行推导，避免与工作区文档漂移。
      ...(app.isPackaged ? { SAGE_DOCS_DIR: join(process.resourcesPath, 'docs') } : {}),
      ...(bundledTesseract ? { SAGE_TESSERACT_PATH: bundledTesseract } : {}),
      ...(agentBrowserHandle
        ? {
            SAGE_EMBEDDED_BROWSER: '1',
            SAGE_EMBEDDED_BROWSER_PORT: String(agentBrowserHandle.port),
            SAGE_EMBEDDED_BROWSER_TOKEN: agentBrowserHandle.token,
          }
        : {}),
    },
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });
  currentBackend = { generation, pid: proc.pid ?? -1, ownershipToken };

  // One incremental UTF-8 decoder per stream, scoped to this child process so
  // any incomplete multi-byte sequence that arrived in the final write before
  // 'exit' is preserved (not silently dropped as U+FFFD).
  const stdoutDecoder = createIncrementalUtf8Decoder();
  const stderrDecoder = createIncrementalUtf8Decoder();

  logger.info('main: backend spawned', {
    reason: plan.reason,
    cmd: plan.cmd,
    args: plan.args,
  });
  // 启动瀑布：spawn 时点（此前只有 window_created/first_paint，无法分离
  // 「界面加载」与「后端就绪」两段耗时）。
  markBootStage('backend_spawned');

  proc.stdout?.on('data', (b) =>
    logger.debug('backend: stdout', { line: stdoutDecoder.push(b).trim() }),
  );
  proc.stderr?.on('data', (b) =>
    logger.error('backend: stderr', { line: stderrDecoder.push(b).trim() }),
  );
  proc.on('exit', (code) => {
    if (!isCurrentGeneration({ generation, pid: proc.pid ?? -1, ownershipToken }, currentBackend)) {
      logger.debug('main: stale backend exit ignored', { generation, pid: proc.pid });
      return;
    }
    logger.info('main: backend exited', { code, generation, pid: proc.pid });
    backendProc = null;
    currentBackend = null;
    backendLifecycle = 'idle';
    // Flush the incremental UTF-8 decoders so any buffered bytes from the
    // child's final write are surfaced to the log; with stream:true TextDecoder
    // would otherwise drop them silently.
    stdoutDecoder.close();
    stderrDecoder.close();
    if (!appIsQuitting) {
      scheduleBackendRestart();
    }
  });
  // Without an 'error' listener, Node treats spawn-time failures (binary
  // exists but is not executable, ACL block, AV lock, ENOEXEC) as uncaught
  // exceptions and crashes the Electron main process — exactly the failure
  // mode PR #130 was meant to fix. PR #130 review flagged this as issue #10.
  proc.on('error', (err) => {
    if (!isCurrentGeneration({ generation, pid: proc.pid ?? -1, ownershipToken }, currentBackend)) {
      logger.debug('main: stale backend spawn error ignored', { generation, pid: proc.pid });
      return;
    }
    logger.error('main: backend spawn error', {
      reason: plan.reason,
      cmd: plan.cmd,
      err: String(err),
    });
    backendProc = null;
    currentBackend = null;
    backendLifecycle = 'idle';
  });
  return proc;
}

/**
 * Stand-in subprocess used when the resolver reports a broken installer.
 *
 * We can't return `null` (caller typed as ChildProcess) and we don't want
 * to leave `backendProc = null` without a process so health polling can run
 * predictably. Spawning `process.execPath` with `--version` is portable
 * and exits within milliseconds — the subsequent `waitForBackend()` will
 * simply time out and the user will see the broken-installer dialog.
 */
function spawnStubProcess(reason: string): ChildProcess {
  const stub = spawn(process.execPath, ['--version'], {
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });
  // Use the same incremental UTF-8 decoder as spawnBackend for consistency.
  const stdoutDecoder = createIncrementalUtf8Decoder();
  const stderrDecoder = createIncrementalUtf8Decoder();
  stub.stdout?.on('data', (b) =>
    logger.debug('main: stub proc stdout', {
      reason,
      line: stdoutDecoder.push(b).trim(),
    }),
  );
  stub.stderr?.on('data', (b) =>
    logger.error('main: stub proc stderr', {
      reason,
      line: stderrDecoder.push(b).trim(),
    }),
  );
  stub.on('exit', (code) => {
    logger.info('main: stub proc exited', { reason, code });
    stdoutDecoder.close();
    stderrDecoder.close();
    backendProc = null;
  });
  // Same rationale as spawnBackend's `'error'` handler above — stub may fail
  // to start (e.g. process.execPath is locked) and we don't want an uncaught
  // exception to bubble out of the Electron main process.
  stub.on('error', (err) => {
    logger.error('main: stub proc error', { reason, err: String(err) });
    backendProc = null;
  });
  return stub;
}

/**
 * PR-B: backend 进程异常退出时,指数退避自动重 spawn,最多 3 次。
 *
 * 退避序列 1s/2s/4s。第 3 次后永久失败,通过 IPC 通知 renderer 显示
 * 「请重启 Sage」横幅。用户在 app quit 触发的 exit 不重试。
 *
 * Race-fix (Task 0 review round 1, finding #4): the respawn timer now AWAITS
 * `shutdownBackend()` (which awaits child exit + port release) before
 * calling `spawnBackend()`. Without this, the new spawn could race the OS
 * releasing the listening socket and hit EADDRINUSE → white screen.
 *
 * Exported so unit tests can drive restart counter + IPC notifications
 * without spawning a real Electron process.
 */
export function scheduleBackendRestart(): void {
  if (appIsQuitting || restartTimer) return;
  if (restartCount >= MAX_RESTART_ATTEMPTS) {
    logger.error('main: backend restart exhausted', { attempts: restartCount });
    backendReadyQueue.rejectAll(new BackendNotReadyError());
    // 后端永久失败：停止就绪轮询并清空快照，避免进度条冻结在 warming。
    stopStartupStatusPolling(true);
    mainWindow?.webContents.send('sage:event:backend:disconnected', { attempt: -1 });
    return;
  }
  restartCount++;
  const delay = Math.min(RESTART_BASE_DELAY_MS * 2 ** (restartCount - 1), RESTART_MAX_DELAY_MS);
  logger.warn('main: scheduling backend restart', {
    attempt: restartCount,
    delayMs: delay,
  });
  mainWindow?.webContents.send('sage:event:backend:disconnected', { attempt: restartCount });
  restartTimer = setTimeout(() => {
    restartTimer = null;
    if (appIsQuitting || backendProc || currentBackend || backendLifecycle !== 'idle') return;
    // AWAIT prior shutdown (no-op if backendProc is null) so the new spawn
    // doesn't collide with a still-releasing listening socket.
    void shutdownBackend().then(() => {
      if (appIsQuitting || backendProc || currentBackend || backendLifecycle !== 'idle') return;
      backendProc = spawnBackend();
      const expectedBackend = currentBackend;
      waitForBackend().then((ready) => {
        if (!isCurrentGeneration(expectedBackend, currentBackend)) return;
        if (ready) {
          restartCount = 0;
          mainWindow?.webContents.send('sage:event:backend:reconnected', {});
          // 重启后的后端是一次新的冷启动：重新开始就绪进度轮询。
          startStartupStatusPolling();
          return;
        }
        // Health check never passed: without this branch the lifecycle stayed
        // 'starting' forever — every IPC request rejected with
        // BackendNotReadyError and the renderer never got a final failure.
        // Kill the unhealthy process; the proc 'exit' handler resets the
        // lifecycle to idle and schedules the next capped restart attempt.
        logger.error('main: backend restart failed health check', {
          attempt: restartCount,
        });
        void shutdownBackend();
      });
    });
  }, delay);
  restartTimer.unref();
}

/**
 * Poll /health until backend responds 200, with timeout.
 * Backend startup usually <2s; cap at 30s to surface real failures fast.
 *
 * Race-fix (Task 0 review round 1, finding #3): after `ownsBackend` matches
 * we MUST recheck the live child/generation/PID/token and verify the port is
 * still bound by the same PID before publishing `ready`. Otherwise, if the
 * backend we just spawned exits between the health-poll and the lifecycle
 * transition, we'd hand a stale `ready` flag to the renderer that points at
 * a dead process.
 */
/**
 * Progressive readiness 轮询（2026-11-16）。
 *
 * 后端 `/health/proof` 通过后，以 1s 间隔拉取 `/health/ready` 并广播
 * `backend:startup-status`，让渲染层展示「正在加载会话与后台服务」的
 * 分层进度。有界：L3（全部模块终态）后再保持 3s 收尾即停；120s 硬上限。
 * 渲染层另有 getBackendStartupStatus() 快照查询，避免事件竞态。
 */
function stopStartupStatusPolling(clearSnapshot = false): void {
  // 自增周期代号：正在 await 的 tick 返回后会发现代号过期并丢弃结果，
  // 不会把上一代后端的快照写回 lastStartupStatus。
  startupStatusEpoch += 1;
  if (startupStatusPollTimer) {
    clearInterval(startupStatusPollTimer);
    startupStatusPollTimer = null;
  }
  if (startupStatusSettleTimer) {
    clearTimeout(startupStatusSettleTimer);
    startupStatusSettleTimer = null;
  }
  if (clearSnapshot) lastStartupStatus = null;
}

function startStartupStatusPolling(): void {
  stopStartupStatusPolling(true);
  const epoch = startupStatusEpoch;
  const deadline = Date.now() + STARTUP_STATUS_POLL_DEADLINE_MS;
  const tick = async () => {
    if (appIsQuitting || Date.now() > deadline) {
      stopStartupStatusPolling();
      return;
    }
    const snapshot = await fetchStartupStatus(BACKEND_READY_STATUS, 1000, {
      'X-Sage-Local-Authorization': `Bearer ${backendAuthToken ?? ''}`,
    });
    // 过期周期（期间发生过 stop/restart）→ 丢弃，避免回写旧后端快照。
    if (epoch !== startupStatusEpoch) return;
    if (!snapshot) return;
    lastStartupStatus = snapshot;
    mainWindow?.webContents.send('sage:event:backend:startup-status', snapshot);
    if (snapshot.phase === 'L3') {
      if (startupStatusSettleTimer === null) {
        // L3 是稳定终态：给 UI 留一拍收尾动画，然后停止轮询。
        startupStatusSettleTimer = setTimeout(() => {
          startupStatusSettleTimer = null;
          stopStartupStatusPolling();
        }, 3000);
      }
    } else if (startupStatusSettleTimer !== null) {
      // 阶段回退（重启后的新后端重新 warmup）→ 取消遗留收尾定时器。
      clearTimeout(startupStatusSettleTimer);
      startupStatusSettleTimer = null;
    }
  };
  startupStatusPollTimer = setInterval(() => {
    void tick();
  }, STARTUP_STATUS_POLL_INTERVAL_MS);
  // 不等第一拍：ready 后立即给渲染层一个初始快照。
  void tick();
}

async function waitForBackend(timeoutMs = BACKEND_HEALTH_TIMEOUT_MS): Promise<boolean> {
  const expectedBackend = currentBackend;
  if (!expectedBackend || backendLifecycle !== 'starting') return false;
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (!isCurrentGeneration(expectedBackend, currentBackend) || appIsQuitting) return false;
    try {
      const health = await new Promise<unknown>((resolve) => {
        const req = http.get(
          BACKEND_HEALTH,
          {
            headers: { 'X-Sage-Backend-Ownership': expectedBackend.ownershipToken },
          },
          (res) => {
            let body = '';
            res.setEncoding('utf8');
            res.on('data', (chunk: string) => {
              body += chunk;
            });
            res.on('end', () => {
              if (res.statusCode !== 200) {
                resolve(null);
                return;
              }
              try {
                resolve(JSON.parse(body) as unknown);
              } catch {
                resolve(null);
              }
            });
            res.resume();
          },
        );
        req.on('error', () => resolve(null));
        req.setTimeout(HTTP_REQUEST_TIMEOUT_MS, () => {
          req.destroy();
          resolve(null);
        });
      });
      if (ownsBackend(health as Partial<BackendHealthEnvelope>, expectedBackend, buildManifest)) {
        // ── Race-fix recheck ─────────────────────────────────────────────
        // 1. Generation/PID/token still match the live supervisor state.
        // 2. The ChildProcess is still alive and not exited.
        // 3. The port is still bound by the same PID (a sibling fresh
        //    backend could have grabbed the port between the HTTP probe
        //    returning 200 and this recheck; the ownershipToken check above
        //    rules that out, but we still want a structural assertion that
        //    the socket we hit belongs to the expected PID).
        if (!isCurrentGeneration(expectedBackend, currentBackend)) return false;
        if (!backendProc || backendProc.exitCode !== null || backendProc.signalCode !== null) {
          return false;
        }
        if (!(await isPortStillBoundByPid(BACKEND_PORT, expectedBackend.pid, 1500))) {
          // lsof / netstat 在冷启动 IO 压力下经常跑不完预算（execFileSync 自带
          // 500ms 超时，而这里原来只给 200ms），误判成「端口没被绑定」。
          // 旧实现直接 return false —— 一次瞬时抖动就把整个 90s 等待变成
          // 「后端健康超时」，再白白触发一轮 auto-retry。
          // ownershipToken 已经证明后端是我们自己的，这里重试即可。
          logger.warn('main: backend port binding recheck inconclusive, retrying');
          await new Promise((resolve) => setTimeout(resolve, 500));
          continue;
        }
        backendLifecycle = 'ready';
        markBootStage('backend_ready');
        startStartupStatusPolling();
        // 冷启动窗口期入队的 IPC 请求现在可以下发了（含自动重启成功后的重连窗口）。
        if (backendReadyQueue.size() > 0) {
          logger.info('main: flushing queued ipc requests', {
            count: backendReadyQueue.size(),
            generation: expectedBackend.generation,
          });
        }
        backendReadyQueue.flush();
        // 用户反馈 syncer 需要 backend 已就绪才能拉取/提交消息；
        // 未配置转发目标时 start() 内部会直接空转不跑。
        getGlobalSyncer()?.start();
        // Task 0 review round 1, finding #6: tell the renderer the backend
        // is ready so BackendStatusBanner can clear the "starting…" state
        // (or never show it, if the spawn-to-ready window was sub-frame).
        mainWindow?.webContents.send('sage:event:backend:ready', {
          generation: expectedBackend.generation,
        });
        return true;
      }
    } catch {
      /* transient connection or malformed health payload */
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return false;
}

/**
 * Verify that `port` on loopback is still bound by `expectedPid` within
 * `timeoutMs`. Returns true if we can confirm the binding still belongs to
 * the expected PID, false if the socket is missing, owned by a different PID,
 * or we couldn't determine within the timeout. Defensive — used by the
 * race-fix recheck in `waitForBackend` to catch the case where the backend
 * we just probed has been swapped out under us.
 *
 * Linux/macOS: parse `lsof -iTCP:<port> -sTCP:LISTEN -F p`.
 * Windows: parse `netstat -ano` filtered to LISTENING rows whose local
 * address ends with `:<port>`.
 */
async function isPortStillBoundByPid(
  port: number,
  expectedPid: number,
  timeoutMs: number,
): Promise<boolean> {
  if (expectedPid <= 0) return false;
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const pids: number[] = [];
    try {
      if (process.platform === 'win32') {
        const { execFileSync } = await import('node:child_process');
        const out = execFileSync('netstat', ['-ano', '-p', 'TCP'], {
          encoding: 'utf8',
          timeout: 500,
        });
        const portSuffix = `:${port}`;
        for (const raw of out.split(/\r?\n/)) {
          const line = raw.trim();
          if (!line.startsWith('TCP')) continue;
          const cols = line.split(/\s+/);
          if (cols.length < 5) continue;
          const localAddr = cols[1] ?? '';
          const state = cols[3] ?? '';
          const pidStr = cols[4] ?? '';
          if (state !== 'LISTENING') continue;
          if (!localAddr.endsWith(portSuffix)) continue;
          const pid = Number.parseInt(pidStr, 10);
          if (Number.isFinite(pid) && pid > 0) pids.push(pid);
        }
      } else {
        const { execFileSync } = await import('node:child_process');
        // `-sTCP:LISTEN` keeps noise low; `-F p` prints machine-parseable PIDs.
        const out = execFileSync('lsof', ['-iTCP:' + String(port), '-sTCP:LISTEN', '-F', 'p'], {
          encoding: 'utf8',
          timeout: 500,
        });
        for (const raw of out.split('\n')) {
          const line = raw.trim();
          if (!line.startsWith('p')) continue;
          const pid = Number.parseInt(line.slice(1), 10);
          if (Number.isFinite(pid) && pid > 0) pids.push(pid);
        }
      }
    } catch {
      /* tool missing, permission denied, or transient — fall through to retry */
    }
    if (pids.length > 0 && pids.includes(expectedPid)) return true;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  return false;
}

/**
 * Forward invoke(cmd, args) to FastAPI backend HTTP endpoint.
 * Command-to-route mapping mirrors the original Tauri command surface.
 *
 * I2: 后端 /chat/stream 拆成 create + attach。create 端点(agent_chat_stream)
 * 直接返回 {streamId: '...'} JSON,无需读 NDJSON 首行。attach 端点由
 * ipcMain.handle('sage:listen') 触发 relayChatStream,GET 拉事件。
 *
 * I1 fix (待清理): 老的 pendingChatArgs TTL 缓存在 I2 后不再需要(后端持有 args,
 * streamId 唯一即可定位)。本 PR 暂时保留该类供 review,下一 PR 删除。
 *
 * `invokeBackend` 本身已抽到 electron/invoke.ts(用 node-fetch 替代全局 fetch,
 * 详见该文件头注)。本文件只保留 IPC handler 注册 + Electron 生命周期。
 */

function isTrustedRendererUrl(url: string): boolean {
  if (isDev) {
    try {
      const current = new URL(url);
      const expected = new URL(VITE_DEV_URL);
      return (
        current.origin === expected.origin &&
        current.pathname.replace(/\/$/, '') === expected.pathname.replace(/\/$/, '')
      );
    } catch {
      return false;
    }
  }
  const indexHtml = join(__dirname, '..', '..', 'dist', 'index.html');
  try {
    const current = new URL(url);
    const expected = new URL(pathToFileURL(indexHtml).toString());
    return (
      current.protocol === 'file:' &&
      current.host === '' &&
      current.username === '' &&
      current.password === '' &&
      current.pathname === expected.pathname &&
      current.search === ''
    );
  } catch {
    return false;
  }
}

function isTrustedRenderer(sender: Electron.WebContents): boolean {
  const senderWindow = BrowserWindow.fromWebContents(sender);
  return senderWindow === mainWindow && isTrustedRendererUrl(sender.getURL());
}

function isDemoProcess(): boolean {
  return process.env.SAGE_DEMO_MODE === '1' || demoModeFromSettings;
}

/**
 * 外链 scheme 白名单: 仅 http/https 交给 OS 打开。
 * 被拦截的导航/弹窗若不校验 scheme, file://、smb:// 或任意自定义协议
 * 都会被递交 OS 处理 —— 渲染层一旦出现恶意链接即成攻击面。
 */
function openExternalSafely(url: string): void {
  if (!/^https?:\/\//i.test(url)) {
    logger.warn('main: blocked non-http(s) openExternal', { url: url.slice(0, 200) });
    return;
  }
  shell.openExternal(url).catch(() => undefined);
}

function ensurePetInitialized(): void {
  // 2026-11-08: 兼容档位 L1+ 关闭桌宠窗口，减少 renderer/子窗口数量，
  // 降低被管控软件拦截的面。
  if (!compatAppFeatures.petWindow) return;
  if (getPetController()) return;
  initPet({
    backendUrl: BACKEND_URL,
    getAuthToken: () => backendAuthToken,
    getMainWindow: () => mainWindow,
    devUrl: VITE_DEV_URL,
    isPackaged: app.isPackaged,
    userDataDir: resolveSageUserDataDir(),
  });
}

/** 2026-11-08: 兼容档位 L3 关闭更新启动健康检查（减少可选网络/子进程）。 */
function runStartupHealthCheckIfEnabled(): void {
  if (!compatAppFeatures.updateCheck) return;
  void updateManager
    ?.onAppStartup(
      () => mainWindow,
      BACKEND_URL,
      () => backendAuthToken,
    )
    .catch((err) => logger.warn('main: startup health check failed', { error: String(err) }));
}

function createMainWindow(): void {
  // Platform-specific titlebar configuration:
  // - macOS: hide traffic light area, custom titlebar from y=28
  // - Windows/Linux: frameless window with custom titlebar
  const isMac = process.platform === 'darwin';
  const titleBarOptions = isMac
    ? { titleBarStyle: 'hidden' as const, trafficLightPosition: { x: 8, y: 8 } }
    : { frame: false };

  const win = new BrowserWindow({
    width: DEFAULT_WINDOW_WIDTH,
    height: DEFAULT_WINDOW_HEIGHT,
    minWidth: MIN_WINDOW_WIDTH,
    minHeight: MIN_WINDOW_HEIGHT,
    title: 'Sage',
    // 2026-09-13: 防白屏 — ready-to-show（首帧绘制完成）后再显示窗口；
    // 个别平台 ready-to-show 不触发时由 3s 兜底计时器放行。窗口显示的
    // 同时关闭启动屏，两者同帧交替，无白屏间隙。
    show: false,
    // __dirname = <asar>/dist-electron/electron/, 往上两层才是 <asar>/,
    // 对齐 electron-builder.yml files 里的 build/icon.ico (顶层).
    // 之前写 __dirname/../build/icon.ico = <asar>/dist-electron/build/icon.ico,
    // 该路径在 asar 里不存在, packaged Win7 上 BrowserWindow 会沉默 fallback
    // 到内置 default icon (无可见错), 但同 bug 在 tray.ts 让 tray 必报
    // "Failed to load image ... \app.asar\dist-electron\build\icon.ico".
    // 修复: 与 tray.ts 的 resolveIconPath() 保持一致, 统一用 __dirname/../..
    icon: join(__dirname, '..', '..', 'build', 'icon.ico'),
    ...titleBarOptions,
    webPreferences: {
      preload: join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      // S2: 旧版 Windows (Win7/8) 或 SAGE_NO_SANDBOX=1 时保持无 sandbox
      // (SUID 限制); 现代平台启用 Chromium sandbox —— preload 仅用
      // contextBridge/ipcRenderer, 满足 sandboxed preload 约束。
      sandbox: !NEEDS_NO_SANDBOX,
      // 2026-11-05: 主窗口隐藏/最小化后不再被 Chromium 节流到 1/min,
      // 否则后台 SSE 事件流、1s tick、重试倒计时全部被拖慢,导致"任务挂
      // 后台后通知延迟/丢失"。仅影响隐藏期间 CPU 占用略升。
      backgroundThrottling: false,
      // 演示模式 (2026-08-27): 同步把演示标志传给 renderer (preload 读 argv
      // 暴露)。首屏请求早于 loadSettings 完成, renderer 的 isDemoMode() 若
      // 只读 settings store 会竞态漏拦截 → 请求打到已跳过的后端报错。
      ...(isDemoProcess() ? { additionalArguments: ['--sage-demo-mode=1'] } : {}),
    },
  });
  setMainWindow(win);
  ensurePetInitialized();

  // 2026-11-05: 窗口重新聚焦 → 清除任务栏注意力信号（闪烁/dock badge）。
  // 2026-11-09: M2 recap 离开检测 —— 计算离开时长，回归时通知渲染端触发自动 recap。
  win.on('blur', () => {
    lastBlurAtMs = Date.now();
    win.webContents.send('sage:event:app-blur', { at: lastBlurAtMs });
  });

  win.on('focus', () => {
    applyTaskbarAttention(
      { count: 0, kind: null },
      { win, setDockBadge: (text) => app.dock?.setBadge(text) },
    );
    const awayMs = lastBlurAtMs != null ? Date.now() - lastBlurAtMs : 0;
    lastBlurAtMs = null;
    if (awayMs > 0) win.webContents.send('sage:event:app-focus', { awayMs });
  });

  // 主窗口关闭时一并回收内置浏览器窗口与桌宠窗口：否则残留的可见/隐藏窗口
  // 会让 window-all-closed 永不触发，进程在无 UI 状态下继续存活（桌宠是
  // 独立 BrowserWindow，只回收 agentBrowser 不够）。
  win.on('closed', () => {
    disposePet();
    if (agentBrowserHandle) {
      void agentBrowserHandle.close();
      agentBrowserHandle = null;
    }
    // 主窗口没了，首帧回调不能继续指向它的闭包（桌宠窗口也会上报 first-paint）。
    onRendererFirstPaint = null;
  });
  markBootStage('window_created');

  // 2026-09-13: ready-to-show（首帧就绪）后再显示主窗口并关闭启动屏，
  // 消除「窗口已出现但页面尚未绘制」的白屏闪烁。
  //
  // 2026-11-09 (startup perf): 原 3s 兜底在 dev 模式下必然先触发（Vite 冷
  // transform 整个模块图，实测 70s+ 才 ready-to-show），窗口提前放行 → 用户
  // 盯着白屏 70s。改为「内容真的出来了」才放行：ready-to-show 或渲染层
  // first-paint 任一满足即显示，兜底放宽到 MAIN_WINDOW_SHOW_FALLBACK_MS。
  // 不用 dom-ready：它早于首帧（实测 2.6s），等于把上面的白屏闪烁又放回来。
  let mainWinShown = false;
  const showMainWindow = (trigger: string) => {
    if (mainWinShown || win.isDestroyed()) return;
    mainWinShown = true;
    logger.info('main: main window shown', { trigger });
    if (!win.isVisible()) {
      win.show();
    }
    closeSplashWindow();
    markBootStage('window_shown');
  };
  const showFallbackTimer = setTimeout(() => {
    logger.warn('main: main window fallback — renderer reported no paint in time');
    showMainWindow('fallback');
  }, MAIN_WINDOW_SHOW_FALLBACK_MS);
  const releaseOnContent = (trigger: string) => () => {
    clearTimeout(showFallbackTimer);
    showMainWindow(trigger);
  };
  win.once('ready-to-show', releaseOnContent('ready-to-show'));
  // 渲染层 React 挂载后两个 rAF 上报首帧 → 一定是「有内容」的信号。
  onRendererFirstPaint = releaseOnContent('renderer-first-paint');

  // Open external links in OS browser, not in-app
  win.webContents.setWindowOpenHandler(({ url }) => {
    openExternalSafely(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (!isTrustedRendererUrl(url)) {
      event.preventDefault();
      openExternalSafely(url);
    }
  });

  // 可编辑控件（输入框 / CodeMirror / xterm）使用系统原生右键菜单；
  // 应用内对象级菜单由渲染层 Radix ContextMenu 负责，互不重复。
  registerEditableContextMenu(win.webContents, { isDev: !app.isPackaged });

  if (isDev) {
    win.loadURL(VITE_DEV_URL).catch(async (e) => {
      logger.error('main: loadURL failed', { url: VITE_DEV_URL, err: e.message });
      closeSplashWindow();
      await showStartupFailureDialog({
        reason: '加载前端开发服务失败',
        detail: `URL: ${VITE_DEV_URL}\n错误: ${e.message}`,
      });
    });
    // 演示模式 (2026-08-27): 录屏时不弹分离式 DevTools, 避免入镜。
    // 需要调试仍可手动 Ctrl+Shift+I 或菜单打开。
    if (!isDemoProcess()) {
      win.webContents.openDevTools({ mode: 'detach' });
    }
    // S3 (P3 安全批次): 渲染层 console 全量转发仅 dev —— 生产转发会把
    // 可能携带会话内容的前端日志写进明文日志文件; dev 有独立 DevTools,
    // 转发仅作为留档补充。
    win.webContents.on('console-message', (_event, level, message, line, sourceId) => {
      const logLevel =
        level === 0 ? 'debug' : level === 1 ? 'info' : level === 2 ? 'warn' : 'error';
      logger[logLevel]('main: frontend console', { level, message, line, sourceId });
    });
  } else {
    // tsconfig.electron.json uses rootDirs: [electron, src], so the compiled
    // main.js lives at dist-electron/electron/main.js (one extra directory level
    // vs the legacy rootDir: electron setup). Go up two levels to reach dist/.
    const indexHtml = join(__dirname, '..', '..', 'dist', 'index.html');
    logger.info('main: loading frontend', { path: indexHtml, __dirname });
    // Diagnostic: read and log the contents of index.html to verify it has the
    // correct script references (not the source /src/main.tsx)
    try {
      const htmlContent = readFileSync(indexHtml, 'utf-8');
      logger.info('main: index.html contents', {
        length: htmlContent.length,
        hasScriptTag: htmlContent.includes('<script'),
        hasSrcMainTsx: htmlContent.includes('/src/main.tsx'),
        snippet: htmlContent.substring(0, 500),
      });
    } catch (e) {
      logger.error('main: failed to read index.html', { error: (e as Error).message });
    }
    loadFileWithRetry(async (p) => {
      try {
        return await win.loadFile(p);
      } catch (err) {
        logger.warn('main: loadFile attempt failed', {
          path: p,
          error: (err as Error).message,
        });
        throw err;
      }
    }, indexHtml).catch(async (e) => {
      logger.error('main: loadFile failed', { path: indexHtml, err: e.message });
      closeSplashWindow();
      await showStartupFailureDialog({
        reason: '加载前端资源失败',
        detail: `路径: ${indexHtml}\n错误: ${e.message}`,
      });
    });
    // Diagnostic: log when page finishes loading (or fails)
    win.webContents.on('did-finish-load', () => {
      updateManager?.getState().then((state) => {
        win.webContents.send('update:state-changed', { type: 'state', state });
      });
      logger.info('main: frontend did-finish-load', { url: win.webContents.getURL() });
      // S3 (P3 安全批次): 白屏诊断探针收敛 —— innerHTML/scripts/title 会把
      // 用户会话内容写进明文日志。生产只留无内容的挂载信号 (hasRoot /
      // 元素数 / electronAPI 存在性); 全量探针已移入 dev 分支。
      win.webContents
        .executeJavaScript(
          `
          (function() {
            const root = document.getElementById('root');
            return {
              hasRoot: !!root,
              rootChildren: root?.children.length || 0,
              allElements: document.querySelectorAll('*').length,
              hasElectronAPI: typeof window.electronAPI !== 'undefined',
            };
          })()
        `,
        )
        .then((result) => {
          logger.info('main: frontend root check', result);
        })
        .catch((e) => {
          logger.error('main: failed to check root', { error: e.message });
        });
    });
    win.webContents.on('did-fail-load', (_event, errorCode, errorDescription) => {
      logger.error('main: frontend did-fail-load', { errorCode, errorDescription });
    });
    // Diagnostic: capture page crashes (using non-deprecated render-process-gone)
    win.webContents.on('render-process-gone', (_event, details) => {
      // 正常退出流程中 renderer 被销毁也会触发 gone，不应算崩溃。
      if (appIsQuitting) return;
      // 崩溃原因必须内联到 message 字符串里 —— electron-log 的 text formatter
      // 在 CI 默认丢弃 object payload, 只剩 message 就看不到 reason/exitCode,
      // 而这正是定位 renderer 终止原因的唯一线索。
      logger.error(
        `main: frontend render-process-gone [${details.reason}] exitCode=${details.exitCode}`,
      );
      // 2026-11-08: 结构化崩溃 journal + 异常退出标记 + 原生恢复对话框。
      try {
        appendCrashEvent(
          CRASH_JOURNAL_FILE,
          buildCrashEvent(details, {
            bootId: BOOT_ID,
            appVersion: app.getVersion(),
            electron: process.versions.electron ?? 'unknown',
            safeModeLevel: compatProfile.level,
            nowIso: new Date().toISOString(),
            windowAgeMs: Math.max(0, Date.now() - runState.startedAtMs),
            url: win.isDestroyed() ? undefined : win.webContents.getURL(),
          }),
        );
      } catch (err) {
        logger.warn('main: append crash journal failed', { err: String(err) });
      }
      runState = markEnded(
        runState,
        'unclean',
        `render-process-gone:${details.reason}`,
        new Date().toISOString(),
      );
      persistRunState();
      void handleRendererRecovery(`render-process-gone:${details.reason}`);
    });
    win.webContents.on('unresponsive', () => {
      logger.error('main: frontend unresponsive');
    });
  }

  // E-2 (round5 批次 E): 开启"关闭即隐藏到托盘"时拦截关闭——隐藏窗口,
  // 托盘图标/Alt+Shift+S 可恢复; 真正退出走托盘菜单"退出"(appIsQuitting)。
  win.on('close', (event) => {
    if (closeToTrayEnabled && !appIsQuitting) {
      event.preventDefault();
      win.hide();
    }
  });

  win.on('closed', () => {
    setMainWindow(null);
    // Clean up pet windows to allow window-all-closed to fire properly.
    // Without this, pet windows (focusable:false, skipTaskbar:true) block
    // the event and prevent the app from exiting in dev mode.
    disposePet();
  });
}

/**
 * Startup doctor check — deliberately runs AFTER the backend is up.
 *
 * The doctor spawns `python -m backend.cli.doctor --json`, which itself spawns
 * another `python -c "import backend.main"` probe: two full Python cold starts
 * (~28s each here, of which ~12s is filesystem I/O wait). Running it inline
 * before the window blocked the entire launch for the full 20s timeout cap and
 * still produced `status: "timeout"` with no usable result.
 *
 * It is a diagnostic, not a launch gate: the summary only ever reaches the
 * NDJSON log and DOCTOR_LAST_FILE, and a `critical` status merely logs a
 * warning. Deferring it until the backend is up preserves that behaviour while
 * taking it off the critical path — and running it afterwards avoids two
 * Python processes competing for the same cold page cache.
 */
async function runStartupDoctorCheck(): Promise<void> {
  if (process.env.SAGE_DOCTOR_ON_START === 'false') return;
  try {
    // 2026-08-26: use `resolveDoctorLaunchCommand` so the doctor
    // subprocess runs under the EXACT same argv/env the supervisor will
    // use for the backend — replacing `backend.main` with
    // `backend.cli.doctor --json` in the same chain. Without this, dev-conda
    // produced `conda -m backend.cli.doctor --json` (conda has no `-m`
    // subcommand), and packaged supervisors had their PYTHONPATH
    // clobbered by `doctor.ts`'s `PYTHONPATH: packageRoot` default.
    const supervisorPlan = resolveBackendLaunchCommand({
      env: process.env,
      resourcesPath: process.resourcesPath,
      platform: process.platform,
      isPackaged: app.isPackaged,
      // 2026-09-08 (Win7 launch incident): go through the shared helper so
      // the doctor subprocess targets `<userData>` on packaged Win installs
      // (where cwd resolves to `C:\Program Files\Sage` — read-only for
      // non-admins) instead of the install dir. See electron/userDataPaths.ts.
      sageDbPath: resolveSageDbPath(),
      sageUserDataDir: resolveSageUserDataDir(),
      port: BACKEND_PORT,
    });
    const doctorPlan =
      supervisorPlan.kind === 'spawn'
        ? resolveDoctorLaunchCommand({
            env: process.env,
            resourcesPath: process.resourcesPath,
            platform: process.platform,
            isPackaged: app.isPackaged,
            // 2026-09-08: same helper as supervisor — packaged Win7
            // doctor must probe %APPDATA%\Sage, not cwd/data.
            sageDbPath: resolveSageDbPath(),
            sageUserDataDir: resolveSageUserDataDir(),
            port: BACKEND_PORT,
          })
        : undefined;

    // Thread the supervisor's launcher context (command / cwd / env)
    // into the doctor subprocess so `backend.cli.doctor._resolve_backend_context`
    // can probe the same plan. `resolveDoctorLaunchCommand` already merged
    // plan.env + plan.extraEnv into doctorPlan.env, so we only need to add
    // the SAGE_BACKEND_* JSON-encoded context keys on top.
    let doctorSummary: Awaited<ReturnType<typeof runDoctorCheck>>;
    if (doctorPlan) {
      const supervisorArgv = [
        supervisorPlan.kind === 'spawn' ? supervisorPlan.command : '',
        ...(supervisorPlan.kind === 'spawn' ? (supervisorPlan.args ?? []) : []),
      ];
      const supervisorEnv: Record<string, string> = {};
      if (supervisorPlan.kind === 'spawn') {
        for (const [k, v] of Object.entries({
          ...supervisorPlan.env,
          ...supervisorPlan.extraEnv,
        })) {
          if (typeof v === 'string') supervisorEnv[k] = v;
        }
      }
      const doctorEnv: NodeJS.ProcessEnv = {
        ...doctorPlan.env,
        SAGE_BACKEND_CMD: JSON.stringify(supervisorArgv),
        SAGE_BACKEND_CWD: supervisorPlan.kind === 'spawn' ? supervisorPlan.cwd : process.cwd(),
        SAGE_BACKEND_ENV: JSON.stringify(supervisorEnv),
        // alpha17 (2026-09-09): 标记 packaged 模式让 doctor 跳过
        // conda_env / runtime_env 等仅对 dev 模式有意义的检查 — 这两项
        // 在 packaged Win7 上 PATH 扫描看不到 bundled python, 会误报
        // CRITICAL。详见 backend/cli/checks/{conda_env,runtime_env}.py。
        // 仅 packaged 注入, dev 模式保持原路径扫描语义 (用户报告 conda
        // 激活问题时仍能正常诊断)。
        ...(app.isPackaged ? { SAGE_IS_PACKAGED: '1' } : {}),
      };
      doctorSummary = await runDoctorCheck({
        pythonBin: doctorPlan.command,
        args: doctorPlan.args,
        cwd: doctorPlan.cwd,
        env: doctorEnv,
        packageRoot: app.isPackaged ? process.resourcesPath : process.cwd(),
      });
    } else {
      // broken-installer (no bundled Python / unsupported platform) —
      // fall back to bare `python` so doctor still runs in CI.
      doctorSummary = await runDoctorCheck(process.env.SAGE_PYTHON ?? 'python', process.cwd());
    }
    logger.info('main: doctor check complete', doctorSummary);
    // 2026-11-08: 稳定落盘最近一次 doctor 报告，供救援工具/支持人员读取。
    try {
      mkdirSync(DIAG_DIR, { recursive: true });
      writeFileSync(
        DOCTOR_LAST_FILE,
        JSON.stringify({ generatedAt: new Date().toISOString(), ...doctorSummary }, null, 2),
        'utf-8',
      );
    } catch (err) {
      logger.warn('main: write doctor-last failed', { err: String(err) });
    }
    if (doctorSummary.status === 'critical') {
      logger.warn('main: doctor reported CRITICAL — user may see degraded experience', {
        summary: doctorSummary.summary,
      });
    }
  } catch (err) {
    logger.warn('main: doctor check threw', { error: String(err) });
  }
}

let startupDoctorCheckStarted = false;
/** Fire the startup doctor check at most once per process. */
function kickStartupDoctorCheck(): void {
  if (startupDoctorCheckStarted) return;
  startupDoctorCheckStarted = true;
  void runStartupDoctorCheck();
}

// Workspace MCP Server (M4): tunnel + emergency-stop hotkey.
// See docs/plans/2026-09-26-workspace-mcp-m4-ui.md
const REMOTE_MCP_HOTKEY = 'Control+Alt+Escape';
let remoteMcp: RemoteMcpController | null = null;

async function registerIpcHandlers(): Promise<void> {
  // 开发期右键「检查元素」：渲染层自绘菜单无法交给 Chromium 默认处理，
  // 经此 IPC 让主进程按坐标 inspect；仅非打包环境 + 可信渲染器可用。
  ipcMain.on('sage:devtools:inspect', (evt, payload: { x?: unknown; y?: unknown }) => {
    if (app.isPackaged || !isTrustedRenderer(evt.sender)) return;
    const x = Number(payload?.x);
    const y = Number(payload?.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    evt.sender.inspectElement(Math.round(x), Math.round(y));
  });

  ipcMain.handle(
    'sage:invoke',
    async (evt, payload: { cmd: string; args?: Record<string, unknown> }) => {
      if (!isTrustedRenderer(evt.sender)) {
        throw new Error('未授权的窗口请求');
      }
      if (payload.cmd === 'browser_panel') {
        // 面板只依赖 Electron 自身与共享分区，不经过后端/演示模式门禁。
        return handleBrowserPanelCommand(evt.sender, payload.args ?? {});
      }
      if (payload.cmd === 'agent_browser_focus') {
        // 聚焦 agent 可见浏览器窗口：纯 Electron 侧 best-effort，不依赖后端，
        // 也不受演示模式门禁影响（同 browser_panel）。桥未初始化或无可见窗口
        // 时返回 {ok:false}，由前端提示无头模式说明。
        const session = String(payload.args?.session ?? '');
        return { ok: agentBrowserHandle ? agentBrowserHandle.focus(session) : false };
      }
      if (isDemoProcess()) {
        throw new Error('演示模式不支持该后端操作');
      }
      // fire-and-forget the relay and return { streamId } immediately so
      // the renderer can subscribe + unlisten via the existing IPC
      // channels without waiting for the backend to complete.
      // Streaming commands also get the readiness gate — the relay opens
      // an HTTP fetch to the backend, so it's pointless to start one
      // before lifecycle === 'ready'.
      // Task 0 review round 1, finding #6: gate ALL initial invokes on
      // backend readiness. Without this, the renderer hits ECONNREFUSED
      // on cold start (backend takes ~2s to come up after Electron whenReady)
      // and the BackendStatusBanner shows "reconnecting" while the user is
      // staring at a half-loaded UI.
      // PR #2976 regression: the window now shows before the backend is
      // ready, so blocking here dropped the renderer's one-shot startup
      // invokes (loadSessions / workspace bind) with no retry path. Queue
      // them instead; waitForBackend() flushes once lifecycle === 'ready'.
      const run = async () => {
        if (payload.cmd === 'wiki_chat_stream') {
          return startWikiChatStream(evt.sender, payload.args ?? {}, BACKEND_URL);
        }
        if (payload.cmd === 'wiki_chat_cancel') {
          return cancelWikiChatStream(payload.args ?? {});
        }
        if (payload.cmd === 'wiki_ingest_stream') {
          return startWikiIngestStream(evt.sender, payload.args ?? {}, BACKEND_URL);
        }
        try {
          const result = await invokeBackend(
            payload.cmd,
            payload.args ?? {},
            BACKEND_URL,
            backendAuthToken ?? undefined,
          );
          if (payload.cmd === 'agent_chat_stream' && result && typeof result === 'object') {
            const streamId = (result as { streamId?: unknown }).streamId;
            const args = payload.args ?? {};
            const sessionId = typeof args.sessionId === 'string' ? args.sessionId : null;
            const rawMax = Number(args.maxContext);
            const contextMax = Number.isFinite(rawMax) && rawMax > 0 ? rawMax : null;
            if (typeof streamId === 'string') {
              getPetController()?.trackStream(streamId, sessionId, contextMax);
            }
          }
          return result;
        } catch (e) {
          const msg = e instanceof Error ? e.message : String(e);
          logger.error('ipc: invoke failed', { cmd: payload.cmd, err: msg });
          throw new Error(msg);
        }
      };
      if (backendLifecycle !== 'ready') {
        // 'stopping' 也入队：它只出现在「自动重启前的优雅关闭」与「应用退出/重载」
        // 两类路径中——前者随后必然回 ready，后者由退出路径 rejectAll 兜底。
        if (appIsQuitting || isBackendTerminallyFailed()) {
          logger.warn('ipc: invoke blocked — backend not ready', {
            cmd: payload.cmd,
            lifecycle: backendLifecycle,
          });
          throw new BackendNotReadyError();
        }
        logger.info('ipc: invoke queued until backend ready', {
          cmd: payload.cmd,
          lifecycle: backendLifecycle,
        });
        return backendReadyQueue.enqueue(run, `invoke:${payload.cmd}`);
      }
      return run();
    },
  );

  ipcMain.handle(
    'sage:backend-request',
    async (
      evt,
      request: {
        method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
        path: string;
        headers?: Record<string, string>;
        body?: unknown;
        timeoutMs?: number;
        responseType?: 'json' | 'arraybuffer' | 'text';
      },
    ) => {
      if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
      if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
      // 校验先于入队：非法请求立即失败，不占用就绪队列。
      if (!request || typeof request.path !== 'string') {
        throw new Error('无效的后端请求路径');
      }
      let backendPath: string;
      try {
        const parsed = new URL(request.path, BACKEND_URL);
        const backendOrigin = new URL(BACKEND_URL);
        const isLoopbackBackendOrigin =
          (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost') &&
          parsed.port === backendOrigin.port;
        if (
          (!isLoopbackBackendOrigin && parsed.origin !== BACKEND_URL) ||
          !parsed.pathname.startsWith('/api/v1/')
        ) {
          throw new Error('outside backend API');
        }
        backendPath = `${parsed.pathname}${parsed.search}`;
      } catch {
        throw new Error('无效的后端请求路径');
      }
      const run = async () => {
        // Headers 在真正执行时构造：排队期间后端可能重启并换掉 generation
        // 的 capability token，这里读到的始终是 flush 时刻的有效 token。
        const headers: Record<string, string> = {
          ...(request.headers ?? {}),
          'X-Sage-Local-Authorization': `Bearer ${backendAuthToken ?? ''}`,
          // 明确声明 JSON，避免 Node fetch 默认 text/plain 导致 FastAPI 无法解析 body、
          // Pydantic 以 model_attributes_type 掩盖真正的字段验证错误。
          ...(request.body !== undefined && { 'Content-Type': 'application/json' }),
        };
        const controller = new AbortController();
        const timeoutMs =
          typeof request.timeoutMs === 'number' && Number.isFinite(request.timeoutMs)
            ? Math.min(Math.max(request.timeoutMs, 1), 60_000)
            : undefined;
        const timeout =
          timeoutMs === undefined ? undefined : setTimeout(() => controller.abort(), timeoutMs);
        try {
          const response = await fetch(`${BACKEND_URL}${backendPath}`, {
            method: request.method ?? 'GET',
            headers,
            body: request.body === undefined ? undefined : JSON.stringify(request.body),
            signal: controller.signal,
          });
          if (!response.ok) {
            const text = await response.text().catch(() => '');
            throw new Error(`Backend request failed: ${response.status} ${text}`);
          }
          // 204 No Content: FastAPI 对纯副作用端点（如 POST /idle/activity）按
          // 规范返回 204，body 为空。直接返回 null 避免 response.json() 解析空字符串。
          if (response.status === 204) {
            return null;
          }
          // Support binary responses (e.g., media files) via responseType: 'arraybuffer'
          if (request.responseType === 'arraybuffer') {
            return response.arrayBuffer();
          }
          // 2026-09-19 P5: NDJSON 等文本端点（arena 任务事件回放）经 relay 原样返回
          if (request.responseType === 'text') {
            return response.text();
          }
          return response.json();
        } finally {
          if (timeout !== undefined) clearTimeout(timeout);
        }
      };
      // Raw requests share the same readiness policy as sage:invoke — queue
      // during the cold-start / reconnect window instead of failing one-shot
      // callers (PR #2976 made the window visible before the backend).
      if (backendLifecycle !== 'ready') {
        if (appIsQuitting || isBackendTerminallyFailed()) {
          logger.warn('ipc: backend-request blocked — backend not ready', {
            lifecycle: backendLifecycle,
          });
          throw new BackendNotReadyError();
        }
        logger.info('ipc: backend-request queued until backend ready', {
          method: request.method ?? 'GET',
          path: backendPath,
          lifecycle: backendLifecycle,
        });
        return backendReadyQueue.enqueue(run, `request:${request.method ?? 'GET'} ${backendPath}`);
      }
      return run();
    },
  );

  // listen(event) → subscribe to backend event stream, forward each event
  // payload to renderer via webContents.send('sage:event:${event}', payload).
  //
  // Phase 2 implementation: handles dynamic chat-stream-{streamId} events by
  // opening a streaming fetch to backend /chat/stream/{streamId} endpoint
  // and parsing NDJSON lines. Each line → webContents.send. Subscriptions
  // are tracked in eventSubscriptions Map; unlisten() aborts the fetch.
  const eventSubscriptions = new Map<string, AbortController>();

  ipcMain.handle(
    'sage:listen',
    async (evt, payload: { event: string }): Promise<{ ok: true; event: string }> => {
      if (!isTrustedRenderer(evt.sender)) {
        throw new Error('未授权的窗口请求');
      }
      if (isDemoProcess()) {
        throw new Error('演示模式不支持该后端操作');
      }
      const { event } = payload;
      const senderWebContents = evt.sender;
      logger.debug('ipc: listen subscribe', { event });

      // If already subscribed (e.g., React StrictMode double-mount), return early.
      if (eventSubscriptions.has(event)) {
        return { ok: true, event };
      }

      // chat-stream-{streamId} dynamic events: relay backend NDJSON
      const chatStreamMatch = event.match(/^chat-stream-(.+)$/);
      if (chatStreamMatch) {
        const streamId = chatStreamMatch[1];
        getPetController()?.trackStream(streamId, null);
        const abort = new AbortController();
        eventSubscriptions.set(event, abort);
        // I2: 直接用 streamId attach 到后端已有流 — 不再需要 pendingChatArgs
        // 缓存 args(后端持有,前端只关心 streamId)
        relayChatStream(
          senderWebContents,
          event,
          streamId,
          BACKEND_URL,
          abort.signal,
          backendAuthToken ?? undefined,
        ).catch((e) => {
          if (e instanceof Error && e.name !== 'AbortError') {
            logger.error('ipc: relay error', { event, err: e.message });
          }
        });
        return { ok: true, event };
      }

      // shell-stream-{shellId}: 后台 shell 输出流（Phase 3）
      const shellStreamMatch = event.match(/^shell-stream-(.+)$/);
      if (shellStreamMatch) {
        const shellId = shellStreamMatch[1];
        const abort = new AbortController();
        eventSubscriptions.set(event, abort);
        relayShellStream(
          senderWebContents,
          event,
          shellId,
          BACKEND_URL,
          abort.signal,
          backendAuthToken ?? undefined,
        ).catch((e) => {
          if (e instanceof Error && e.name !== 'AbortError') {
            logger.error('ipc: shell stream relay error', { event, err: e.message });
          }
        });
        return { ok: true, event };
      }

      // design-progress-{projectId}: 设计生成阶段 SSE 流
      const designProgressMatch = event.match(/^design-progress-(.+)$/);
      if (designProgressMatch) {
        const projectId = designProgressMatch[1];
        const abort = new AbortController();
        eventSubscriptions.set(event, abort);
        relaySseToEvent(
          senderWebContents,
          event,
          `${BACKEND_URL}/api/v1/design/projects/${encodeURIComponent(projectId)}/progress/stream`,
          abort.signal,
          backendAuthToken ?? undefined,
        ).catch((e) => {
          if (e instanceof Error && e.name !== 'AbortError') {
            logger.error('ipc: design progress relay error', {
              event,
              err: e.message,
            });
          }
        });
        return { ok: true, event };
      }

      // orch-events-{runId}-{afterSeq} dynamic events: relay orchestration run events
      // Format: orch-events-{runId} or orch-events-{runId}-seq-{afterSeq}
      const orchEventsMatch = parseOrchEventName(event);
      if (orchEventsMatch) {
        const runId = orchEventsMatch.runId;
        const afterSeq = orchEventsMatch.afterSeq;
        const abort = new AbortController();
        eventSubscriptions.set(event, abort);
        relayOrchEventsStream(
          senderWebContents,
          event,
          runId,
          afterSeq,
          BACKEND_URL,
          abort.signal,
          backendAuthToken ?? undefined,
        ).catch((e) => {
          if (e instanceof Error && e.name !== 'AbortError') {
            logger.error('ipc: orch relay error', { event, err: e.message });
            // 2026-09 修复: relay 失败必须通知渲染端, 否则编排订阅永久卡
            // connecting(渲染端监听 {event}-error 通道终结生成器)。
            if (!senderWebContents.isDestroyed()) {
              senderWebContents.send(`sage:event:${event}-error`, {
                message: e.message,
              });
            }
          }
        });
        return { ok: true, event };
      }

      // 技能变更通知 (gap #6b): renderer 订阅后由 backend NDJSON 推送,
      // 前端收到事件后重新拉 skillsApi.list() 刷新 slash 菜单。
      if (event === 'skills:notify') {
        const abort = new AbortController();
        eventSubscriptions.set(event, abort);
        relaySkillNotifications(
          senderWebContents,
          event,
          BACKEND_URL,
          abort.signal,
          backendAuthToken ?? undefined,
        ).catch((e) => {
          if (e instanceof Error && e.name !== 'AbortError') {
            logger.error('ipc: skill notify relay error', { err: e.message });
          }
        });
        return { ok: true, event };
      }

      // S8: 主进程自主产生的事件（OS 通知点击回发）。无需后端 relay,
      // renderer 侧 listen() 注册的 ipcRenderer.on 直接收 webContents.send。
      // 反馈入口（Phase 1.11 帮助菜单）同理。
      if (
        event === 'session-notify-click' ||
        event === 'open-feedback' ||
        event === 'open-settings'
      ) {
        return { ok: true, event };
      }

      // Unknown event: log + no-op (frontend listen() Promise still resolves)
      logger.warn('ipc: unknown event', { event });
      return { ok: true, event };
    },
  );

  ipcMain.handle(
    'sage:unlisten',
    async (evt, payload: { event: string; streamId?: string }): Promise<{ ok: true }> => {
      if (!isTrustedRenderer(evt.sender)) {
        throw new Error('未授权的窗口请求');
      }
      if (isDemoProcess()) {
        throw new Error('演示模式不支持该后端操作');
      }
      const { event, streamId } = payload;
      // Streaming commands: abort the in-flight fetch so the backend
      // stops producing NDJSON. The relay's finally{} block will
      // streamControllers.delete on its own; we delete eagerly here so a
      // re-subscribe with the same id (e.g. after React StrictMode
      // double-mount) gets a fresh controller.
      if (streamId) {
        const controller = streamControllers.get(streamId);
        if (controller) {
          controller.abort();
          streamControllers.delete(streamId);
          logger.debug('ipc: unlisten aborted stream', { streamId });
        }
      }
      const abort = eventSubscriptions.get(event);
      if (abort) {
        abort.abort();
        eventSubscriptions.delete(event);
        logger.debug('ipc: unlisten aborted', { event });
      }
      return { ok: true };
    },
  );

  // ─── Phase 5: Window controls IPC handlers ─────────────────────────────
  // These handlers back the custom titlebar buttons (minimize/maximize/close)
  // and page capture for feedback screenshots.

  // Demo mode toggle (2026-08-27): renderer 在 Settings → 通用 改 demoMode
  // 后调用此 IPC 写盘. 主进程下次启动时 readDemoMode() 读取生效.
  // 注意: 当前会话不会立即跳过后端 (已经决定 spawn). 用户需重启应用.
  // E-2 (round5 批次 E): 关闭即隐藏到托盘偏好读写（JSON 文件,主进程持有）
  ipcMain.handle('sage:close-to-tray:get', () => {
    return { enabled: closeToTrayEnabled };
  });

  // 启动竞态修复：backend:starting 事件通常在 renderer 订阅之前发出，
  // 冷启动时横幅会丢失。提供 lifecycle 快照查询，与事件订阅互补。
  ipcMain.handle('sage:backend-lifecycle', (evt) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    return {
      lifecycle: backendLifecycle,
      generation: currentBackend?.generation ?? null,
    };
  });

  // Progressive readiness：最近一次 /health/ready 快照（事件竞态兜底）。
  ipcMain.handle('sage:backend-startup-status', (evt) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    return lastStartupStatus;
  });

  // 渲染层业务阶段埋点 → last-run.json 启动瀑布（白名单防注入）。
  const BOOT_STAGE_ALLOWLIST = new Set(['sessions_loaded', 'messages_loaded', 'settings_loaded']);
  ipcMain.on('sage:boot:stage', (evt, stage: unknown) => {
    if (!isTrustedRenderer(evt.sender)) return;
    if (typeof stage !== 'string' || !BOOT_STAGE_ALLOWLIST.has(stage)) return;
    markBootStage(stage);
  });

  ipcMain.handle('sage:close-to-tray:set', (evt, payload: { enabled: boolean }) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    closeToTrayEnabled = payload.enabled === true;
    try {
      writeCloseToTray(
        getCloseToTrayPath(app.isPackaged, app.getPath('userData'), process.cwd()),
        closeToTrayEnabled,
      );
    } catch (err) {
      logger.warn('main: 写入 close-to-tray 偏好失败:', err);
    }
    return { ok: true, enabled: closeToTrayEnabled };
  });

  // 2026-11-05: 通知偏好读写（设置页 → 主进程）。与 close-to-tray 同模式：
  // 状态由主进程持有并落 JSON，renderer 只做 UI。
  ipcMain.handle('sage:notification-prefs:get', () => ({ ...notificationPrefs }));

  ipcMain.handle(
    'sage:notification-prefs:set',
    (evt, payload: Partial<NotificationPrefs> | undefined) => {
      if (!isTrustedRenderer(evt.sender)) {
        throw new Error('未授权的窗口请求');
      }
      notificationPrefs = {
        enabled: payload?.enabled !== false,
        backgroundTasks: payload?.backgroundTasks !== false,
        offPeakTasks: payload?.offPeakTasks !== false,
        quietHoursEnabled: payload?.quietHoursEnabled === true,
        webhookUrl: typeof payload?.webhookUrl === 'string' ? payload.webhookUrl.trim() : '',
        slackWebhookUrl:
          typeof payload?.slackWebhookUrl === 'string' ? payload.slackWebhookUrl.trim() : '',
        webhookSecret:
          typeof payload?.webhookSecret === 'string' ? payload.webhookSecret.trim() : '',
      };
      try {
        writeNotificationPrefs(
          getNotificationPrefsPath(app.isPackaged, app.getPath('userData'), process.cwd()),
          notificationPrefs,
        );
      } catch (err) {
        logger.warn('main: 写入通知偏好失败:', err);
      }
      return { ok: true, ...notificationPrefs };
    },
  );

  ipcMain.handle('sage:demo-mode:set', (evt, payload: { demoMode: boolean }) => {
    if (!isTrustedRenderer(evt.sender)) {
      return { ok: false, error: '未授权的窗口请求' };
    }
    let tempFile: string | undefined;
    try {
      const file = getDemoModePath();
      tempFile = `${file}.${randomUUID()}.tmp`;
      mkdirSync(dirname(file), { recursive: true });
      if (existsSync(file) && lstatSync(file).isSymbolicLink()) {
        throw new Error('演示模式设置文件类型无效');
      }
      const noFollow = (fsConstants as { O_NOFOLLOW?: number }).O_NOFOLLOW ?? 0;
      const fd = openSync(
        tempFile,
        fsConstants.O_CREAT | fsConstants.O_EXCL | fsConstants.O_WRONLY | noFollow,
        0o600,
      );
      try {
        const content = JSON.stringify({ demoMode: payload?.demoMode === true }, null, 2);
        writeSync(fd, content, undefined, 'utf8');
      } finally {
        closeSync(fd);
      }
      renameSync(tempFile, file);
      logger.info('main: demo mode persisted', { demoMode: payload?.demoMode === true });
      return { ok: true };
    } catch (err) {
      if (tempFile) {
        try {
          unlinkSync(tempFile);
        } catch {
          // Ignore cleanup failure; the original error is returned below.
        }
      }
      logger.error('main: failed to persist demo mode', { error: String(err) });
      return { ok: false, error: '无法保存演示模式设置' };
    }
  });

  // 日志时区 (2026-09-17): renderer 在 Settings → 通用 改 logTimezone 后调用此 IPC.
  // 立即应用到 Electron logger, 同时写盘供下次启动读取. Python 后端通过 env 变量接收.
  ipcMain.handle('sage:log-timezone:get', (evt) => {
    if (!isTrustedRenderer(evt.sender)) {
      return { logTimezone: 'local' };
    }
    return { logTimezone: logTimezoneFromSettings };
  });

  ipcMain.handle('sage:log-timezone:set', (evt, payload: { logTimezone: string }) => {
    if (!isTrustedRenderer(evt.sender)) {
      return { ok: false, error: '未授权的窗口请求' };
    }
    const tz = typeof payload?.logTimezone === 'string' ? payload.logTimezone : 'local';
    try {
      setLogTimezone(tz);
      process.env.SAGE_LOG_TIMEZONE = tz;
      writeLogTimezone(tz);
      logTimezoneFromSettings = tz;
      logger.info('main: log timezone updated', { logTimezone: tz });
      return { ok: true };
    } catch (err) {
      logger.error('main: failed to persist log timezone', { error: String(err) });
      return { ok: false, error: '无法保存日志时区设置' };
    }
  });

  // Help system IPC handlers (2026-09-13)
  ipcMain.handle('sage:help:read-user-manual', (evt, filename: string) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    // 2026-09 修复: filename 此前未校验, `..\\..\\..` 可穿越读任意文件。
    // 只允许白名单扩展名的裸文件名, 且 resolve 后必须落在手册目录内。
    const SAFE_MANUAL_EXT = /\.(html?|md)$/i;
    const base = basename(String(filename));
    if (!base || base !== String(filename) || !SAFE_MANUAL_EXT.test(base)) {
      throw new Error('非法的文档文件名');
    }
    const manualDir = join(__dirname, '..', 'docs', 'user-manual');
    const filePath = join(manualDir, base);
    if (!filePath.startsWith(manualDir + sep)) {
      throw new Error('非法的文档路径');
    }
    try {
      return readFileSync(filePath, 'utf-8');
    } catch (err) {
      logger.error('main: failed to read user manual', { filename, error: String(err) });
      throw new Error(`无法读取帮助文档: ${filename}`);
    }
  });

  ipcMain.handle('sage:help:prefetch', () => {
    // Prefetch is a no-op for now; could implement caching in the future
    return Promise.resolve();
  });

  ipcMain.handle('sage:changelog:read', (evt) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    try {
      return readLocalChangelogFile();
    } catch (err) {
      logger.error('main: failed to read CHANGELOG', { error: String(err) });
      throw new Error(`无法读取更新日志: ${err instanceof Error ? err.message : String(err)}`);
    }
  });

  // 2026-12-22: 从公开仓库拉取最新 CHANGELOG（6h 缓存 + ETag；失败降级到
  // 过期缓存 / 打包内本地文件，降级语义见 remoteChangelog.ts）。
  // payload.force=true（手动刷新）跳过 TTL 短路强制走一次网络请求。
  ipcMain.handle('sage:changelog:read-remote', async (evt, payload?: unknown) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    const force =
      typeof payload === 'object' &&
      payload !== null &&
      (payload as { force?: unknown }).force === true;
    return getChangelogService().getChangelog({ force });
  });

  ipcMain.handle('sage:changelog:read-release-notes', (evt, version: string) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    try {
      const isPackaged = app.isPackaged;
      const baseDir = isPackaged
        ? join(process.resourcesPath, 'release-notes')
        : join(__dirname, '..', '..', 'release-notes');
      const filePath = join(baseDir, releaseNotesFileName(version));
      if (!existsSync(filePath)) {
        return null;
      }
      return readFileSync(filePath, 'utf-8');
    } catch (err) {
      logger.warn('main: failed to read release-notes', { version, error: String(err) });
      return null;
    }
  });

  ipcMain.handle('sage:changelog:list-release-notes', (evt) => {
    if (!isTrustedRenderer(evt.sender)) {
      throw new Error('未授权的窗口请求');
    }
    try {
      const isPackaged = app.isPackaged;
      const baseDir = isPackaged
        ? join(process.resourcesPath, 'release-notes')
        : join(__dirname, '..', '..', 'release-notes');
      if (!existsSync(baseDir)) {
        return [];
      }
      const files = readdirSync(baseDir);
      return files
        .map((f) => releaseNotesVersionFromFile(f))
        .filter((v): v is string => v !== null);
    } catch (err) {
      logger.warn('main: failed to list release-notes', { error: String(err) });
      return [];
    }
  });

  /** Helper: get the BrowserWindow that sent the IPC event. */
  function getSenderWindow(evt: Electron.IpcMainInvokeEvent): BrowserWindow | null {
    return BrowserWindow.fromWebContents(evt.sender);
  }

  ipcMain.handle('sage:window-controls:minimize', (evt) => {
    if (!isTrustedRenderer(evt.sender)) return;
    const win = getSenderWindow(evt);
    win?.minimize();
  });

  ipcMain.handle('sage:window-controls:toggle-maximize', (evt) => {
    if (!isTrustedRenderer(evt.sender)) return;
    const win = getSenderWindow(evt);
    if (!win) return;
    if (win.isMaximized()) {
      win.unmaximize();
    } else {
      win.maximize();
    }
  });

  ipcMain.handle('sage:window-controls:close', (evt) => {
    if (!isTrustedRenderer(evt.sender)) return;
    const win = getSenderWindow(evt);
    win?.close();
  });

  // ─── S8 分会话 OS 通知 (对标增强第四轮批次 B; P2-Z 收敛到通知协调器) ───
  // Renderer 判定"该不该打扰"(目标会话非当前查看 / 窗口不可见)后调本通道;
  // 展示判定（平台支持 / 去重 / 声音档 / 子代理在跑抑制父完成）统一走
  // notificationCoordinator —— 旧 3s/会话节流由协调器 dedupeKey 窗口取代。
  // 点击后向 renderer 回发 'sage:event:session-notify-click',由 App 的桥接
  // 组件路由跳转到对应会话(/chat?session=<id>)。
  const SESSION_NOTIFY_DEDUPE_WINDOW_MS = 3000;
  const SESSION_NOTIFY_KINDS: ReadonlySet<string> = new Set(['done', 'failed', 'approval']);

  ipcMain.handle(
    'sage:session:notify',
    (
      evt,
      payload: {
        sessionId: string;
        title?: string;
        body?: string;
        kind?: string;
        activeSubagents?: number;
      },
    ) => {
      if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
      if (!notificationPrefs.enabled) return { shown: false, reason: 'disabled' };
      const { sessionId } = payload;
      if (!sessionId) return { shown: false };

      const label =
        typeof payload.kind === 'string' && SESSION_NOTIFY_KINDS.has(payload.kind)
          ? payload.kind
          : 'done';
      const result = notificationCoordinator.notify({
        kind: `session_${label}`,
        dedupeKey: `session:${sessionId}:${label}`,
        title: payload.title || 'Sage',
        body: (payload.body || '').slice(0, 200),
        dedupeWindowMs: SESSION_NOTIFY_DEDUPE_WINDOW_MS,
        // S8 语义：renderer 已按"非当前会话 / 窗口不可见"判定，主进程不再重复聚焦抑制。
        allowWhenFocused: true,
        ...(typeof payload.activeSubagents === 'number'
          ? { activeSubagents: payload.activeSubagents }
          : {}),
        onClick: () => {
          const win = mainWindow ?? BrowserWindow.getAllWindows()[0];
          if (!win) return;
          if (win.isMinimized()) win.restore();
          win.show();
          win.focus();
          win.webContents.send('sage:event:session-notify-click', { sessionId });
        },
      });
      return result.shown ? { shown: true } : { shown: false, reason: result.reason };
    },
  );

  ipcMain.handle('sage:window-controls:is-maximized', (evt) => {
    if (!isTrustedRenderer(evt.sender)) return false;
    const win = getSenderWindow(evt);
    return win?.isMaximized() ?? false;
  });

  // live-events P1 附带 (2026-09-07): 审批等待 OS 通知 —— 用户不在窗口前时
  // 子代理/主 agent 的 permission_request 不再被错过。点击通知聚焦窗口。
  // Win7/老系统 Notification 不可用时静默降级（协调器 unsupported 守卫）。
  // P2-Z: 走通知协调器（urgent 声音档；按 requestId 去重；主窗口聚焦时
  // in-app 审批对话框已可见 → 抑制 OS 通知）。
  ipcMain.handle(
    'sage:notify:approval',
    (evt, payload: { title?: string; body?: string; requestId?: string }) => {
      if (!isTrustedRenderer(evt.sender)) return { ok: false, reason: 'untrusted' };
      if (!notificationPrefs.enabled) return { ok: false, reason: 'disabled' };
      const title = String(payload?.title ?? 'Sage 需要你的审批').slice(0, 120);
      const body = String(payload?.body ?? '').slice(0, 300);
      const requestId = typeof payload?.requestId === 'string' ? payload.requestId.trim() : '';
      const result = notificationCoordinator.notify({
        kind: 'approval_request',
        dedupeKey: requestId ? `approval:${requestId}` : `approval:${title}:${body}`,
        title,
        body,
        onClick: () => {
          const win = getSenderWindow(evt);
          if (!win) return;
          if (win.isMinimized()) win.restore();
          win.show();
          win.focus();
        },
      });
      if (result.shown) return { ok: true };
      return { ok: false, reason: result.reason };
    },
  );

  // 2026-11-05: 任务栏注意力（等待审批/失败的轻量信号）。窗口聚焦时自动清除。
  ipcMain.handle(
    'sage:notify:set-attention',
    (
      evt,
      input: { awaitingApproval?: number; failed?: number; completed?: number } | undefined,
    ) => {
      if (!isTrustedRenderer(evt.sender)) return false;
      if (!notificationPrefs.enabled) return false;
      const state = decideTaskbarAttention(input ?? {});
      const win = getSenderWindow(evt) ?? mainWindow;
      applyTaskbarAttention(state, {
        win,
        setDockBadge: (text) => app.dock?.setBadge(text),
      });
      return true;
    },
  );

  ipcMain.handle('sage:window-controls:capture-page', async (evt) => {
    if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
    const win = getSenderWindow(evt);
    if (!win) throw new Error('No sender window');
    const image = await win.capturePage();
    // Return base64 PNG (no data URI prefix)
    return image.toPNG().toString('base64');
  });

  // P2-3.11 (2026-09-13): Artifacts 独立窗口。
  // 双击 Artifact → 弹出独立 BrowserWindow 展示 HTML 内容。
  // 仅支持 html 类型;其他类型返回 {ok:false}。
  ipcMain.handle(
    'sage:artifact-window:open',
    (evt, artifact: { id: string; name: string; kind: string; path: string }) => {
      if (!isTrustedRenderer(evt.sender)) return { ok: false, reason: 'untrusted' };
      if (!artifact?.path || artifact.kind !== 'html') {
        return { ok: false, reason: 'unsupported' };
      }

      const artifactWin = new BrowserWindow({
        width: 1024,
        height: 768,
        title: `Artifact: ${artifact.name}`,
        parent: getSenderWindow(evt) ?? undefined,
        resizable: true,
        webPreferences: {
          nodeIntegration: false,
          contextIsolation: true,
          sandbox: true,
        },
      });

      // 加载 HTML 文件 (file:// 协议)
      artifactWin.loadFile(artifact.path);

      return { ok: true };
    },
  );

  // Folder picker for LLM Wiki project create/open (added 2026-06-27)
  ipcMain.handle(
    'sage:dialog:select-directory',
    async (
      evt,
      opts: {
        intent: 'create' | 'open';
        defaultPath?: string;
        title?: string;
        buttonLabel?: string;
      },
    ) => {
      if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
      const win = BrowserWindow.fromWebContents(evt.sender);
      const properties: ('openDirectory' | 'createDirectory')[] = ['openDirectory'];
      if (opts?.intent === 'create') properties.push('createDirectory');
      const result = await dialog.showOpenDialog(win ?? undefined!, {
        properties,
        defaultPath: opts?.defaultPath,
        title:
          opts?.title ??
          (opts?.intent === 'create' ? '选择要创建的项目目录' : '选择要打开的项目目录'),
        buttonLabel: opts?.buttonLabel ?? (opts?.intent === 'create' ? '在此创建' : '打开'),
      });
      if (result.canceled || result.filePaths.length === 0) return null;
      return result.filePaths[0];
    },
  );

  // File picker for Wiki source import (added 2026-10-30)
  ipcMain.handle(
    'sage:dialog:select-file',
    async (evt, opts: { title?: string; filters?: { name: string; extensions: string[] }[] }) => {
      if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
      const win = BrowserWindow.fromWebContents(evt.sender);
      const result = await dialog.showOpenDialog(win ?? undefined!, {
        properties: ['openFile'],
        title: opts?.title,
        filters: opts?.filters,
      });
      if (result.canceled || result.filePaths.length === 0) return null;
      return result.filePaths[0];
    },
  );

  // ─── PR-C: Skills load-new IPC (rescan + import) ─────────────────────
  // Three channels back the Skills page buttons:
  //   skills:pick-files → native multi-select dialog
  //   skills:rescan     → POST /api/v1/skills/rescan
  //   skills:import     → POST /api/v1/skills/import (multipart)
  registerSkillsIpc(
    (channel, handler) => {
      ipcMain.handle(channel, async (evt, ...args: unknown[]) => {
        if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
        if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
        return handler(evt, ...args);
      });
    },
    () => backendAuthToken ?? undefined,
  );

  // ─── M1-E: 专家包 (.sage) 导入/导出 IPC ───────────────────────────────
  //   specialists:import → native picker + multipart POST /api/v1/specialists/import
  //   specialists:export → binary GET /api/v1/specialists/{id}/export + save dialog
  registerSpecialistIpc(
    (channel, handler) => {
      ipcMain.handle(channel, async (evt, ...args: unknown[]) => {
        if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
        if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
        return handler(evt, ...args);
      });
    },
    () => backendAuthToken ?? undefined,
  );

  // Workspace MCP Server (M4): cloudflared tunnel, copy-url, emergency stop.
  //   remote-mcp:tunnel-state / tunnel-start / tunnel-stop / emergency-stop / copy-url
  // Ctrl+Alt+Esc shares emergencyStop() with the settings-page button.
  remoteMcp = registerRemoteMcpIpc(
    (channel, handler) => {
      ipcMain.handle(channel, async (evt, ...args: unknown[]) => {
        if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
        if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
        return handler(...args);
      });
    },
    {
      tunnel: new RemoteTunnel({
        log: (event, details) => logger.info(`remote-mcp: ${event}`, details ?? {}),
      }),
      authToken: () => backendAuthToken ?? undefined,
      writeClipboard: (text) => clipboard.writeText(text),
      tunnelSupported: !isLegacyWindows(),
      hotkeyRegistered: () => globalShortcut.isRegistered(REMOTE_MCP_HOTKEY),
    },
  );
  try {
    globalShortcut.register(REMOTE_MCP_HOTKEY, () => {
      logger.warn('remote-mcp: emergency stop hotkey');
      remoteMcp?.emergencyStop().catch((err: unknown) => {
        logger.error('remote-mcp: emergency stop failed', { error: String(err) });
      });
    });
  } catch (err) {
    logger.warn('remote-mcp: hotkey registration failed', { error: String(err) });
  }

  // Phase 1.3 (2026-07-16): Office document IPC handlers.
  //   office:pick-file   → native open dialog filtered by doc type
  //   office:save-dialog → native save dialog
  // The 5 office_* HTTP routes are auto-routed via COMMAND_ROUTES in commands.ts.
  registerOfficeIpc((channel, handler) => {
    ipcMain.handle(channel, async (evt, ...args: unknown[]) => {
      if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
      if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
      return handler(evt, ...args);
    });
  });

  // Phase 2 (2026-09-12): Media IPC — multipart upload for chat attachments.
  //   media:upload-attachment → FormData POST to /api/v1/chat/attachments
  registerMediaIpc(
    (channel, handler) => {
      ipcMain.handle(channel, async (evt, ...args: unknown[]) => {
        if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
        if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
        return handler(evt, ...args);
      });
    },
    () => BACKEND_URL,
    () => backendAuthToken ?? undefined,
  );

  // PR: log IPC — write renderer-side logs through the main process logger
  // so they share the same NDJSON sink + log rotate.
  registerLogIpc(ipcMain, (sender) => isTrustedRenderer(sender));

  // B2 (P11): 嵌入模型下载 IPC —— model.onnx/tokenizer.json 单文件直下,
  // sha256 校验 + .part 原子 rename; 进度经 models:embedder:progress 推送。
  registerModelDownloadIpc(ipcMain, {
    // Models must land where the backend reads them: <userData>/models
    // (backend spawn injects SAGE_USER_DATA_DIR). Using cwd here wrote to
    // the install dir (packaged) / repo root (dev) and made local imports
    // silently ineffective.
    modelsBaseDir: resolveSageModelsDir,
    getWindow: () => mainWindow,
  });

  // 离线组件包（.sagepkg）IPC —— 核心校验/安装在 backend.cli.components，
  // 本进程只负责解析 Python 命令、转发 JSON 进度并暴露 IPC。
  registerComponentsIpc(ipcMain, {
    getWindow: () => mainWindow,
    resolveOpts: () => ({
      env: process.env,
      resourcesPath: process.resourcesPath,
      platform: process.platform,
      isPackaged: app.isPackaged,
      sageDbPath: resolveSageDbPath(),
      sageUserDataDir: resolveSageUserDataDir(),
      port: BACKEND_PORT,
    }),
    branch: buildManifest.branch,
  });

  // P3 (plan §5.9): arena token 窗口 —— 隐藏 BrowserWindow 出 reCAPTCHA V3
  // token 推给后端缓存; 窗口由后端 state 驱动 (needed / want_proxy / enabled)。
  registerArenaTokenWindow({
    register: (channel, handler) => {
      ipcMain.handle(channel, async (evt, ...args: unknown[]) => {
        if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
        if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
        return handler(evt, ...args);
      });
    },
    getBackendUrl: () => BACKEND_URL,
    getAuthToken: () => backendAuthToken ?? undefined,
  });

  // 用户反馈系统 —— 配置 / 手动同步 / 附件上传走 main 侧 IPC：
  //   - sharedSecret 需要 Electron safeStorage 加密，不能落到 backend SQLite
  //   - 附件是 raw binary，CommandRoute 只支持 JSON body
  // 会话与消息 CRUD 则走 electron/commandRoutes/feedback.ts 的 backend HTTP 映射。
  initGlobalFeedbackSyncer({
    getBackendUrl: () => BACKEND_URL,
    getAuthToken: () => backendAuthToken ?? undefined,
    // Phase 3.1：管理员回复已落本地库 → 弹 OS 通知；点击聚焦窗口并跳到反馈页。
    // P2-Z：走通知协调器（平台不支持/主窗口聚焦抑制由协调器统一裁决；
    // 同一会话去重）。
    onRepliesReceived: (info) => {
      if (!notificationPrefs.enabled) return;
      notificationCoordinator.notify({
        kind: 'feedback_reply',
        dedupeKey: `feedback:${info.conversationId}`,
        title: `管理员回复了你的反馈 · ${info.title}`,
        body: info.lastBody.slice(0, 160),
        onClick: () => {
          const win = mainWindow ?? BrowserWindow.getAllWindows()[0];
          if (!win) return;
          if (win.isMinimized()) win.restore();
          win.show();
          win.focus();
          win.webContents.send('sage:event:open-feedback');
        },
      });
    },
  });

  // 2026-11-05: 后台任务通知轮询 —— 定时任务触发/待办提醒由后端内存队列
  // 累积,主进程每 15s 排空一次。不依赖 renderer,关闭到托盘后仍可提醒。
  if (!isDemoProcess()) {
    startSchedulerNotificationPoller({
      fetchPending: async () => {
        const result = await invokeBackend(
          'scheduled_pending_notifications',
          {
            // 批次 2E-X2: quiet hours 下沉 —— 偏好随请求下发，后端回显 in_window。
            quiet_hours_enabled: notificationPrefs.quietHoursEnabled,
            quiet_hours_start: QUIET_HOURS_START_HOUR,
            quiet_hours_end: QUIET_HOURS_END_HOUR,
          },
          BACKEND_URL,
          backendAuthToken ?? undefined,
        );
        return (result ?? {}) as PendingNotificationsPayload;
      },
      isEnabled: () =>
        notificationPrefs.enabled &&
        (notificationPrefs.backgroundTasks || notificationPrefs.offPeakTasks),
      // Phase 1: 按 kind 应用独立开关；off_peak_task 走 offPeakTasks，其余沿用后台开关。
      shouldNotify: (item) =>
        item.kind === 'off_peak_task'
          ? notificationPrefs.offPeakTasks
          : notificationPrefs.backgroundTasks,
      // Phase 2 批次 2d / 批次 2E-X2: 夜间静默 —— 延后展示且不回执，窗口结束后补发。
      // 优先信任后端 quiet_hours.in_window（共享策略，后端按本机时钟计算）；
      // 旧后端无此块时回退本地时钟判断。
      shouldDefer: (_item, payload) =>
        payload?.quiet_hours
          ? payload.quiet_hours.in_window === true
          : isWithinQuietHours(notificationPrefs),
      // 2026-11-23 M4.3a: 通知展示 + 编排深链点击统一走 orchNotifications
      // （P2-Z 起经 notificationCoordinator 裁决去重/聚焦/声音档）。
      notify: (item) => showPendingNotification(item, () => mainWindow, notificationCoordinator),
      // 2026-11-06 Phase 3/4: 每条通知额外投递 Webhook / Slack（fire-and-forget）
      deliver: createWebhookDeliver(() => notificationPrefs, {
        fetchImpl: fetch as unknown as NonNullable<
          Parameters<typeof createWebhookDeliver>[1]
        >['fetchImpl'],
        log: (event, details) => logger.warn(event, details),
      }),
      // TEC M0.8: 回执 outbox 条目 —— 后端据此写 delivered_at。
      // 失败只记日志（轮询继续），不抛：丢失回执 → 下次轮询会重投，符合 at-least-once。
      ack: async (outboxIds) => {
        await invokeBackend(
          'scheduled_ack_notifications',
          { outbox_ids: outboxIds },
          BACKEND_URL,
          backendAuthToken ?? undefined,
        );
      },
      intervalMs: SCHEDULER_NOTIFICATION_POLL_MS,
      log: (event, details) => logger.warn(event, details),
    });
  }

  registerFeedbackIpc(
    (channel, handler) => {
      ipcMain.handle(channel, async (evt, ...args: unknown[]) => {
        if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
        if (isDemoProcess()) throw new Error('演示模式不支持该后端操作');
        return handler(evt, ...args);
      });
    },
    {
      getBackendUrl: () => BACKEND_URL,
      getAuthToken: () => backendAuthToken ?? undefined,
      config: getFeedbackConfig(),
      getSyncer: () => getGlobalSyncer(),
      restartSyncer: () => {
        const syncer = getGlobalSyncer();
        syncer?.stop();
        syncer?.start();
      },
    },
  );

  // Lazy-init UpdateManager inside registerIpcHandlers (after app.whenReady)
  // to avoid constructing managers before the app is ready.
  // Task 1.9: wire pluggable provider system (ProviderStore + Registry + IPC).
  if (!updateManager) {
    const providerStore = new ProviderStore();
    const providerRegistry = new ProviderRegistry();
    providerRegistry.register('generic-http', (cfg) =>
      createGenericHttpProvider({
        id: cfg.id,
        displayName: cfg.displayName,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        config: cfg.config as any,
      }),
    );
    providerRegistry.register('github', (cfg) =>
      createGithubReleasesProvider({
        id: cfg.id,
        displayName: cfg.displayName,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        config: cfg.config as any,
      }),
    );
    providerRegistry.register('gitee', (cfg) =>
      createGiteeReleasesProvider({
        id: cfg.id,
        displayName: cfg.displayName,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        config: cfg.config as any,
      }),
    );
    providerRegistry.register('gitlab', (cfg) =>
      createGitlabReleasesProvider({
        id: cfg.id,
        displayName: cfg.displayName,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        config: cfg.config as any,
      }),
    );
    updateManager = new UpdateManager({ providerStore, providerRegistry });
    await updateManager.init();

    if (ENABLE_UPDATE_PROVIDERS_UI()) {
      cleanupProviderIpc = registerProviderIpc(ipcMain, {
        isTrustedSender: (sender) => isTrustedRenderer(sender),
        providerStore,
        updateManager,
      });
    }
  }
  cleanupUpdateIpc?.();
  cleanupUpdateIpc = registerUpdateIpc(ipcMain, updateManager, {
    isTrustedRenderer,
    // mainWindow is captured by closure — it's a module-level `let` that
    // `setMainWindow()` updates, so the callback always reads the current
    // live window reference (including after window recreation).
    sendToRenderer: (_channel, payload) => {
      mainWindow?.webContents.send('update:state-changed', payload);
    },
  });
  registerDataDirIpc(ipcMain, {
    isTrustedRenderer,
    getApp: () => app,
    relaunch: () => {
      app.relaunch();
      app.quit();
    },
  });

  // 2026-12-22: 定时更新检查调度器。首查延迟 60s 避开启动竞争；间隔来自
  // update-config.json 的 checkIntervalHours（<=0 禁用）；检查结果写入
  // UpdateState 并经 update:state-changed 推给 UpdateDialog。
  // 兼容档位 L3（compatAppFeatures.updateCheck=false）整体关闭。
  updateScheduler?.stop();
  updateScheduler = null;
  if (compatAppFeatures.updateCheck) {
    updateScheduler = new UpdateScheduler(updateManager);
    void updateScheduler.start();
  }

  // ─── T11: Diagnostic export IPC handlers ──────────────────────────────
  // Renderer calls diagnostic:preview to show a summary of the trace dataset
  // (count, timestamp range, sample URLs) before the user confirms export.
  // diagnostic:export delegates to the shared runDiagnosticExport() which
  // POSTs to the backend, shows a native save dialog, writes the zip, and
  // reveals it in the file manager.
  ipcMain.handle('diagnostic:preview', async (evt) => {
    if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
    return runDiagnosticPreview();
  });

  ipcMain.handle(
    'diagnostic:export',
    async (evt, opts: { includePrompts: boolean; includeHostname: boolean }) => {
      if (!isTrustedRenderer(evt.sender)) throw new Error('未授权的窗口请求');
      return runDiagnosticExport(opts);
    },
  );

  // ─── Phase 3 (2026-09-25): 终端面板 PTY IPC handlers ─────────────────────
  // 在 Electron 主进程管理 node-pty 实例，renderer 通过 IPC 发送输入/接收输出。
  // node-pty 是 native addon，惰性加载（首次 pty:create 时才 require），
  // 避免启动期开销和测试环境缺少 native 模块时崩溃。
  const ptyProcesses = new Map<string, import('node-pty').IPty>();

  async function loadNodePty(): Promise<typeof import('node-pty')> {
    // 惰性加载 node-pty：只在首次创建终端时 require，失败时抛出明确错误。
    const mod = await import('node-pty');
    return mod;
  }

  ipcMain.handle(
    'pty:create',
    async (
      evt,
      opts: { cols?: number; rows?: number; cwd?: string; shell?: string },
    ): Promise<{ id: string } | { error: string }> => {
      if (!isTrustedRenderer(evt.sender)) return { error: '未授权的窗口' };
      try {
        const pty = await loadNodePty();
        const shell = opts.shell ?? (process.platform === 'win32' ? 'powershell.exe' : '/bin/bash');
        const cwd = opts.cwd ?? app.getPath('home');
        const id = randomUUID();
        const ptyProcess = pty.spawn(shell, [], {
          name: 'xterm-256color',
          cols: opts.cols ?? 80,
          rows: opts.rows ?? 24,
          cwd,
          env: process.env as Record<string, string>,
        });
        ptyProcesses.set(id, ptyProcess);
        // 将 PTY 输出转发到 renderer（通过 webContents.send）
        const win = getSenderWindow(evt);
        ptyProcess.onData((data) => {
          win?.webContents.send('pty:data', { id, data });
        });
        ptyProcess.onExit(({ exitCode }) => {
          win?.webContents.send('pty:exit', { id, exitCode });
          ptyProcesses.delete(id);
        });
        return { id };
      } catch (err) {
        logger.error('pty:create failed', { error: String(err) });
        return { error: err instanceof Error ? err.message : String(err) };
      }
    },
  );

  ipcMain.handle('pty:write', (evt, opts: { id: string; data: string }) => {
    if (!isTrustedRenderer(evt.sender)) return;
    const proc = ptyProcesses.get(opts.id);
    proc?.write(opts.data);
  });

  ipcMain.handle('pty:resize', (evt, opts: { id: string; cols: number; rows: number }) => {
    if (!isTrustedRenderer(evt.sender)) return;
    const proc = ptyProcesses.get(opts.id);
    proc?.resize(opts.cols, opts.rows);
  });

  ipcMain.handle('pty:destroy', (evt, opts: { id: string }) => {
    if (!isTrustedRenderer(evt.sender)) return;
    const proc = ptyProcesses.get(opts.id);
    if (proc) {
      proc.kill();
      ptyProcesses.delete(opts.id);
    }
  });

  // ─── Phase 4 (2026-09-25): "在编辑器中打开" IPC handler ─────────────────
  // 接受 sessionId + 相对工作区路径，查询后端获取工作区根目录，
  // 拼接绝对路径后调用 shell.openPath 用系统默认编辑器打开。
  ipcMain.handle('file:open-in-editor', async (evt, opts: { sessionId: string; path: string }) => {
    if (!isTrustedRenderer(evt.sender)) return { error: '未授权的窗口请求' };
    if (!opts?.sessionId || !opts?.path) {
      return { error: '缺少 sessionId 或 path 参数' };
    }
    try {
      const res = await fetch(
        `${BACKEND_URL}/api/v1/sessions/${encodeURIComponent(opts.sessionId)}/workspace`,
        {
          headers: {
            ...(backendAuthToken ? { Authorization: `Bearer ${backendAuthToken}` } : {}),
          },
        },
      );
      if (!res.ok) {
        return { error: `查询工作区失败 (HTTP ${res.status})` };
      }
      const data = (await res.json()) as {
        binding: { workspace_path: string } | null;
      };
      if (!data.binding?.workspace_path) {
        return { error: '此会话未绑定工作区' };
      }
      // 相对路径按工作区根解析；绝对路径直接使用。realpath 展开 symlink 后
      // 再做包含性校验，防止 `../` 与工作区内软链逃逸（与预览端点同口径）。
      const workspaceRoot = realpathSync(data.binding.workspace_path);
      let absolutePath: string;
      try {
        absolutePath = realpathSync(resolve(workspaceRoot, opts.path));
      } catch {
        return { error: '文件不存在或不可访问' };
      }
      if (!isPathWithinWorkspace(workspaceRoot, absolutePath)) {
        return { error: '路径不在工作区内，已拒绝打开' };
      }
      const openResult = await shell.openPath(absolutePath);
      if (openResult) {
        return { error: `打开失败：${openResult}` };
      }
      return { success: true };
    } catch (err) {
      return {
        error: `打开文件失败：${err instanceof Error ? err.message : String(err)}`,
      };
    }
  });

  // 2026-10-29: project folder open/reveal. The renderer passes only a
  // registered project id; main resolves the path from the backend.
  registerProjectIpc({
    register: (channel, handler) => ipcMain.handle(channel, handler),
    fetch,
    shell,
    isDirectory: (path) => {
      try {
        return statSync(path).isDirectory();
      } catch {
        return false;
      }
    },
    isTrusted: (sender) => isTrustedRenderer(sender as Electron.WebContents),
    backendUrl: BACKEND_URL,
    getToken: () => backendAuthToken,
  });

  // P2 (2026-10-19): expose the detected project root so the renderer can
  // use it as a fallback auto-bind target for new sessions.
  ipcMain.handle('sage:get-detected-project-root', (evt) => {
    if (!isTrustedRenderer(evt.sender)) return null;
    return detectedProjectRoot;
  });
}

const wikiChatOwners = new Map<string, string>();

function cancelWikiChatStream(args: Record<string, unknown>): { ok: boolean } {
  const rawId = args.stream_id ?? args.streamId;
  const streamId = typeof rawId === 'string' ? rawId.trim() : '';
  if (!streamId) return { ok: false };
  const expectedOwner = wikiChatOwners.get(streamId);
  const ownerToken = typeof args.owner_token === 'string' ? args.owner_token : undefined;
  if (expectedOwner && ownerToken && expectedOwner !== ownerToken) return { ok: false };
  const controller = streamControllers.get(streamId);
  if (controller) {
    controller.abort();
    streamControllers.delete(streamId);
  }
  wikiChatOwners.delete(streamId);
  return { ok: true };
}

function startWikiChatStream(
  sender: Electron.WebContents,
  args: Record<string, unknown>,
  backendUrl: string,
): { streamId: string } {
  const requestedId =
    typeof args.stream_id === 'string' && args.stream_id.trim() ? args.stream_id.trim() : undefined;
  const streamId =
    requestedId ?? `wiki-chat-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const controller = new AbortController();
  streamControllers.set(streamId, controller);
  if (typeof args.owner_token === 'string' && args.owner_token) {
    wikiChatOwners.set(streamId, args.owner_token);
  }
  const wc = BrowserWindow.fromWebContents(sender);
  if (!wc) {
    streamControllers.delete(streamId);
    wikiChatOwners.delete(streamId);
    throw new Error('No WebContents for invoke');
  }
  (async () => {
    try {
      const res = await fetch(`${backendUrl}/api/v1/wiki/chat/stream`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(backendAuthToken ? { Authorization: `Bearer ${backendAuthToken}` } : {}),
        },
        body: JSON.stringify(args),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        wc.webContents.send(`sage:event:wiki-chat-stream-${streamId}-error`, WIKI_STREAM_ERROR);
        return;
      }
      await relayNdjsonToEvent(
        res.body as NodeJS.ReadableStream,
        `wiki-chat-stream-${streamId}`,
        wc.webContents,
        controller.signal,
      );
    } catch (e) {
      if (e instanceof Error && e.name !== 'AbortError') {
        wc.webContents.send(`sage:event:wiki-chat-stream-${streamId}-error`, WIKI_STREAM_ERROR);
      }
    } finally {
      streamControllers.delete(streamId);
      wikiChatOwners.delete(streamId);
    }
  })();
  return { streamId };
}

/**
 * PR-3 Task 3: start a wiki-ingest NDJSON stream. Same fire-and-forget shape as `startWikiChatStream`, but the backend
 * `/ingest/stream` endpoint speaks a 3-event vocabulary
 * (progress / done / error) and the renderer `useWikiIngest` hook only
 * listens for a single `-progress` channel. The transform argument to
 * `relayNdjsonToEvent` collapses `done` → completed progress and
 * `error` → failed progress, so the hook needs no changes.
 *
 * Event-channel mapping (sent to renderer):
 *   progress → {prefix}-progress (data: raw)
 *   done     → {prefix}-progress (data: {stage:'completed', percent:100, message: JSON.stringify(raw.data)})
 *   error    → {prefix}-progress (data: {stage:'failed',    percent:0,  message: String(raw.data)})
 *   HTTP non-2xx / throw → {prefix}-progress (data: {stage:'failed', percent:0, message: 'HTTP N' | String(e)})
 */
function startWikiIngestStream(
  sender: Electron.WebContents,
  args: Record<string, unknown>,
  backendUrl: string,
): { streamId: string } {
  const streamId = `wiki-ingest-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const controller = new AbortController();
  streamControllers.set(streamId, controller);
  const wc = BrowserWindow.fromWebContents(sender);
  if (!wc) {
    streamControllers.delete(streamId);
    throw new Error('No WebContents for invoke');
  }
  // Fire-and-forget: relay runs in background. Return streamId NOW so
  // the renderer can start subscribing to the per-id event channels.
  (async () => {
    try {
      const res = await fetch(`${backendUrl}/api/v1/wiki/ingest/stream`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(backendAuthToken ? { Authorization: `Bearer ${backendAuthToken}` } : {}),
        },
        body: JSON.stringify(args),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        wc.webContents.send(`sage:event:wiki-ingest-${streamId}-progress`, {
          stage: 'failed',
          percent: 0,
          message: WIKI_STREAM_ERROR.message,
          code: WIKI_STREAM_ERROR.code,
        });
        return;
      }
      await relayNdjsonToEvent(
        res.body as NodeJS.ReadableStream,
        `wiki-ingest-${streamId}`,
        wc.webContents,
        controller.signal,
        (rawEvent: unknown) => {
          if (typeof rawEvent !== 'object' || rawEvent === null) return null;
          const ev = (rawEvent as { event?: unknown }).event;
          if (ev === 'done') {
            // Backend done → frontend completed-progress (useWikiIngest
            // sets done=true on stage==='completed').
            return {
              suffix: '-progress',
              data: {
                stage: 'completed',
                percent: 100,
                message: JSON.stringify((rawEvent as { data?: unknown }).data),
              },
            };
          }
          if (ev === 'error') {
            return {
              suffix: '-progress',
              data: {
                stage: 'failed',
                percent: 0,
                message: WIKI_STREAM_ERROR.message,
                code: WIKI_STREAM_ERROR.code,
              },
            };
          }
          if (ev === 'progress') {
            return {
              suffix: '-progress',
              data: (rawEvent as { data?: unknown }).data,
            };
          }
          return null; // unknown event — let relay drop it
        },
      );
    } catch (e) {
      if (e instanceof Error && e.name !== 'AbortError') {
        wc.webContents.send(`sage:event:wiki-ingest-${streamId}-progress`, {
          stage: 'failed',
          percent: 0,
          message: WIKI_STREAM_ERROR.message,
          code: WIKI_STREAM_ERROR.code,
        });
      }
    } finally {
      streamControllers.delete(streamId);
    }
  })();
  return { streamId };
}

/**
 * Tear down the current backend subprocess and AWAIT its actual exit plus
 * release of the listening port before returning.
 *
 * Why async (Task 0 review round 1, finding #4):
 *   The previous sync version only fired SIGTERM and returned immediately.
 *   The auto-restart path then spawned a new backend 1-4s later, but the old
 *   child was still tearing down — under load (or on Windows where SIGTERM
 *   is unreliable) the new process would either fail to bind the port
 *   (EADDRINUSE → white screen) or get a half-released socket. We now:
 *     1. Send SIGTERM
 *     2. Wait up to BACKEND_SHUTDOWN_TIMEOUT_MS for `exit` event
 *     3. Escalate to SIGKILL if still alive
 *     4. Wait again briefly for the port to be released
 *     5. Resolve so the caller can safely respawn
 *
 * Safe to call when no backend is running (no-op).
 */
async function shutdownBackend(): Promise<void> {
  if (restartTimer) {
    clearTimeout(restartTimer);
    restartTimer = null;
  }
  const proc = backendProc;
  if (!proc) return;
  if (proc.exitCode !== null || proc.signalCode !== null) {
    backendProc = null;
    return;
  }
  backendLifecycle = 'stopping';
  // 后端停止/重启中：就绪轮询针对的是上一代进程，立即停止并清空快照
  // （重启成功后会重新开始新一轮）。
  stopStartupStatusPolling(true);
  logger.info('main: killing backend subprocess', { pid: proc.pid });
  const exited = new Promise<void>((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      resolve();
    };
    proc.once('exit', finish);
    // Send SIGTERM; on Win32 this maps to TerminateProcess.
    try {
      proc.kill('SIGTERM');
    } catch {
      // Already gone — `exit` will fire (or has fired) soon.
    }
    // Escalate to SIGKILL after the grace window if the child ignored
    // SIGTERM (Windows services / conda/python occasionally do).
    setTimeout(() => {
      if (proc.exitCode !== null || proc.signalCode !== null) return;
      logger.warn('main: backend did not exit on SIGTERM, escalating to SIGKILL', {
        pid: proc.pid,
      });
      try {
        proc.kill('SIGKILL');
      } catch {
        /* process already gone */
      }
      // Give SIGKILL a brief window; if it never resolves, finish() is
      // still safe to call from the caller's timeout below.
      setTimeout(finish, 500).unref();
    }, BACKEND_SHUTDOWN_TIMEOUT_MS).unref();
  });
  await exited;
  // Wait briefly for the OS to release the listening port so the next
  // spawn doesn't hit EADDRINUSE. 500ms is empirical — typical Linux /
  // Windows TIME_WAIT cleanup is <100ms.
  if (proc.pid !== undefined && proc.pid > 0) {
    await isPortReleased(BACKEND_PORT, 500);
  }
  backendProc = null;
}

/**
 * Poll until `port` on loopback has no LISTENING owner (or timeout).
 * Used by shutdownBackend to avoid respawning into EADDRINUSE.
 */
async function isPortReleased(port: number, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    let occupied = false;
    try {
      const { execFileSync } = await import('node:child_process');
      if (process.platform === 'win32') {
        const out = execFileSync('netstat', ['-ano', '-p', 'TCP'], {
          encoding: 'utf8',
          timeout: 250,
        });
        const portSuffix = `:${port}`;
        for (const raw of out.split(/\r?\n/)) {
          const line = raw.trim();
          if (!line.startsWith('TCP')) continue;
          const cols = line.split(/\s+/);
          if (cols.length < 5) continue;
          if ((cols[3] ?? '') !== 'LISTENING') continue;
          if ((cols[1] ?? '').endsWith(portSuffix)) {
            occupied = true;
            break;
          }
        }
      } else {
        // `-sTCP:LISTEN` keeps noise low.
        execFileSync('lsof', ['-iTCP:' + String(port), '-sTCP:LISTEN'], {
          encoding: 'utf8',
          timeout: 250,
        });
        occupied = true;
      }
    } catch {
      // lsof exits 1 when no listeners → treat as released.
      occupied = false;
    }
    if (!occupied) return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

app
  .whenReady()
  .then(async () => {
    // 2026-11-08: 启动看门狗 —— 记录 app_ready 阶段并启用心跳监控。
    markBootStage('app_ready');
    startHeartbeatWatchdog();
    // Step 3: prune log files older than 7 days on every cold start
    cleanupOlderThan(7);
    // 2026-11-04: 默认拒绝权限请求 —— 必须在任何 webContents 创建之前注册，
    // 否则主窗口/srcdoc iframe/BrowserView 会沿用 Electron 的"自动批准"默认。
    installPermissionPolicy();
    // P9/P13 (2026-09-14): sage-file:// 协议 —— 工作区本地图片经白名单
    // 校验后安全渲染（MarkdownImage 生成 sage-file://p/<enc> URL）。
    // 必须在窗口加载页面前注册。
    registerSageFileProtocol();
    // 2026-10-31: user-imported pet packs — serve <userData>/pets/<id>/ assets
    // to both the overlay and the in-app pet via sage-pet://.
    registerPetPackProtocol(petPacksDir(resolveSageUserDataDir()));
    // 2026-11-04: sage-preview:// —— HTML 预览独立源。
    // 预览 IPC 限制到信任窗口（主窗口），与 pet/office 等敏感 IPC 同策略。
    // 2026-11-08: 兼容档位 L1+ 关闭预览宿主，减少 renderer/BrowserView 数量。
    if (compatAppFeatures.previewHost) {
      registerPreviewProtocol();
      registerPreviewIpc((channel, handler) => {
        ipcMain.handle(channel, (evt, ...args) => {
          if (!isTrustedRenderer(evt.sender)) {
            throw new Error('未授权的预览 IPC 请求');
          }
          return handler(evt, ...args);
        });
      });
    }
    ipcMain.handle('sage-file:register-root', (_evt, root: string) => {
      return registerWorkspaceRoot(String(root ?? ''));
    });
    ipcMain.handle('sage-file:unregister-root', (_evt, root: string) => {
      return unregisterWorkspaceRoot(String(root ?? ''));
    });
    // P22 (2026-09-17): 项目级 allowed_paths 注册 — 渲染端在
    // projectApi.updateAllowedPaths() 成功后调用此 IPC 同步主进程注册表。
    // 协议层 resolveSageFileUrl 会同时检查 workspace 根与各项目 allowed_paths。
    ipcMain.handle(
      'sage-file:register-allowed-paths',
      (_evt, projectId: string, paths: unknown) => {
        const safePaths = Array.isArray(paths) ? paths.map((p) => String(p ?? '')) : [];
        registerAllowedPaths(String(projectId ?? ''), safePaths);
      },
    );
    ipcMain.handle('sage-file:unregister-allowed-paths', (_evt, projectId: string) => {
      return unregisterAllowedPaths(String(projectId ?? ''));
    });
    // 2026-09-13: 启动屏 — 后端冷启动实测 50–65s（健康检查上限 90s），此前
    // 窗口创建排在 waitForBackend() 之后，用户双击图标后近一分钟无任何反馈。
    // CI 冒烟 (SAGE_SKIP_BACKEND) / 演示录屏 / SAGE_NO_SPLASH=1 时不显示。
    if (
      !isDemoProcess() &&
      process.env.SAGE_SKIP_BACKEND !== '1' &&
      process.env.SAGE_NO_SPLASH !== '1'
    ) {
      createSplashWindow();
    }
    // U12 (round4 批次 E): 系统托盘 + 全局快捷键唤起（Alt+Shift+S toggle）。
    // 内部全量降级:托盘/快捷键不可用只记日志,绝不阻断启动。
    setupTrayAndGlobalShortcut();
    // T11: inject backend URL + auth token getter so both the IPC handler
    // and the tray "导出诊断包…" menu can call the backend.
    initDiagnosticExport({
      backendUrl: BACKEND_URL,
      getAuthToken: () => backendAuthToken,
    });
    // Phase 4: pre-launch self-check (skippable via SAGE_DOCTOR_ON_START=false for CI).
    // fail-open by design: doctor never blocks the app from launching — its output
    // is captured into the NDJSON startup log so the user can diagnose degraded
    // experiences via Show Logs. Default 20s cap lives in doctor.ts and can be
    // tuned per-build via SAGE_DOCTOR_TIMEOUT_MS (CI smoke paths tighten it).
    updateSplashStage('正在检查运行环境…');
    // 2026-09-17: Win7 内网闪退根因防御层 — 在 doctor 之前先做 Win32 运行时
    // 检测 (VC++ Redist / KB3033929 / KB4474419 / KB4490628), 缺哪个弹对话框
    // 告诉用户去装哪个 + 提供微软官方下载链接. fail-open: 用户选「仍要启动」
    // 则继续走原 doctor 流程.
    if (process.env.SAGE_RUNTIME_CHECK_ON_START !== 'false') {
      try {
        const runtimeResults = await runRuntimeChecks();
        const missing = runtimeResults.filter((r) => r.severity === 'critical');
        if (missing.length > 0) {
          logger.error('main: runtime check reported CRITICAL', {
            missing: missing.map((m) => m.name),
          });
          const choice = await showRuntimeMissingDialog(missing);
          if (choice === 'quit') {
            logger.info('main: user quit after runtime missing dialog');
            // showRuntimeMissingDialog 内部已 app.quit(), 这里只需跳出启动
            app.exit(0);
            return;
          }
          logger.info('main: user chose to continue despite runtime missing', {
            choice,
          });
        }
      } catch (err) {
        logger.warn('main: runtime check threw', { error: String(err) });
      }
    }
    // The startup doctor check moved out of registerIpcHandlers() into
    // runStartupDoctorCheck(), which runs AFTER the backend is up. It used to
    // block here for a full 20s Python cold start (and time out doing it) —
    // delaying both the window and the backend spawn by the same amount.
    /**
     * 启动期鉴权探针（仅 SAGE_SKIP_BACKEND=1 模式使用）。
     *
     * 背景：当 SKIP_BACKEND=1 时，后端由外部进程（开发者手启、CI fixture 等）
     * 拥有，本 Electron 进程的 backendAuthToken 必须是它启动时也看到过的同一个
     * SAGE_LOCAL_AUTH_TOKEN。如果开发者手启后端时漏传环境变量，后端会用
     * `secrets.token_urlsafe(32)` 自己生成一个 → /health 仍然 200（白名单），
     * 但受保护端点全部 401，三个页面（记忆面板/编排看板/技能）各自报错，没有
     * 统一诊断 banner，用户只能挨个看 401 才拼出"凭据问题"。
     *
     * 修复：在 SKIP_BACKEND 分支结尾 fire-and-forget 启动一次轻量探针：
     *   1. 等 /health ready（最多 6s, 后端可能刚冷启动）
     *   2. 立刻打一个受保护端点（page_size=1 让响应体最小）
     *   3. 仅 401 → 判定为 token 失配，发 backend:auth-failed 给前端 banner
     *   4. 其他状态（5xx / ECONNREFUSED / 超时）→ 不是 token 问题，让正常
     *      disconnected 路径处理，不污染 banner 语义
     *
     * 用户最终恢复手段是「重启 Sage 桌面端」（token 是 process-local 的，新
     * 进程从同一 env 拿 → 匹配）。
     */
    async function probeBackendAuthForSkipBackend(): Promise<void> {
      if (!backendAuthToken) {
        // 已在 SKIP_BACKEND 分支 logger.warn；不再重复
        return;
      }
      const HEALTH_DEADLINE_MS = 6000;
      const HEALTH_RETRY_MS = 200;
      const deadline = Date.now() + HEALTH_DEADLINE_MS;
      let healthReady = false;
      while (Date.now() < deadline) {
        try {
          const r = await fetch(`${BACKEND_URL}/health`);
          if (r.ok) {
            healthReady = true;
            break;
          }
        } catch {
          // 后端可能还没起 — 短暂退避后重试
        }
        await new Promise((res) => setTimeout(res, HEALTH_RETRY_MS));
      }
      if (!healthReady) {
        logger.warn('main: auth probe skipped — backend /health never ready in 6s');
        return;
      }

      // 选 /api/v1/memory/list — 用户报告现象的源头之一，且 page_size=1 让响应体最小。
      // 路径提取为常量，未来如路由改名只改这一处。
      const PROBE_PATH = '/api/v1/memory/list?page=1&page_size=1';
      try {
        const probe = await fetch(`${BACKEND_URL}${PROBE_PATH}`, {
          headers: { Authorization: `Bearer ${backendAuthToken}` },
        });
        if (probe.status === 401) {
          logger.error(
            'main: backend rejected local auth token (HTTP 401) at ' +
              PROBE_PATH +
              ' — Electron 与后端 SAGE_LOCAL_AUTH_TOKEN 失配。请重启 Sage 桌面端恢复。',
          );
          mainWindow?.webContents.send('sage:event:backend:auth-failed', { status: 401 });
          return;
        }
        if (!probe.ok) {
          // 其他非 2xx 不是 token 问题（5xx/404），让 disconnected 路径处理
          logger.warn(
            `main: auth probe returned HTTP ${probe.status} (not 401 — not a token mismatch)`,
          );
        }
      } catch (err) {
        // 网络层断 — 不是 token 问题
        logger.warn('main: auth probe network error (not a token mismatch)', err);
      }
    }

    // 2026-10-29 (feat/workspace-optimization): 嗅探 cwd 项目根，仅作为后端
    // DefaultWorkspaceResolver 的最低优先级参考输入（detected_root）。不再
    // 触发任何 auto-bind，也不写入用户偏好。
    detectedProjectRoot = detectProjectRoot(process.cwd());
    if (detectedProjectRoot) {
      logger.info(`main: detected project root at ${detectedProjectRoot} (low-priority hint only)`);
    } else {
      logger.info('main: no project root detected (decision chain will fall back)');
    }

    await registerIpcHandlers();
    // Phase 4 lightweight smoke test path: skip backend spawn + health wait
    // (CI doesn't have the sage-backend conda env; main renderer still loads
    // and exposes window.electronAPI for IPC contract verification).
    if (process.env.SAGE_SKIP_BACKEND === '1') {
      logger.info('main: backend skipped (SAGE_SKIP_BACKEND=1)');
      // SAGE_SKIP_BACKEND means any backend is owned by another process (for
      // example, a CI smoke fixture or a developer's shell). Its capability
      // token cannot be changed from this process, so it must be supplied before
      // both processes start. Do not mint a token here that the backend cannot
      // know; callers that need backend IPC must set SAGE_LOCAL_AUTH_TOKEN.
      backendAuthToken = process.env.SAGE_LOCAL_AUTH_TOKEN ?? null;
      if (!backendAuthToken) {
        logger.warn(
          'main: SAGE_SKIP_BACKEND=1 without SAGE_LOCAL_AUTH_TOKEN; backend IPC requires a shared token',
        );
      }
      // The IPC readiness gate (BackendNotReadyError) is meaningless when the
      // user (or CI) has explicitly opted out of the backend — without this,
      // smoke.spec.ts's "unknown IPC cmd" probe gets blocked at the gate before
      // reaching the dispatcher and fails the bridge round-trip assertion.
      backendLifecycle = 'ready';
      backendReadyQueue.flush();
      createMainWindow();
      buildApplicationMenu();
      // Probe a protected endpoint now that the renderer can receive the event;
      // a 401 means the external backend holds a different SAGE_LOCAL_AUTH_TOKEN
      // than this Electron process (e.g. dev hand-launched backend without the
      // env var). backend:auth-failed triggers a unified diagnostic banner
      // instead of letting each page report its own 401.
      void probeBackendAuthForSkipBackend();
      // Keep the machine diagnostic available in this mode too (it probes the
      // environment the external backend runs in). Backgrounded — never blocks.
      kickStartupDoctorCheck();
      return;
    }
    // Demo mode (录屏演示): skip Python backend spawn entirely so the
    // frontend-only /demo scenario can record without conda/uvicorn.
    // Mirrors SAGE_SKIP_BACKEND: flips lifecycle to 'ready' so any stray IPC
    // call resolves BackendNotReadyError cleanly instead of crashing the bridge.
    // 触发条件 (2026-08-27):
    //   1. 环境变量 SAGE_DEMO_MODE=1 (CI / 命令行)
    //   2. 持久化设置 demoModeFromSettings (用户在 Settings → 通用 开关)
    if (isDemoProcess()) {
      if (!demoModeFromSettings) {
        logger.info('main: demo mode active (SAGE_DEMO_MODE=1) — backend spawn suppressed');
      }
      backendLifecycle = 'ready';
      backendReadyQueue.flush();
      createMainWindow();
      buildApplicationMenu();
      return;
    }
    // Phase 1 (startup perf): create the window BEFORE anything slow.
    // User sees UI immediately (with "starting..." banner) instead of staring
    // at the splash for 50-90s. Backend loads in background.
    createMainWindow();
    buildApplicationMenu();
    // Tell renderer that backend is starting (shows BackendStatusBanner).
    mainWindow?.webContents.send('sage:event:backend:starting', {});
    // P1: Win7 无系统浏览器时使用 Sage 自带 Chromium（SAGE_FORCE_EMBEDDED_BROWSER=1 便于非 Win7 验证）。
    // The backend reaches the embedded browser through SAGE_EMBEDDED_BROWSER_PORT /
    // _TOKEN (see spawnBackend), so the host must be up before spawnBackend — but
    // the main window does not depend on it, so creating the window first keeps
    // the UI visible during the host's own startup.
    const embeddedBrowserEnabled =
      process.env.SAGE_FORCE_EMBEDDED_BROWSER === '1' ||
      (process.platform === 'win32' && osRelease().startsWith('6.1'));
    if (embeddedBrowserEnabled && compatAppFeatures.browserBridge) {
      updateSplashStage('正在准备内置浏览器…');
      agentBrowserHandle = await startAgentBrowserHost();
    }
    // 启动屏此时是用户唯一的视觉反馈（主窗口要等渲染层真有内容才显示），
    // 文案要如实反映「前端模块 + 后端服务并行加载中」。
    updateSplashStage('正在加载界面与后端服务…');
    try {
      backendProc = spawnBackend();
    } catch (err) {
      if (!(await reportUpdateStartupFailure('backend-spawn-failed'))) {
        await showStartupFailureDialog({ reason: '后端进程启动失败', detail: String(err) });
      }
      return;
    }
    // If the resolver already fired the broken-installer dialog (because
    // bundled Python is missing or the platform is unsupported), suppress the
    // generic health-timeout dialog below so the user doesn't see two stacked
    // modal dialogs describing the same problem from different angles.
    if (reportedBrokenInstaller) {
      logger.info('main: skipping health-timeout dialog (broken-installer dialog already shown)');
      return;
    }
    // Wait for backend in background (window already visible).
    const ready = await waitForBackend();
    // By now the backend's cold import has either finished or the backend is
    // stuck — either way the doctor no longer competes with it for page cache,
    // so the diagnostic can run in the background without delaying anything.
    kickStartupDoctorCheck();
    if (!ready) {
      // ── Diagnostic: log backend process state at timeout ────────────────
      // Differentiate "backend crashed" (exitCode != null) from "backend
      // still running but slow" (exitCode === null). Carried over from
      // alpha.19-win7 (PR #585) — universally useful on slow-startup machines.
      const procState = backendProc
        ? {
            pid: backendProc.pid,
            exitCode: backendProc.exitCode,
            signalCode: backendProc.signalCode,
          }
        : { pid: null, exitCode: null, signalCode: null };
      const backendGenState = currentBackend
        ? { pid: currentBackend.pid, generation: currentBackend.generation }
        : null;
      logger.error('main: backend health timeout', {
        url: BACKEND_HEALTH,
        timeoutMs: BACKEND_HEALTH_TIMEOUT_MS,
        backendProc: procState,
        currentBackend: backendGenState,
      });

      // ── Auto-retry once ─────────────────────────────────────────────────
      // Some machines need >90s for the full module import chain. Give one
      // more timeout period before showing the dialog.
      logger.info('main: auto-retrying backend health check (slow-startup allowance)');
      const autoRetryReady = await waitForBackend();
      if (autoRetryReady) {
        logger.info('main: backend ready after auto-retry');
        // backend:ready already sent by waitForBackend() → backendLifecycle = 'ready'
        runStartupHealthCheckIfEnabled();
        return;
      }

      // A post-install failure must be counted BEFORE a dialog can quit the app.
      if (await reportUpdateStartupFailure('backend-startup-timeout')) return;

      // Step 4: replace bare app.quit() with 3-button startup-failure dialog.
      // User can open logs, retry the health check, or quit.
      // Include backend process state so the user (and support logs) can
      // differentiate crashed vs still-starting.
      const procStateLine = backendProc
        ? `\n\n后端进程状态: pid=${backendProc.pid}, exitCode=${backendProc.exitCode}, signalCode=${backendProc.signalCode}`
        : '\n\n后端进程状态: 进程不存在 (backendProc=null)';
      const baseDetail = `请检查端口 ${BACKEND_PORT} 是否被占用,或 conda 环境 sage-backend 是否已安装。${procStateLine}`;
      updateSplashStage('后端服务启动失败');
      const choice = await showStartupFailureDialog({
        reason: `后端服务在 ${Math.round(BACKEND_HEALTH_TIMEOUT_MS / 1000)} 秒内未响应 (已自动重试一次)`,
        detail: baseDetail,
      });
      if (choice === 'retry') {
        updateSplashStage('正在重试启动后端服务…');
        const ready2 = await waitForBackend();
        if (!ready2) {
          await showStartupFailureDialog({
            reason: '后端服务在重试后仍未响应',
            detail: '已重试一次,仍无法连接',
          });
          return;
        }
        logger.info('main: backend ready', { url: BACKEND_URL });
        // backend:ready already sent by waitForBackend()
        runStartupHealthCheckIfEnabled();
        return;
      }
      // 'open-logs' or 'quit' — quit is handled inside showStartupFailureDialog
      return;
    }
    logger.info('main: backend ready', { url: BACKEND_URL });
    // backend:ready already sent by waitForBackend() → backendLifecycle = 'ready'
    // Fire-and-forget: startup health check runs AFTER the window exists so
    // LauncherHealthChecker can probe renderer responsiveness. A failed check
    // increments the crash counter and may trigger auto-rollback; it must not
    // block the UI. Errors are logged for diagnostics.
    runStartupHealthCheckIfEnabled();
  })
  // Any uncaught exception in the async chain (e.g. a TypeError in startup
  // code, IPC-handler init hitting an unreadable userData dir) would
  // otherwise be swallowed and leave the app at a blank splash forever.
  // Surface it through the same startup-failure dialog so the user sees
  // what happened and can open the log for the full traceback.
  .catch(async (err) => {
    logger.error('main: app.whenReady chain threw', {
      error: String(err),
      stack: err instanceof Error ? err.stack : undefined,
    });
    try {
      updateSplashStage('启动过程发生异常');
    } catch {
      // splash may already be closed; the dialog below still must show
    }
    await showStartupFailureDialog({
      reason: '启动过程发生未捕获异常',
      detail: `启动时检测到未捕获异常:\n${err instanceof Error ? err.message : String(err)}\n\n详情请查看日志文件。`,
    });
  });

app.on('window-all-closed', () => {
  // On all platforms (incl. macOS), quit when last window closes.
  // AWAIT the shutdown so the OS releases the listening port before app.quit
  // tears down the renderer. Without this, a subsequent launch on the same
  // machine can hit EADDRINUSE for up to ~3s (TIME_WAIT).
  void shutdownBackend().finally(() => {
    app.quit();
  });
});

app.on('before-quit', () => {
  // 2026-11-08: 记录正常退出，避免下次启动被误判为异常退出而升级兼容档位。
  // 但 renderer 崩溃后用户选择退出时，runState 已标记 unclean —— 不能覆盖。
  if (
    !runState.stages.some(([stage]) => stage === 'unclean_exit') &&
    !runState.stages.some(([stage]) => stage === 'clean_exit')
  ) {
    runState = markEnded(runState, 'clean', 'quit', new Date().toISOString());
    persistRunState();
  }
  appIsQuitting = true;
  // 退出后排队的请求永远不会被服务，立即拒绝避免悬挂。
  backendReadyQueue.rejectAll(new BackendNotReadyError());
  stopStartupStatusPolling();
  disposePet();
  globalShortcut.unregister(REMOTE_MCP_HOTKEY);
  getGlobalSyncer()?.stop();
  remoteMcp?.dispose();
  remoteMcp = null;
  cleanupUpdateIpc?.();
  cleanupUpdateIpc = null;
  updateScheduler?.stop();
  updateScheduler = null;
  cleanupProviderIpc?.();
  cleanupProviderIpc = null;
  if (agentBrowserHandle) {
    void agentBrowserHandle.close();
    agentBrowserHandle = null;
  }
  void shutdownBackend();
});

app.on('activate', () => {
  // macOS: re-create window when dock icon clicked
  if (BrowserWindow.getAllWindows().length === 0) {
    createMainWindow();
  }
});
