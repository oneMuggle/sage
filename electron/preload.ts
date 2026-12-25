/**
 * Electron preload script — bridges main ↔ renderer with contextIsolation.
 *
 * Exposes `window.electronAPI` to the React frontend via contextBridge,
 * matching the shape frontend code expects from Tauri (invoke + listen).
 *
 * Phase 1 (2026-06-13):
 *   - invoke(cmd, args) → ipcRenderer.invoke('sage:invoke', { cmd, args })
 *   - listen(event, handler) → ipcRenderer.invoke('sage:listen', { event })
 *                              (Phase 2 will replace with proper on/off relay)
 *
 * Security:
 *   - contextIsolation: true  (this preload runs in isolated world)
 *   - nodeIntegration: false  (renderer is plain web page)
 *   - sandbox: false          (Phase 3 Win7 tradeoff; SUID sandbox helper
 *                              unavailable on Win7 without UAC workaround)
 */
import { contextBridge, ipcRenderer, IpcRendererEvent } from 'electron';
import type { RemoteMcpElectronApiBridge, RemoteTunnelState } from '../src/shared/api/remoteMcpApi';
import type { WindowControlsBridge } from '../src/shared/api/windowControlsClient';
import type {
  ArenaTokenElectronApiBridge,
  ArenaTokenStatus,
<<<<<<< HEAD
  ComponentsElectronApiBridge,
=======
>>>>>>> origin/main
  DataDirElectronApiBridge,
  DiagnosticElectronApiBridge,
  FeedbackElectronApiBridge,
  GpuPolicyElectronApiBridge,
  FileElectronApiBridge,
  ImportResult,
  ImportedOfficeFile,
  JournalElectronApiBridge,
  MultiOfficeImportResult,
  OfficeDocType,
  OfficeElectronApiBridge,
  OfficeManagedRef,
  PickedOfficeFile,
  PetConfigBridge,
  PetApiInfoBridge,
  PetCompatStatusBridge,
  PetElectronApiBridge,
  PetPackDeleteResultBridge,
  PetPackExportResultBridge,
  PetPackImportResultBridge,
  PetPackManifestBridge,
  PetSnapshotBridge,
  PreviewElectronApiBridge,
  ProvidersElectronApiBridge,
  PtyElectronApiBridge,
  RescanResult,
  SavedOfficeFile,
  SkillsElectronApiBridge,
  SpecialistPackageExportResult,
  SpecialistPackageImportResult,
  SpecialistsElectronApiBridge,
  UpdateElectronApiBridge,
} from '../src/shared/types/electron-api';
import type {
  JournalFillFromContentRequest,
  JournalFillFromContentResponse,
  JournalGetSpecResponse,
  JournalListSpecsResponse,
  JournalParseTemplateResponse,
  JournalValidateResponse,
} from '../src/shared/api/types';
import type { CheckResult } from './updateManager';
import type { UpdateStateChangedEvent } from './updateIpc';
import type { DataDirMigrateResult, DataDirState } from './dataDirIpc';
import type { GpuPolicyState } from './gpuPolicyIpc';
import type { UpdateChannel, UpdateConfig, UpdateStrategy } from './updateConfig';
import type { UpdateState } from './updateState';
import type { RemoteChangelogResult } from './remoteChangelog';
import type { LogLevel } from '../src/shared/log/levels';

/** UnlistenFn signature mirrors Tauri 2.x for drop-in Phase 2 compatibility. */
export type UnlistenFn = () => void;

const invokeMemory = (cmd: string, args?: Record<string, unknown>) =>
  ipcRenderer.invoke('sage:invoke', { cmd, args: args ?? {} });

const memoryBridge = {
  list: (args?: Record<string, unknown>) => invokeMemory('get_memories', args),
  search: (args: Record<string, unknown>) => invokeMemory('search_memory', args),
  save: (args: Record<string, unknown>) => invokeMemory('save_memory', args),
  delete: (args: Record<string, unknown>) => invokeMemory('delete_memory', args),
  getProfile: () => invokeMemory('get_user_profile'),
  diagnostics: () => invokeMemory('get_memory_diagnostics'),
  /** win7: 记忆事件订阅（SSE 桥）—— 主进程 memoryEvents 通道 */
  subscribe: (handler: (event: unknown) => void) => electronAPI.listen('memory-events', handler),
  createProfile: (args: Record<string, unknown>) => invokeMemory('create_user_profile', args),
  updateProfile: (args: Record<string, unknown>) => invokeMemory('update_user_profile', args),
  deleteProfile: (args: Record<string, unknown>) => invokeMemory('delete_user_profile', args),
  getSummary: (args: Record<string, unknown>) => invokeMemory('get_session_summaries', args),
  getRecentWrites: (args: Record<string, unknown>) =>
    invokeMemory('get_recent_memory_writes', args),
  undoWrite: (args: Record<string, unknown>) => invokeMemory('undo_memory_write', args),
};

const electronAPI = {
  /**
   * Renderer-side log bridge — forwards to main process for file persistence.
   * Fire-and-forget on the renderer side; main applies rate limit + writes NDJSON.
   */
  log(
    level: LogLevel,
    msg: string,
    meta?: Record<string, unknown>,
  ): Promise<{ ok: boolean; reason?: string }> {
    return ipcRenderer.invoke('sage:log:write', { level, msg, meta }) as Promise<{
      ok: boolean;
      reason?: string;
    }>;
  },

  /**
   * Frontend invoke shim — matches `@tauri-apps/api/core` invoke<T>() signature.
   * Phase 2 will replace this entirely; for now it routes through main process.
   */
  invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
    return ipcRenderer.invoke('sage:invoke', { cmd, args: args ?? {} }) as Promise<T>;
  },

  memory: memoryBridge,

  /** P2 应用内浏览器面板（BrowserView，主进程持有）。 */
  browserPanel: {
    show(conversationId?: string): Promise<{ ok: boolean }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'show', conversationId },
      }) as Promise<{ ok: boolean }>;
    },
    hide(): Promise<{ ok: boolean }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'hide' },
      }) as Promise<{ ok: boolean }>;
    },
    setBounds(rect: {
      x: number;
      y: number;
      width: number;
      height: number;
    }): Promise<{ ok: boolean }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'setBounds', rect },
      }) as Promise<{ ok: boolean }>;
    },
    navigate(url: string): Promise<{ ok: boolean }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'navigate', url },
      }) as Promise<{ ok: boolean }>;
    },
    back(): Promise<{ ok: boolean }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'back' },
      }) as Promise<{ ok: boolean }>;
    },
    forward(): Promise<{ ok: boolean }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'forward' },
      }) as Promise<{ ok: boolean }>;
    },
    reload(): Promise<{ ok: boolean }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'reload' },
      }) as Promise<{ ok: boolean }>;
    },
    current(): Promise<{
      url: string;
      title: string;
      canGoBack: boolean;
      canGoForward: boolean;
    }> {
      return ipcRenderer.invoke('sage:invoke', {
        cmd: 'browser_panel',
        args: { action: 'current' },
      }) as Promise<{
        url: string;
        title: string;
        canGoBack: boolean;
        canGoForward: boolean;
      }>;
    },
  },

  /** Authenticated raw backend relay; the local capability stays in main. */
  backendRequest<T>(request: {
    method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
    path: string;
    headers?: Record<string, string>;
    body?: unknown;
    timeoutMs?: number;
    responseType?: 'json' | 'arraybuffer' | 'text';
  }): Promise<T> {
    return ipcRenderer.invoke('sage:backend-request', request) as Promise<T>;
  },

  /**
   * Frontend listen shim — matches `@tauri-apps/api/event` listen<T>() signature.
   *
   * Phase 2 wiring:
   *   1. call ipcRenderer.invoke('sage:listen', { event }) to subscribe in main;
   *      main opens backend NDJSON relay and pushes events via webContents.send
   *   2. receive payloads via ipcRenderer.on(`sage:event:${event}`, (_e, payload) => handler(payload))
   *   3. unlisten() invokes sage:unlisten to abort backend relay + remove listener
   *
   * Streaming callers (e.g. wikiChatStream in api-client/wiki.ts) pass
   * `options.streamId` so the unlisten payload can abort the in-flight
   * backend fetch via the main process's `streamControllers` Map.
   */
  listen<T>(
    event: string,
    handler: (payload: T) => void,
    options?: { streamId?: string },
  ): Promise<UnlistenFn> {
    // Forward subscription request to main; main opens backend relay
    ipcRenderer
      .invoke('sage:listen', { event })
      .catch((e) => console.error(`[preload] listen(${event}) failed:`, e));
    // Local listener so renderer receives relayed events
    const wrapped = (_e: IpcRendererEvent, payload: T) => handler(payload);
    ipcRenderer.on(`sage:event:${event}`, wrapped);
    const unlisten: UnlistenFn = () => {
      ipcRenderer.off(`sage:event:${event}`, wrapped);
      ipcRenderer
        .invoke('sage:unlisten', { event, streamId: options?.streamId })
        .catch(() => undefined);
    };
    return Promise.resolve(unlisten);
  },

  /**
   * Phase 5: Window controls bridge for custom titlebar.
   * Delegates to main process IPC handlers (sage:window-controls:*).
   */
  windowControls: {
    minimize: () => ipcRenderer.invoke('sage:window-controls:minimize'),
    toggleMaximize: () => ipcRenderer.invoke('sage:window-controls:toggle-maximize'),
    close: () => ipcRenderer.invoke('sage:window-controls:close'),
    capturePage: () => ipcRenderer.invoke('sage:window-controls:capture-page') as Promise<string>,
    isMaximized: () => ipcRenderer.invoke('sage:window-controls:is-maximized') as Promise<boolean>,
  } satisfies WindowControlsBridge,

  /**
   * P8 (2026-09-14): 嵌入模型下载桥 —— 委托 main 进程 ipcMain.handle
   * (models:embedder:download / cancel)；进度经 models:embedder:progress
   * 事件（sage:event: 前缀）由 api.listen 订阅。payload 缺省时使用内置
   * EMBEDDER_MODEL_MANIFEST。
   */
  modelDownload: {
    download: (payload?: {
      baseUrl?: string;
      dirName?: string;
      files?: { name: string; sha256: string }[];
    }) => ipcRenderer.invoke('models:embedder:download', payload ?? {}),
    cancel: (dirName: string) => ipcRenderer.invoke('models:embedder:cancel', dirName),
    downloadOcr: () => ipcRenderer.invoke('models:ocr:download', {}),
    cancelOcr: () => ipcRenderer.invoke('models:ocr:cancel', 'rapidocr'),
    resetOcr: () => ipcRenderer.invoke('models:ocr:reset'),
    /** 从本地磁盘导入嵌入模型（打开目录选择对话框）。 */
    importLocal: () => ipcRenderer.invoke('models:embedder:import-local'),
    /** 从本地磁盘导入 OCR 模型（打开目录选择对话框）。 */
    importLocalOcr: () => ipcRenderer.invoke('models:ocr:import-local'),
  },

  /**
   * 离线组件包（.sagepkg）管理桥 —— 委托 main 进程 components:* IPC。
   * 导入/卸载进度经 api.listen('components:progress') 订阅。
   */
  components: {
    list: () => ipcRenderer.invoke('components:list'),
    scan: () => ipcRenderer.invoke('components:scan'),
    pickAndImport: () => ipcRenderer.invoke('components:pick-and-import'),
    importPath: (path: string) => ipcRenderer.invoke('components:import-path', path),
    remove: (id: string) => ipcRenderer.invoke('components:remove', id),
  } satisfies ComponentsElectronApiBridge,

  /**
   * P13 (2026-09-14): sage-file 工作区注册表 —— 渲染端绑定工作区时经此
   * 登记，主进程校验后加入白名单。sage-file:// 协议据此判定文件可读性。
   */
  sageFile: {
    registerRoot: (path: string) =>
      ipcRenderer.invoke('sage-file:register-root', path) as Promise<boolean>,
    unregisterRoot: (path: string) =>
      ipcRenderer.invoke('sage-file:unregister-root', path) as Promise<boolean>,
    // P22 (2026-09-17): 项目级 allowed_paths 注册 —— 与工作区根 OR-组合，
    // 命中任一即放行。register 接收空数组等同清空（保留 key）。
    registerAllowedPaths: (projectId: string, paths: string[]) =>
      ipcRenderer.invoke('sage-file:register-allowed-paths', projectId, paths) as Promise<void>,
    unregisterAllowedPaths: (projectId: string) =>
      ipcRenderer.invoke('sage-file:unregister-allowed-paths', projectId) as Promise<boolean>,
  },

  /**
   * Phase 6 (2026-06-27): Native folder picker for LLM Wiki.
   * Returns absolute path string, or null if user cancelled.
   */
  selectDirectory: (opts: {
    intent: 'create' | 'open';
    defaultPath?: string;
    title?: string;
    buttonLabel?: string;
  }) => ipcRenderer.invoke('sage:dialog:select-directory', opts) as Promise<string | null>,

  /**
   * 2026-10-29: 项目目录操作 —— 渲染层只传 projectId，主进程从后端解析路径。
   */
  project: {
    openFolder: (projectId: string) =>
      ipcRenderer.invoke('project:open-folder', { projectId }) as Promise<
        { success: true } | { error: string }
      >,
    revealFolder: (projectId: string) =>
      ipcRenderer.invoke('project:reveal-folder', { projectId }) as Promise<
        { success: true } | { error: string }
      >,
  },

  /**
   * Open a native single-file picker for Wiki source import.
   * Returns absolute path string, or null if user cancelled.
   */
  selectFile: (opts?: { title?: string; filters?: { name: string; extensions: string[] }[] }) =>
    ipcRenderer.invoke('sage:dialog:select-file', opts) as Promise<string | null>,

  /**
   * live-events P1 附带 (2026-09-07): 审批等待 OS 通知。main 进程经
   * Electron Notification 弹系统通知; 点击聚焦窗口。不支持的平台
   * （Win7 老系统）返回 {ok:false, reason:'unsupported'} 静默降级。
   * P2-Z: requestId 用于协调器按请求去重。
   */
  notifyApproval: (payload: { title?: string; body?: string; requestId?: string }) =>
    ipcRenderer.invoke('sage:notify:approval', payload) as Promise<{
      ok: boolean;
      reason?: string;
    }>,

  /**
   * S8 (round4): 分会话 OS 通知。Renderer 判定"该不该打扰"后触发;
   * 原生 Notification 展示与点击聚焦在 main('sage:session:notify')。
   * P2-Z: kind（done|failed|approval）与 activeSubagents（该会话仍在跑的
   * 子代理数）随载荷传入，供通知协调器做声音档与"子代理在跑抑制父完成"判定。
   */
  notifySession: (payload: {
    sessionId: string;
    title: string;
    body: string;
    kind?: 'done' | 'failed' | 'approval';
    activeSubagents?: number;
  }) =>
    ipcRenderer.invoke('sage:session:notify', payload) as Promise<{
      shown: boolean;
      reason?: string;
    }>,

  /**
   * PR-C (2026-07-02) + T-4b (2026-10-21): Skills load-new bridge.
   * - pickSkillFiles: native multi-select dialog → string[] | null
   * - rescanSkills: POST /api/v1/skills/rescan → RescanResult
   * - importSkills: POST /api/v1/skills/import (multipart) → ImportResult
   * - pickSkillDirectory: native directory picker → string | null (T-4b)
   * - importSkillDirectory: POST /api/v1/skills/import-directory → ImportResult (T-4b)
   *
   * Nested under `skills` (mirrors `windowControls` pattern) so future
   * skills IPC additions group naturally without polluting top-level.
   */
  skills: {
    pickSkillFiles: () => ipcRenderer.invoke('skills:pick-files') as Promise<string[] | null>,
    rescanSkills: () => ipcRenderer.invoke('skills:rescan') as Promise<RescanResult>,
    importSkills: () => ipcRenderer.invoke('skills:import') as Promise<ImportResult>,
    pickSkillDirectory: () => ipcRenderer.invoke('skills:pick-directory') as Promise<string | null>,
    importSkillDirectory: (pickedPath: string) =>
      ipcRenderer.invoke('skills:import-directory', pickedPath) as Promise<ImportResult>,
    // M3: 存储可见性 — 打开真实技能目录 / 在文件管理器中定位某个技能
    openSkillDirectory: () =>
      ipcRenderer.invoke('skills:open-directory') as Promise<{ success: true }>,
    showSkillInFolder: (name: string) =>
      ipcRenderer.invoke('skills:show-in-folder', name) as Promise<{ success: true }>,
    // M4: 导出技能 — name 为空/缺省时批量导出「我的技能」
    exportSkill: (name: string) =>
      ipcRenderer.invoke('skills:export', { name }) as Promise<{ ok: true; path: string } | null>,
    exportMySkills: () =>
      ipcRenderer.invoke('skills:export', {}) as Promise<{ ok: true; path: string } | null>,
  } satisfies SkillsElectronApiBridge,

  /**
   * M1-E: 专家包 (.sage) 导入/导出桥。
   * - importPackage: 原生选择器 + multipart → { id, name } | null（取消）
   * - exportPackage: 二进制下载 + 另存为 → { ok, path } | null（取消）
   */
  specialists: {
    importPackage: () =>
      ipcRenderer.invoke('specialists:import') as Promise<SpecialistPackageImportResult | null>,
    exportPackage: (agentId: string) =>
      ipcRenderer.invoke(
        'specialists:export',
        agentId,
      ) as Promise<SpecialistPackageExportResult | null>,
  } satisfies SpecialistsElectronApiBridge,

  /** Workspace MCP Server (M4): tunnel, emergency stop, copy URL to clipboard. */
  remoteMcp: {
    tunnelState: () => ipcRenderer.invoke('remote-mcp:tunnel-state') as Promise<RemoteTunnelState>,
    startTunnel: () => ipcRenderer.invoke('remote-mcp:tunnel-start') as Promise<RemoteTunnelState>,
    stopTunnel: () => ipcRenderer.invoke('remote-mcp:tunnel-stop') as Promise<RemoteTunnelState>,
    emergencyStop: () =>
      ipcRenderer.invoke('remote-mcp:emergency-stop') as Promise<RemoteTunnelState>,
    copyUrl: (id: string, options?: { public?: boolean }) =>
      ipcRenderer.invoke('remote-mcp:copy-url', id, options) as Promise<boolean>,
  } satisfies RemoteMcpElectronApiBridge,

  /**
   * Arena token window control (P3, plan §5.9/§6.2) — backs the DrawTab
   * token-window status card. start/stop/reload drive the hidden window;
   * pick-proxy switches its exit proxy (credential-less local proxies only).
   */
  arenaToken: {
    status: () => ipcRenderer.invoke('sage:arena-token:status') as Promise<ArenaTokenStatus>,
    start: () => ipcRenderer.invoke('sage:arena-token:start') as Promise<void>,
    stop: () => ipcRenderer.invoke('sage:arena-token:stop') as Promise<void>,
    reload: () => ipcRenderer.invoke('sage:arena-token:reload') as Promise<boolean>,
    pickProxy: (proxyUrl: string | null) =>
      ipcRenderer.invoke('sage:arena-token:pick-proxy', { proxyUrl }) as Promise<void>,
  } satisfies ArenaTokenElectronApiBridge,

  /**
   * Office document bridge (Phase 1.3 + M0 Task 5).
   *
   * Phase 1.3 (2026-07-16): pickOfficeFile / pickSavePath for /office page.
   *
   * M0 Task 5 (2026-07-23): seven new gateway channels backing Chat-native
   * CRUD — atomic import via dialog or drag/drop, token-gated complete /
   * discard lifecycle, native Save As, shell.openPath, shell.showItemInFolder.
   * Source paths are NEVER accepted from the renderer; the bridge
   * reconstructs managed paths from `OfficeManagedRef` tuples.
   */
  office: {
    previewStaging: (workspacePath: string) =>
      ipcRenderer.invoke('office:staging-preview', { workspacePath }) as Promise<
        import('../src/shared/types/electron-api').OfficeStagingReport
      >,
    pickOfficeFile: (docType: OfficeDocType) =>
      ipcRenderer.invoke('office:pick-file', { docType }) as Promise<PickedOfficeFile | null>,
    pickSavePath: (defaultName: string) =>
      ipcRenderer.invoke('office:save-dialog', { defaultName }) as Promise<string | null>,
    pickAndImportOfficeFile: (workspacePath: string, docType: OfficeDocType) =>
      ipcRenderer.invoke('office:pick-and-import', {
        workspacePath,
        docType,
      }) as Promise<ImportedOfficeFile | null>,
    pickAndImportMultiOfficeFiles: (workspacePath: string) =>
      ipcRenderer.invoke('office:pick-and-import-multi', {
        workspacePath,
      }) as Promise<MultiOfficeImportResult>,
    importDroppedOfficeFile: (workspacePath: string, docType: OfficeDocType, sourcePath: string) =>
      ipcRenderer.invoke('office:import-dropped', {
        workspacePath,
        docType,
        sourcePath,
      }) as Promise<ImportedOfficeFile>,
    importDroppedMultiOfficeFiles: (workspacePath: string, sourcePaths: string[]) =>
      ipcRenderer.invoke('office:import-dropped-multi', {
        workspacePath,
        sourcePaths,
      }) as Promise<MultiOfficeImportResult>,
    completeOfficeImport: (importToken: string) =>
      ipcRenderer.invoke('office:complete-import', { importToken }) as Promise<void>,
    discardOfficeImport: (importToken: string) =>
      ipcRenderer.invoke('office:discard-import', { importToken }) as Promise<void>,
    sweepOrphanStaging: (opts: { workspacePath: string; knownDocIds: string[] }) =>
      ipcRenderer.invoke('office:sweep-orphan-staging', opts) as Promise<{ swept: number }>,
    saveOfficeDocumentAs: (ref: OfficeManagedRef) =>
      ipcRenderer.invoke('office:save-as', ref) as Promise<SavedOfficeFile | null>,
    openOfficeDocument: (ref: OfficeManagedRef) =>
      ipcRenderer.invoke('office:open', ref) as Promise<void>,
    showOfficeDocumentInFolder: (ref: OfficeManagedRef) =>
      ipcRenderer.invoke('office:show-in-folder', ref) as Promise<void>,
  } satisfies OfficeElectronApiBridge,

  /**
   * Media bridge (Phase 2, 2026-09-12): multipart upload for chat attachments
   * and binary media fetching for TTS/ASR/image generation.
   */
  media: {
    uploadAttachment: (buffer: ArrayBuffer, filename: string, contentType: string) =>
      ipcRenderer.invoke('media:upload-attachment', { buffer, filename, contentType }) as Promise<{
        media_ref: unknown;
        api_url: string;
      }>,
    getMediaBlobUrl: (apiUrl: string) =>
      ipcRenderer.invoke('sage:backend-request', {
        method: 'GET',
        path: apiUrl,
        responseType: 'arraybuffer',
      }) as Promise<ArrayBuffer>,
  },

  /**
   * Journal template bridge (Task 7, 2026-09-10): parses .doc/.docx
   * journal templates into structured JournalSpec, lists saved specs,
   * fetches one by id, validates existing papers against a spec, and
   * fills papers from structured content. LLM tool wiring is handled
   * separately via chat-driven `office_journal_generate_article`.
   */
  journal: {
    parseTemplate: (filePath: string) =>
      // 2026-09 修复: 这些裸 ipcMain channel 从未注册(实现走 sage:invoke 的
      // COMMAND_ROUTES → HTTP), 一调用必 rejects 'No handler registered'。
      ipcRenderer.invoke('sage:invoke', {
        cmd: 'office_journal_parse_template',
        args: { file_path: filePath },
      }) as Promise<JournalParseTemplateResponse>,
    listSpecs: () =>
      ipcRenderer.invoke('sage:invoke', {
        cmd: 'office_journal_list_specs',
        args: {},
      }) as Promise<JournalListSpecsResponse>,
    getSpec: (specId: string) =>
      ipcRenderer.invoke('sage:invoke', {
        cmd: 'office_journal_get_spec',
        args: { spec_id: specId },
      }) as Promise<JournalGetSpecResponse>,
    validate: (args: { spec_id?: string; file_path?: string }) =>
      ipcRenderer.invoke('sage:invoke', {
        cmd: 'office_journal_validate',
        args,
      }) as Promise<JournalValidateResponse>,
    fillFromContent: (req: JournalFillFromContentRequest) =>
      ipcRenderer.invoke('sage:invoke', {
        cmd: 'office_journal_fill_from_content',
        args: req,
      }) as Promise<JournalFillFromContentResponse>,
  } satisfies JournalElectronApiBridge,

  dataDir: {
    getState: () => ipcRenderer.invoke('data-dir:get-state') as Promise<DataDirState>,
    migrate: (targetDir: string) =>
      ipcRenderer.invoke('data-dir:migrate', { targetDir }) as Promise<DataDirMigrateResult>,
    relaunch: () => ipcRenderer.invoke('data-dir:relaunch') as Promise<{ ok: boolean }>,
  } satisfies DataDirElectronApiBridge,

  /** GPU 策略（2026-12-23，§247）—— 设置页读取/写入持久化偏好（下次启动生效）。 */
  gpuPolicy: {
    getState: () => ipcRenderer.invoke('gpu-policy:get-state') as Promise<GpuPolicyState>,
    setEnabled: (enabled: boolean | null) =>
      ipcRenderer.invoke('gpu-policy:set-enabled', { enabled }) as Promise<GpuPolicyState>,
    relaunch: () => ipcRenderer.invoke('gpu-policy:relaunch') as Promise<{ ok: boolean }>,
  } satisfies GpuPolicyElectronApiBridge,

  updates: {
    check: () => ipcRenderer.invoke('update:check') as Promise<CheckResult>,
    download: () => ipcRenderer.invoke('update:download') as Promise<void>,
    install: () => ipcRenderer.invoke('update:install') as Promise<void>,
    rollback: (reason?: string) => ipcRenderer.invoke('update:rollback', reason) as Promise<void>,
    canRollback: () =>
      ipcRenderer.invoke('update:can-rollback') as Promise<{ allowed: boolean; reason?: string }>,
    setStrategy: (strategy: UpdateStrategy) =>
      ipcRenderer.invoke('update:set-strategy', strategy) as Promise<void>,
    getConfig: () => ipcRenderer.invoke('update:get-config') as Promise<UpdateConfig>,
    setChannel: (channel: UpdateChannel) =>
      ipcRenderer.invoke('update:set-channel', channel) as Promise<void>,
    setConfigPatch: (patch: Partial<UpdateConfig>) =>
      ipcRenderer.invoke('update:set-config-patch', patch) as Promise<UpdateConfig>,
    getState: () => ipcRenderer.invoke('update:get-state') as Promise<UpdateState>,
    checkWith: (providerId: string, channel?: string) =>
      ipcRenderer.invoke('update:check-with', {
        providerId,
        channel,
      }) as Promise<CheckResult | null>,
    onStateChanged: (handler: (payload: UpdateStateChangedEvent) => void): UnlistenFn => {
      const listener = (_event: IpcRendererEvent, payload: UpdateStateChangedEvent) =>
        handler(payload);
      ipcRenderer.on('update:state-changed', listener);
      return () => ipcRenderer.off('update:state-changed', listener);
    },
  } satisfies UpdateElectronApiBridge,

  /**
   * 用户反馈系统 (2026-10-29): 管理员转发 URL + 共享密钥 + 双向会话。
   *
   * 通道在 electron/feedback/feedbackIpc.ts 注册（registerFeedbackIpc）：
   *   feedback:config:get / feedback:config:set / feedback:sync-now /
   *   feedback:attachment:upload
   *
   * 共享密钥由 main 侧 safeStorage 加密后落 electron-store，renderer
   * 永远拿不到明文回读（getConfig 只返回 hasSecret 布尔）。
   */
  feedback: {
    getConfig: () =>
      ipcRenderer.invoke('feedback:config:get') as Promise<{
        managerUrl: string;
        hasSecret: boolean;
        installationUuid: string;
        configured: boolean;
        includeDiagnostics: boolean;
      }>,
    setConfig: (patch: {
      managerUrl?: string;
      sharedSecret?: string;
      includeDiagnostics?: boolean;
    }) =>
      ipcRenderer.invoke('feedback:config:set', patch) as Promise<{
        ok: true;
        managerUrl: string;
        hasSecret: boolean;
        installationUuid: string;
        configured: boolean;
        includeDiagnostics: boolean;
      }>,
    syncNow: () =>
      ipcRenderer.invoke('feedback:sync-now') as Promise<{
        submitted: number;
        received: number;
        errors: number;
      }>,
    uploadAttachment: (payload: {
      conversationId: string;
      filename: string;
      mimeType: string;
      dataBase64: string;
    }) =>
      ipcRenderer.invoke('feedback:attachment:upload', payload) as Promise<{
        id: string;
        conversation_id: string;
      }>,
  } satisfies FeedbackElectronApiBridge,

  /**
   * Phase 2 (2026-09-10): Provider management bridge for the Settings UI.
   * Token fields are masked in IPC responses by providerIpc.maskToken(); the
   * renderer therefore sees `config.token: '***masked***'` when present.
   *
   * Channels wired in electron/update/providerIpc.ts:
   *   provider:list, provider:get, provider:add, provider:update,
   *   provider:remove, provider:set-default, provider:test
   */
  providers: {
    list: () =>
      ipcRenderer.invoke('provider:list') as Promise<
        Array<{
          id: string;
          type: 'github' | 'gitee' | 'gitlab' | 'generic-http';
          displayName: string;
          enabled: boolean;
          isDefault: boolean;
          config: Record<string, unknown>;
        }>
      >,
    get: (id: string) =>
      ipcRenderer.invoke('provider:get', { id }) as Promise<{
        id: string;
        type: 'github' | 'gitee' | 'gitlab' | 'generic-http';
        displayName: string;
        enabled: boolean;
        isDefault: boolean;
        config: Record<string, unknown>;
      } | null>,
    add: (cfg: {
      type: 'github' | 'gitee' | 'gitlab' | 'generic-http';
      displayName: string;
      enabled: boolean;
      isDefault: boolean;
      config: Record<string, unknown>;
    }) => ipcRenderer.invoke('provider:add', cfg) as Promise<{ id: string }>,
    update: (
      id: string,
      patch: Partial<{
        displayName: string;
        enabled: boolean;
        isDefault: boolean;
        config: Record<string, unknown>;
      }>,
    ) => ipcRenderer.invoke('provider:update', { id, patch }) as Promise<{ ok: boolean }>,
    remove: (id: string) =>
      ipcRenderer.invoke('provider:remove', { id }) as Promise<{ ok: boolean }>,
    setDefault: (id: string) =>
      ipcRenderer.invoke('provider:set-default', { id }) as Promise<{ ok: boolean }>,
    test: (id: string) =>
      ipcRenderer.invoke('provider:test', { id }) as Promise<{
        ok: boolean;
        latencyMs: number;
        error?: string;
      }>,
  } satisfies ProvidersElectronApiBridge,

  /**
   * Task 10 (2026-09-11): Diagnostic export bridge for LLM trace bundles.
   *
   * - exportBundle: opens native save dialog, writes a zip archive with
   *   LLM request/response traces + system metadata. Resolves to
   *   { ok: true, path } on success or { ok: false, code, error } on failure.
   * - preview: returns a summary of the trace dataset (count, timestamp
   *   range, sample URLs, format version) without triggering export.
   *
   * Backed by `diagnostic:export` and `diagnostic:preview` IPC channels
   * registered in electron/main.ts.
   */
  diagnostic: {
    exportBundle: (opts: { includePrompts: boolean; includeHostname: boolean }) =>
      ipcRenderer.invoke('diagnostic:export', opts) as Promise<
        { ok: true; path: string } | { ok: false; code: string; error: string }
      >,
    preview: () =>
      ipcRenderer.invoke('diagnostic:preview') as Promise<{
        count: number;
        oldestTs: string | null;
        newestTs: string | null;
        sampleUrls: string[];
        version: string;
      }>,
  } satisfies DiagnosticElectronApiBridge,

  /**
   * T13 (2026-07-02): Log management bridge — Diagnostics card on Settings page.
   */
  listLogFiles(): Promise<Array<{ name: string; sizeBytes: number; mtimeMs: number }>> {
    return ipcRenderer.invoke('sage:log:list-files') as Promise<
      Array<{ name: string; sizeBytes: number; mtimeMs: number }>
    >;
  },
  openLogDir(): Promise<string> {
    return ipcRenderer.invoke('sage:log:open-dir') as Promise<string>;
  },
  copyLogPath(): Promise<string> {
    return ipcRenderer.invoke('sage:log:copy-path') as Promise<string>;
  },
  cleanupLogs(): Promise<{ removed: number }> {
    return ipcRenderer.invoke('sage:log:cleanup') as Promise<{ removed: number }>;
  },
  setLogLevel(level: LogLevel): Promise<{ ok: true }> {
    return ipcRenderer.invoke('sage:log:set-level', { level }) as Promise<{ ok: true }>;
  },
  getLogLevel(): Promise<LogLevel> {
    return ipcRenderer.invoke('sage:log:get-level') as Promise<LogLevel>;
  },

  /**
   * Demo mode toggle (2026-08-27): 用户在 Settings → 通用 开关调用.
   * 写入 <userData>/sage-demo-mode.json, 下次启动 main 进程时读取生效.
   * 返回 { ok: boolean, error?: string } — 失败时由 renderer 决定是否 toast.
   */
  resetDemoMode(): Promise<{ ok: boolean; error?: string }> {
    return ipcRenderer.invoke('sage:demo-mode:set', { demoMode: false }) as Promise<{
      ok: boolean;
      error?: string;
    }>;
  },

  setDemoMode(demoMode: boolean): Promise<{ ok: boolean; error?: string }> {
    return ipcRenderer.invoke('sage:demo-mode:set', { demoMode }) as Promise<{
      ok: boolean;
      error?: string;
    }>;
  },

  /** E-2 (round5 批次 C/E): 读取「关闭即隐藏到托盘」偏好。 */
  getCloseToTray(): Promise<{ enabled: boolean }> {
    return ipcRenderer.invoke('sage:close-to-tray:get') as Promise<{ enabled: boolean }>;
  },

  /** E-2: 写入「关闭即隐藏到托盘」偏好。 */
  setCloseToTray(enabled: boolean): Promise<{ ok: boolean; enabled: boolean }> {
    return ipcRenderer.invoke('sage:close-to-tray:set', { enabled }) as Promise<{
      ok: boolean;
      enabled: boolean;
    }>;
  },

  /** 2026-11-05: 通知偏好读取（总开关 + 后台任务通知 + 闲时任务通知 + Webhook）。 */
  getNotificationPrefs(): Promise<{
    enabled: boolean;
    backgroundTasks: boolean;
    offPeakTasks: boolean;
    quietHoursEnabled: boolean;
    webhookUrl: string;
    slackWebhookUrl: string;
    webhookSecret: string;
  }> {
    return ipcRenderer.invoke('sage:notification-prefs:get') as Promise<{
      enabled: boolean;
      backgroundTasks: boolean;
      offPeakTasks: boolean;
      quietHoursEnabled: boolean;
      webhookUrl: string;
      slackWebhookUrl: string;
      webhookSecret: string;
    }>;
  },

  /** 2026-11-05: 通知偏好写入（主进程落 JSON）。 */
  setNotificationPrefs(prefs: {
    enabled: boolean;
    backgroundTasks: boolean;
    offPeakTasks?: boolean;
    quietHoursEnabled?: boolean;
    webhookUrl?: string;
    slackWebhookUrl?: string;
    webhookSecret?: string;
  }): Promise<{
    ok: boolean;
    enabled: boolean;
    backgroundTasks: boolean;
    offPeakTasks: boolean;
    quietHoursEnabled: boolean;
    webhookUrl: string;
    slackWebhookUrl: string;
    webhookSecret: string;
  }> {
    return ipcRenderer.invoke('sage:notification-prefs:set', prefs) as Promise<{
      ok: boolean;
      enabled: boolean;
      backgroundTasks: boolean;
      offPeakTasks: boolean;
      quietHoursEnabled: boolean;
      webhookUrl: string;
      slackWebhookUrl: string;
      webhookSecret: string;
    }>;
  },

  /** 2026-11-05: 任务栏注意力提示（等待审批时闪烁 / macOS dock badge）。 */
  setTaskbarAttention(input: {
    awaitingApproval?: number;
    failed?: number;
    completed?: number;
  }): Promise<boolean> {
    return ipcRenderer.invoke('sage:notify:set-attention', input) as Promise<boolean>;
  },

  /**
   * 日志时区 (2026-09-17): 用户在 Settings → 通用 下拉框选择.
   * 写入 <userData>/sage-log-timezone.json, 同时更新 main 进程 logger 时区.
   * 返回 { ok: boolean, error?: string } — 失败时由 renderer 决定是否 toast.
   */
  getLogTimezone(): Promise<{ logTimezone: string }> {
    return ipcRenderer.invoke('sage:log-timezone:get') as Promise<{ logTimezone: string }>;
  },

  setLogTimezone(logTimezone: string): Promise<{ ok: boolean; error?: string }> {
    return ipcRenderer.invoke('sage:log-timezone:set', { logTimezone }) as Promise<{
      ok: boolean;
      error?: string;
    }>;
  },

  /** 演示模式同步标志 (2026-08-27): main 经 additionalArguments 注入 --sage-demo-mode=1
   *  （settings store 首屏前未加载，isDemoMode() 优先读它避免竞态）。 */
  demoMode: process.argv.includes('--sage-demo-mode=1'),
  /** 2026-12-24 (§248): 渲染性能档 — 内联字面量（sandboxed preload 不能相对 require；与 rendererPerfTier.ts 一致性有测试守护）。 */
  perfTier: process.argv.includes('--sage-perf-tier=software') ? 'software' : 'hardware',

  /**
   * P2-3.11 (2026-09-13): Artifacts 独立窗口。
   * 双击 Artifact → 弹出独立 BrowserWindow 展示 HTML 内容。
   * 仅支持 kind === 'html';其他类型返回 {ok:false, reason:'unsupported'}。
   */
  openArtifactWindow: (artifact: { id: string; name: string; kind: string; path: string }) =>
    ipcRenderer.invoke('sage:artifact-window:open', artifact) as Promise<{
      ok: boolean;
      reason?: string;
    }>,

  /**
   * Help system API (2026-09-13): 读取用户手册文档。
   */
  helpAPI: {
    readUserManual: (filename: string): Promise<string> =>
      ipcRenderer.invoke('sage:help:read-user-manual', filename) as Promise<string>,
    prefetch: (filename: string): Promise<void> =>
      ipcRenderer.invoke('sage:help:prefetch', filename) as Promise<void>,
  },

  /**
   * Changelog API (2026-09-13): 读取 CHANGELOG.md。
   * Extended (2026-11-30): 支持用户友好的 release-notes 读取。
   */
  changelogAPI: {
    read: (): Promise<string> => ipcRenderer.invoke('sage:changelog:read') as Promise<string>,
    // 2026-12-22: 远端 CHANGELOG 拉取（缓存/本地兜底见返回的 source 字段）。
    // force=true（手动刷新）跳过主进程 6h TTL 短路。
    readRemote: (force?: boolean): Promise<RemoteChangelogResult> =>
      ipcRenderer.invoke(
        'sage:changelog:read-remote',
        force ? { force: true } : undefined,
      ) as Promise<RemoteChangelogResult>,
    readReleaseNotes: (version: string): Promise<string | null> =>
      ipcRenderer.invoke('sage:changelog:read-release-notes', version) as Promise<string | null>,
    listReleaseNotes: (): Promise<string[]> =>
      ipcRenderer.invoke('sage:changelog:list-release-notes') as Promise<string[]>,
  },

  /**
   * Phase 3 (2026-09-25): 终端面板 PTY 桥。
   * 在 Electron 主进程管理 node-pty 子进程，renderer 通过此桥发送输入/接收输出。
   * onData / onExit 使用 ipcRenderer.on 监听 main 转发的 PTY 事件。
   */
  pty: {
    create: (opts?: { cols?: number; rows?: number; cwd?: string; shell?: string }) =>
      ipcRenderer.invoke('pty:create', opts ?? {}) as Promise<{ id: string } | { error: string }>,
    write: (opts: { id: string; data: string }) =>
      ipcRenderer.invoke('pty:write', opts) as Promise<void>,
    resize: (opts: { id: string; cols: number; rows: number }) =>
      ipcRenderer.invoke('pty:resize', opts) as Promise<void>,
    destroy: (opts: { id: string }) => ipcRenderer.invoke('pty:destroy', opts) as Promise<void>,
    onData: (handler: (payload: { id: string; data: string }) => void): UnlistenFn => {
      const listener = (_e: IpcRendererEvent, payload: { id: string; data: string }) =>
        handler(payload);
      ipcRenderer.on('pty:data', listener);
      return () => ipcRenderer.off('pty:data', listener);
    },
    onExit: (handler: (payload: { id: string; exitCode: number }) => void): UnlistenFn => {
      const listener = (_e: IpcRendererEvent, payload: { id: string; exitCode: number }) =>
        handler(payload);
      ipcRenderer.on('pty:exit', listener);
      return () => ipcRenderer.off('pty:exit', listener);
    },
  } satisfies PtyElectronApiBridge,

  /**
   * Phase 4 (2026-09-25): 文件操作桥 — 用系统默认编辑器打开变更文件。
   * IPC 到主进程 file:open-in-editor handler，该 handler 查询后端
   * 获取工作区根目录，拼接绝对路径后调用 shell.openPath。
   */
  file: {
    openInEditor: (sessionId: string, path: string) =>
      ipcRenderer.invoke('file:open-in-editor', {
        sessionId,
        path,
      }) as Promise<{ success: true } | { error: string }>,
  } satisfies FileElectronApiBridge,

  /**
   * Desktop pet bridge (2026-10-30): the pet window is not a trusted
   * `sage:invoke` renderer; this narrow bridge carries state/config and
   * a few whitelisted actions. Main validates the sender window.
   */
  pet: {
    getConfig: () => ipcRenderer.invoke('pet:get-config') as Promise<PetConfigBridge>,
    setConfig: (patch) => ipcRenderer.invoke('pet:set-config', patch) as Promise<PetConfigBridge>,
    getCompatStatus: () =>
      ipcRenderer.invoke('pet:get-compat-status') as Promise<PetCompatStatusBridge>,
    getState: () => ipcRenderer.invoke('pet:get-state') as Promise<PetSnapshotBridge>,
    getStates: () =>
      ipcRenderer.invoke('pet:get-states') as Promise<Record<string, PetSnapshotBridge>>,
    onStates: (handler: (states: Record<string, PetSnapshotBridge>) => void): UnlistenFn => {
      const listener = (_e: IpcRendererEvent, payload: Record<string, PetSnapshotBridge>) =>
        handler(payload);
      ipcRenderer.on('pet:states', listener);
      return () => ipcRenderer.off('pet:states', listener);
    },
    onState: (handler: (snapshot: PetSnapshotBridge) => void): UnlistenFn => {
      const listener = (_e: IpcRendererEvent, payload: PetSnapshotBridge) => handler(payload);
      ipcRenderer.on('pet:state', listener);
      return () => ipcRenderer.off('pet:state', listener);
    },
    onConfig: (handler: (config: PetConfigBridge) => void): UnlistenFn => {
      const listener = (_e: IpcRendererEvent, payload: PetConfigBridge) => handler(payload);
      ipcRenderer.on('pet:config', listener);
      return () => ipcRenderer.off('pet:config', listener);
    },
    ready: () => {
      ipcRenderer.send('pet:ready');
    },
    openSession: (sessionId) => {
      ipcRenderer.send('pet:open-session', { sessionId });
    },
    reportFocusSession: (sessionId: string | null) => {
      ipcRenderer.send('pet:focus-session', { sessionId });
    },
    pinSession: (sessionId: string | null) => {
      ipcRenderer.send('pet:pin-session', { sessionId });
    },
    cycleFocus: () => {
      ipcRenderer.send('pet:cycle-focus');
    },
    openSettings: () => {
      ipcRenderer.send('pet:open-settings');
    },
    showMenu: () => {
      ipcRenderer.send('pet:show-menu');
    },
    dragStart: () => {
      ipcRenderer.send('pet:drag-start');
    },
    dragMove: () => {
      ipcRenderer.send('pet:drag-move');
    },
    dragEnd: () => {
      ipcRenderer.send('pet:drag-end');
    },
    resetPosition: () => {
      ipcRenderer.send('pet:reset-position');
    },
    setPanel: (open: boolean) => {
      ipcRenderer.send('pet:set-panel', { open });
    },
    togglePanel: () => {
      ipcRenderer.send('pet:toggle-panel');
    },
    pat: () => {
      ipcRenderer.send('pet:pat');
    },
    reportTasks: (tasks) => {
      ipcRenderer.send('pet:report-tasks', tasks);
    },
    hide: () => {
      ipcRenderer.send('pet:hide');
    },
    listPacks: () => ipcRenderer.invoke('pet:list-packs') as Promise<PetPackManifestBridge[]>,
    getApiInfo: () => ipcRenderer.invoke('pet:api-info') as Promise<PetApiInfoBridge>,
    importPack: () => ipcRenderer.invoke('pet:import-pack') as Promise<PetPackImportResultBridge>,
    exportPack: (id) =>
      ipcRenderer.invoke('pet:export-pack', { id }) as Promise<PetPackExportResultBridge>,
    deletePack: (id) =>
      ipcRenderer.invoke('pet:delete-pack', { id }) as Promise<PetPackDeleteResultBridge>,
  } satisfies PetElectronApiBridge,

  /**
   * HTML 预览独立源桥（2026-11-04）—— 渲染层投递 HTML，主进程发布到
   * `sage-preview://<id>/index.html` 供 iframe 加载，绕过父文档 CSP。
   * Web 端 / 测试环境没有此桥 → 渲染层透明退回 srcDoc 内联预览。
   */
  preview: {
    publish: (html: string) =>
      ipcRenderer.invoke('preview:publish', html) as Promise<{ id: string; url: string }>,
    revoke: (id: string) => ipcRenderer.invoke('preview:revoke', id) as Promise<boolean>,
  } satisfies PreviewElectronApiBridge,

  /**
   * 开发期右键「检查元素」—— 仅非打包环境主进程会执行（见 electron/main.ts）。
   * 渲染层自绘菜单无法交给 Chromium 默认处理，故按坐标走 IPC。
   */
  devtools: {
    inspectAt: (x: number, y: number) => {
      ipcRenderer.send('sage:devtools:inspect', { x, y });
    },
  },

  /**
   * P2 (2026-10-19): detected project root from startup cwd.
   * Used as fallback auto-bind target for new sessions.
   */
  getDetectedProjectRoot(): Promise<string | null> {
    return ipcRenderer.invoke('sage:get-detected-project-root') as Promise<string | null>;
  },

  /**
   * 2026-11-08: 启动看门狗 —— renderer 心跳与首帧上报。
   * 主进程据此区分「前端崩溃」与「未崩溃但白屏」，并写入诊断 journal。
   */
  sendHeartbeat(): void {
    ipcRenderer.send('sage:heartbeat');
  },
  notifyFirstPaint(): void {
    ipcRenderer.send('sage:boot:first-paint');
  },
  /**
   * 启动竞态修复：查询后端 lifecycle 快照。
   * `backend:starting` 事件通常早于 renderer 订阅，挂载时改用此快照兜底。
   */
  getBackendLifecycle(): Promise<{ lifecycle: string; generation: number | null }> {
    return ipcRenderer.invoke('sage:backend-lifecycle') as Promise<{
      lifecycle: string;
      generation: number | null;
    }>;
  },
  /** 启动阶段埋点 → 主进程写 last-run.json 启动瀑布（白名单校验）。 */
  reportBootStage(stage: 'sessions_loaded' | 'messages_loaded' | 'settings_loaded'): void {
    ipcRenderer.send('sage:boot:stage', stage);
  },
  /**
   * Progressive readiness：最近一次 /health/ready 快照（事件先于订阅时兜底）。
   * 事件通道为 `backend:startup-status`。
   */
  getBackendStartupStatus(): Promise<unknown | null> {
    return ipcRenderer.invoke('sage:backend-startup-status') as Promise<unknown | null>;
  },
};

const isPetWindow = process.argv.includes('--sage-pet-window=1');

contextBridge.exposeInMainWorld(
  'electronAPI',
  isPetWindow ? { pet: electronAPI.pet } : electronAPI,
);

// Type augmentation for the renderer side (auto-imported by src/lib/electronApi.d.ts)
export type ElectronAPI = typeof electronAPI;
