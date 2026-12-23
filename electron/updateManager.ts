import { app, BrowserWindow } from 'electron';
import { autoUpdater } from 'electron-updater';
import * as fs from 'fs/promises';
import * as fssync from 'fs';
import * as path from 'path';
import * as crypto from 'crypto';
import { StateManager } from './updateState';
import type { UpdateState } from './updateState';
import { ConfigManager } from './updateConfig';
import type { UpdateChannel, UpdateConfig, UpdateStrategy } from './updateConfig';
import { LauncherHealthChecker } from './updateHealthChecker';
import { fetchUpdate as fetchCompat, updateDeploymentMode } from './update/request';
// Task 1.7: pluggable update provider wiring.
import type { UpdateProvider, NormalisedRelease } from './update/providers/base';
import type { ProviderRegistry } from './update/providers/registry';
import type { ProviderStore } from './update/providerStore';
import { BUILTIN_GITHUB_CONFIG } from './update/featureFlag';
import { createGithubReleasesProvider } from './update/providers/github';
import { logger } from './logger';
import { clearRunOnce, registerRunOnceCommand } from './update/runOnce';
import type { ChildProcess } from 'child_process';

/**
 * Resolve once the detached installer has actually started, reject when it
 * could not be spawned (missing file, EACCES, ...).
 *
 * Do NOT wait for `exit`: the installer closes this process before it finishes
 * copying files, so an exit-based await would deadlock the updater.
 */
function waitForInstallerSpawn(installer: ChildProcess): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    installer.once('spawn', () => resolve());
    installer.once('error', reject);
  });
}

export interface CheckResult {
  updateAvailable: boolean;
  version?: string;
  releaseNotes?: string;
  downloadUrl?: string;
  /** Provider/legacy check failure message — surfaced to the settings UI. */
  error?: string;
}

interface SemVer {
  major: string;
  minor: string;
  patch: string;
  prerelease: string[];
}

interface UpdateFile {
  filename: string;
  url: string;
  sha512: string;
  size: number;
  signature: string;
}

interface UpdateManifest {
  version: string;
  min_upgradable_version: string;
  release_notes?: string;
  files: Record<string, UpdateFile>;
}

export interface UpdaterBoundary {
  setFeedURL(options: { provider: 'generic'; url: string; channel: string }): void;
  checkForUpdates(): Promise<unknown>;
  downloadUpdate(): Promise<string[]>;
  quitAndInstall(): void;
  on(event: 'download-progress', listener: (event: { percent: number }) => void): void;
  off(event: 'download-progress', listener: (event: { percent: number }) => void): void;
}

interface UpdaterCheckResult {
  updateInfo?: {
    version?: string;
    files?: Array<{
      url?: string;
      sha512?: string;
      size?: number;
    }>;
  };
}

interface CheckedUpdate {
  version: string;
  fileUrl: string;
  filename: string;
  sha512: string;
  size: number;
  signature: string;
  channel: string;
}

interface PreparedUpgradeInfo {
  version: string;
  installDir: string;
  prevDir: string;
  wasRenamed: boolean;
}

/**
 * Task 1.7: constructor options for the provider-injected path.
 * The old positional `UpdaterBoundary` arg is still accepted for backward
 * compatibility with existing tests and `electron/main.ts` callers.
 */
export interface UpdateManagerOptions {
  updater?: UpdaterBoundary;
  providerStore?: ProviderStore;
  providerRegistry?: ProviderRegistry;
}

const UPDATE_SIGNING_PUBLIC_KEY = `-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA28+4qGf6PSfwqA97ST5x
+3MW1Udtg9UJDB2gL5CP55tRM2kMg3qFkk3bY548BgJsAVEZxRyE+jS6cS4sTKEK
+6I3cwt67NDUqefXstGiEqj+h8PqdXXMwaXO7aaL9WwNA1f49vtfsyOcbaUbPicG
uyJ2efXQYXFNg0eSvRNgbH4CKiz1jL0EWkONwY5T2m6xX/aK9o8hR5KW3E42gAFE
8KVCn4tpqhJDRzPbsTLqvkE9HeiszzLloOrYpD1FtG8l9kYOEtdgwJRnHxj5S4Tx
eL4qD6nEtJM2cWF6FbYrVWSf6MrUkOtGERYRjad0jgfd0fqk0V7zgR5uFgFbvyKV
5QIDAQAB
-----END PUBLIC KEY-----`;

const SEMVER_PATTERN =
  /^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/;

export class UpdateManager {
  private startupFailurePromise: Promise<boolean> | null = null;
  private stateManager: StateManager;
  private configManager: ConfigManager;
  private updater: UpdaterBoundary;
  private lastCheckedUpdate: CheckedUpdate | null = null;
  private lastCheckedReleaseNotes: string | undefined = undefined;
  private stateChangeListeners: Array<(state: UpdateState) => void> = [];
  /** 2026-12-22: config mutation listeners (scheduler reschedule hook). */
  private configChangeListeners: Array<() => void> = [];
  private automaticUpdateInProgress = false;
  private checkPromise: Promise<CheckResult> | null = null;
  // Task 1.7: pluggable provider injection.
  private deps: {
    providerStore?: ProviderStore;
    providerRegistry?: ProviderRegistry;
  } = {};
  /** Resolved active provider. null until `init()` runs successfully. */
  private activeProvider: UpdateProvider | null = null;
  /** Cached normalised release from the last successful active-provider check. */
  private lastNormalisedRelease: NormalisedRelease | null = null;
  /** 2026-09 修复: provider 下载的安装包落点 (userData 管理目录), installUpdate 用 */
  private providerInstallerPath: string | null = null;

  constructor(
    optionsOrUpdater:
      | UpdateManagerOptions
      | UpdaterBoundary = autoUpdater as unknown as UpdaterBoundary,
  ) {
    // Backward-compat: old callers do `new UpdateManager(updaterBoundary)`,
    // new callers do `new UpdateManager({ providerStore, providerRegistry })`.
    // Detect by duck-typing the old UpdaterBoundary shape (`setFeedURL`).
    if (
      optionsOrUpdater &&
      typeof optionsOrUpdater === 'object' &&
      'setFeedURL' in (optionsOrUpdater as object)
    ) {
      this.updater = optionsOrUpdater as UpdaterBoundary;
    } else {
      const opts = (optionsOrUpdater ?? {}) as UpdateManagerOptions;
      this.deps = {
        providerStore: opts.providerStore,
        providerRegistry: opts.providerRegistry,
      };
      this.updater = opts.updater ?? (autoUpdater as unknown as UpdaterBoundary);
    }
    this.stateManager = new StateManager();
    this.configManager = new ConfigManager();
  }

  /**
   * Task 1.7: initialise the active provider from the provider store.
   *
   * If the user has configured a default provider, build it via the registry.
   * Otherwise fall back to the built-in GitHub provider (oneMuggle/sage) so
   * the app keeps working without any user configuration.
   *
   * Must be called once after construction (and after app.isReady, so electron-
   * store has a writable userData directory) before `checkForUpdates()` or
   * `downloadUpdate()` are invoked via the provider path.
   */
  async init(): Promise<void> {
    if (!this.deps.providerStore || !this.deps.providerRegistry) {
      // Old-style construction (only updater supplied). No provider system
      // wired up — keep legacy fetch+electron-updater path active.
      return;
    }
    const list = await this.deps.providerStore.list();
    const def = list.find((c) => c.isDefault && c.enabled);
    if (def) {
      this.activeProvider = this.deps.providerRegistry.build(def);
      logger.info(`active provider = user-configured ${def.displayName} (${def.type})`);
    } else {
      this.activeProvider = createGithubReleasesProvider({
        id: BUILTIN_GITHUB_CONFIG.id,
        displayName: BUILTIN_GITHUB_CONFIG.displayName,
        config: BUILTIN_GITHUB_CONFIG.config,
      });
      logger.warn('No user default provider, falling back to built-in GitHub (oneMuggle/sage)');
    }
  }

  /**
   * Task 1.8 (preflight): switch the active provider at runtime.
   *
   * Builds the named provider, demotes any existing default, and promotes the
   * target. Throws if the id is unknown or disabled.
   */
  async switchProvider(id: string): Promise<void> {
    if (!this.deps.providerStore || !this.deps.providerRegistry) {
      throw new Error('Provider system not initialised');
    }
    const cfg = await this.deps.providerStore.get(id);
    if (!cfg || !cfg.enabled) {
      throw new Error(`Provider not found or disabled: ${id}`);
    }
    this.activeProvider = this.deps.providerRegistry.build(cfg);
    const all = await this.deps.providerStore.list();
    for (const c of all) {
      if (c.id !== id && c.isDefault) {
        await this.deps.providerStore.update(c.id, { isDefault: false });
      }
    }
    await this.deps.providerStore.update(id, { isDefault: true });
    logger.info(`Switched active provider to ${cfg.displayName} (${cfg.type})`);
  }

  /**
   * Task 1.8 (preflight): ping a named provider without mutating activeProvider.
   * Builds a transient provider from store config and invokes `ping()`.
   */
  async pingProvider(id: string): Promise<{ ok: boolean; latencyMs: number; error?: string }> {
    if (!this.deps.providerStore || !this.deps.providerRegistry) {
      throw new Error('Provider system not initialised');
    }
    const cfg = await this.deps.providerStore.get(id);
    if (!cfg) {
      throw new Error(`Provider not found: ${id}`);
    }
    const tmp = this.deps.providerRegistry.build(cfg);
    return tmp.ping();
  }

  /**
   * Task 1.8 (preflight): check a named provider for updates without mutating
   * activeProvider. Builds a transient provider and invokes `checkForUpdates()`.
   */
  async checkWithProvider(
    id: string,
    channel: string = 'stable',
  ): Promise<NormalisedRelease | null> {
    if (!this.deps.providerStore || !this.deps.providerRegistry) {
      throw new Error('Provider system not initialised');
    }
    const cfg = await this.deps.providerStore.get(id);
    if (!cfg) {
      throw new Error(`Provider not found: ${id}`);
    }
    const tmp = this.deps.providerRegistry.build(cfg);
    return tmp.checkForUpdates(channel);
  }

  /** Return the current persisted state for renderer initialization. */
  async getState(): Promise<UpdateState> {
    return this.stateManager.getState();
  }

  /** Register a listener that fires after every state mutation. */
  onStateChange(listener: (state: UpdateState) => void): () => void {
    this.stateChangeListeners.push(listener);
    return () => {
      this.stateChangeListeners = this.stateChangeListeners.filter((l) => l !== listener);
    };
  }

  /** 2026-12-22: register a listener that fires after every persisted config change. */
  onConfigChange(listener: () => void): () => void {
    this.configChangeListeners.push(listener);
    return () => {
      this.configChangeListeners = this.configChangeListeners.filter((l) => l !== listener);
    };
  }

  private notifyStateChange(state: UpdateState): void {
    for (const listener of this.stateChangeListeners) {
      try {
        listener(state);
      } catch {
        // Listener errors must not break the update flow
      }
    }
  }

  private notifyConfigChange(): void {
    for (const listener of this.configChangeListeners) {
      try {
        listener();
      } catch {
        // Listener errors must not break config updates
      }
    }
  }

  async checkForUpdates(): Promise<CheckResult> {
    if (this.checkPromise) return this.checkPromise;
    this.checkPromise = this.performCheckForUpdates();
    try {
      return await this.checkPromise;
    } finally {
      this.checkPromise = null;
    }
  }

  /**
   * Task 1.7: provider-delegating check path.
   *
   * When `activeProvider` is set (via the new options-based constructor and a
   * successful `init()`), this bypasses `performCheckForUpdates` and calls
   * `activeProvider.checkForUpdates()` instead. The returned `NormalisedRelease`
   * is cached for the subsequent `downloadUpdate()` call.
   *
   * 2026-12-22: aligned with the legacy path — the outcome is persisted into
   * UpdateState and broadcast so UpdateDialog surfaces available updates; when
   * the user opted into an automatic strategy, download/install is triggered
   * here as well (the default strategy is manual — nothing runs automatically).
   */
  private async performProviderCheck(channel: string): Promise<CheckResult> {
    if (!this.activeProvider) {
      throw new Error('UpdateManager not initialised');
    }
    try {
      const release = await this.activeProvider.checkForUpdates(channel);
      if (!release) {
        this.lastNormalisedRelease = null;
        await this.applyCheckOutcome({ updateAvailable: false, availableUpdate: null });
        return { updateAvailable: false };
      }
      // Version guard: never offer a downgrade. Mirrors the legacy manifest
      // path, which applies isNewerVersion before reporting an update.
      let isNewer: boolean;
      try {
        isNewer = this.isNewerVersion(
          release.version,
          (await this.stateManager.getState()).currentVersion,
        );
      } catch {
        // Unparseable version - silently report no update rather than
        // surfacing a provider/config problem as an update failure.
        isNewer = false;
      }
      if (!isNewer) {
        this.lastNormalisedRelease = null;
        await this.applyCheckOutcome({ updateAvailable: false, availableUpdate: null });
        return { updateAvailable: false };
      }
      this.lastNormalisedRelease = release;
      const firstAsset = release.assets[0];
      await this.applyCheckOutcome({
        updateAvailable: true,
        availableUpdate: {
          version: release.version,
          releaseNotes: release.releaseNotes,
        },
      });

      const config = await this.configManager.getConfig();
      if (config.updateStrategy !== 'manual' && !this.automaticUpdateInProgress) {
        await this.runProviderAutomaticUpdate(config.updateStrategy, release);
      }

      return {
        updateAvailable: true,
        version: release.version,
        releaseNotes: release.releaseNotes,
        downloadUrl: firstAsset?.downloadUrl,
      };
    } catch (e: unknown) {
      const message = e instanceof Error ? e.message : String(e);
      logger.error?.('Provider checkForUpdates failed', e);
      // Persist the check attempt but keep any previously-known available
      // update untouched.
      try {
        await this.applyCheckOutcome(null, false);
      } catch {
        // best-effort: never let a state write failure mask the check error
      }
      return { updateAvailable: false, error: message };
    }
  }

  /**
   * 2026-12-22: persist a check outcome by re-reading the latest state first
   * and merging only the fields this check owns — a stale snapshot taken
   * before the network call would clobber concurrent writes (e.g. a download
   * completing and setting pendingUpdate while the check was in flight).
   * `patch === null` records only lastCheckTime (failed check).
   */
  private async applyCheckOutcome(
    patch: {
      updateAvailable: boolean;
      availableUpdate: UpdateState['availableUpdate'];
    } | null,
    notify = true,
  ): Promise<void> {
    const fresh = await this.stateManager.getState();
    fresh.lastCheckTime = new Date().toISOString();
    if (patch) {
      fresh.updateAvailable = patch.updateAvailable;
      fresh.availableUpdate = patch.availableUpdate;
    }
    await this.stateManager.setState(fresh);
    if (notify) this.notifyStateChange(fresh);
  }

  /**
   * 2026-12-22: locate a previously-downloaded provider installer in
   * userData/update-cache by matching the pendingUpdate sha512. Returns the
   * path when the file exists and verifies, else null.
   */
  private async resolveCachedInstaller(state: UpdateState): Promise<string | null> {
    const pending = state.pendingUpdate;
    if (!pending?.filename || !pending.sha512) return null;
    if (!/^[a-f0-9]{128}$/i.test(pending.sha512)) return null;
    const candidate = path.join(
      app.getPath('userData'),
      'update-cache',
      path.basename(pending.filename),
    );
    try {
      const buf = await fs.readFile(candidate);
      const actual = crypto.createHash('sha512').update(buf).digest('hex');
      return actual === pending.sha512.toLowerCase() ? candidate : null;
    } catch {
      return null;
    }
  }

  /**
   * 2026-12-22: automatic strategy on the provider path (auto-download /
   * auto-install). Failures here never demote the check result — the update
   * simply stays available for a manual download.
   */
  private async runProviderAutomaticUpdate(
    strategy: UpdateStrategy,
    release: NormalisedRelease,
  ): Promise<void> {
    this.automaticUpdateInProgress = true;
    try {
      const state = await this.stateManager.getState();
      // 2026-12-22: 幂等跳过前确认安装包仍在缓存中（文件被清理/哈希不符则重下），
      // 避免"跳过下载 → 安装不存在的文件"。
      let downloadReady = false;
      if (state.pendingUpdate?.version === release.version) {
        const cached = await this.resolveCachedInstaller(state);
        if (cached) {
          this.providerInstallerPath = this.providerInstallerPath ?? cached;
          downloadReady = true;
        }
      }
      if (!downloadReady) {
        await this.performProviderDownload(undefined, undefined);
      }
      if (strategy === 'auto-install') {
        if (process.platform === 'win32') {
          try {
            await this.installUpdate();
          } catch (installErr) {
            // The download stays pending so the user can install manually.
            logger.warn?.('provider auto-install failed', installErr);
          }
        } else {
          // Provider auto-install is Windows-only (see installUpdate); the
          // download stays pending and the dialog prompts a manual install.
          logger.warn?.('provider auto-install skipped: non-Windows platform');
        }
      }
    } catch (downloadErr) {
      logger.warn?.('provider auto-download failed', downloadErr);
    } finally {
      this.automaticUpdateInProgress = false;
    }
  }

  /**
   * 2026-12-22: resolve the GitHub owner/repo backing the active provider
   * (used by the remote changelog fetcher). Returns null when the active
   * provider is not GitHub.
   */
  async getActiveGithubRepo(): Promise<{ owner: string; repo: string } | null> {
    if (!this.activeProvider || this.activeProvider.type !== 'github') return null;
    if (this.activeProvider.id === BUILTIN_GITHUB_CONFIG.id) {
      return {
        owner: BUILTIN_GITHUB_CONFIG.config.owner,
        repo: BUILTIN_GITHUB_CONFIG.config.repo,
      };
    }
    const cfg = this.deps.providerStore
      ? await this.deps.providerStore.get(this.activeProvider.id)
      : null;
    const githubCfg = cfg?.config as { owner?: unknown; repo?: unknown } | undefined;
    if (
      typeof githubCfg?.owner === 'string' &&
      typeof githubCfg?.repo === 'string' &&
      githubCfg.owner.length > 0 &&
      githubCfg.repo.length > 0
    ) {
      return { owner: githubCfg.owner, repo: githubCfg.repo };
    }
    return null;
  }

  /**
   * Task 1.7: provider-delegating download implementation.
   *
   * Uses the cached NormalisedRelease from the last provider check (or
   * accepts an override) and delegates the actual download + verification to
   * the active provider. The publicKey source is resolved from the provider's
   * store config, not the asset payload (NormalisedRelease.assets[] only
   * carries `signature` + `checksum` per spec §4.1).
   */
  private async performProviderDownload(
    updateOverride: CheckedUpdate | undefined,
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    _releaseNotesOverride: string | undefined,
  ): Promise<void> {
    if (!this.activeProvider) {
      throw new Error('UpdateManager not initialised');
    }
    const providerStore = this.deps.providerStore;
    const activeId = this.activeProvider.id;
    const storeCfg = providerStore ? await providerStore.get(activeId) : null;
    const release = this.lastNormalisedRelease;
    if (!release) {
      throw new Error('No update is available to download');
    }
    const firstAsset = release.assets[0];
    if (!firstAsset) {
      throw new Error('Release has no downloadable asset');
    }
    try {
      const downloadedPath = await this.activeProvider.downloadAsset(release, firstAsset.id);
      // Integrity verification.
      //
      // GitHub providers carry a sha256 `checksum` (parsed from the asset's
      // `digest` field by github.ts). Fail-closed when requireArtifactSignature
      // is set and the asset exposes no checksum — an unverified installer is
      // arbitrary code execution.
      //
      // generic-http providers use RSA signatures instead (verified below);
      // their manifests are not expected to carry a checksum.
      const activeRequireSignature =
        this.activeProvider.type === 'github'
          ? storeCfg?.type === 'github'
            ? (storeCfg.config as { requireArtifactSignature?: boolean }).requireArtifactSignature
            : activeId === BUILTIN_GITHUB_CONFIG.id
              ? BUILTIN_GITHUB_CONFIG.config.requireArtifactSignature
              : false
          : false;
      if (firstAsset.checksum) {
        const fileBuf = await fs.readFile(downloadedPath);
        const actual = crypto.createHash('sha256').update(fileBuf).digest('hex');
        if (actual !== firstAsset.checksum.value) {
          await fs.unlink(downloadedPath).catch(() => {});
          throw new Error('安装包完整性校验失败（sha256 不匹配），已拒绝安装');
        }
      } else if (activeRequireSignature) {
        await fs.unlink(downloadedPath).catch(() => {});
        throw new Error('Asset 无 checksum，拒绝更新（fail-closed）');
      }
      // Signature verification: only invoke verifyArtifact when the active
      // provider exposes it AND a generic-http config carries a publicKey.
      // 2026-12: 内置 provider 已换为 GitHub (oneMuggle/sage). GitHub 路径
      // 的完整性由上方 sha256 checksum 校验承担, 此处签名块仅对用户自建的
      // generic-http provider 生效 (需 publicKey + RSA 签名).
      const genericCfg: { publicKey?: string; requireArtifactSignature?: boolean } | null =
        storeCfg?.type === 'generic-http'
          ? (storeCfg.config as { publicKey?: string; requireArtifactSignature?: boolean })
          : null;
      if (this.activeProvider.verifyArtifact && genericCfg?.publicKey) {
        if (!firstAsset.signature && genericCfg.requireArtifactSignature !== false) {
          throw new Error('Update asset has no signature; refusing this update');
        }
        if (firstAsset.signature) {
          const ok = await this.activeProvider.verifyArtifact(
            downloadedPath,
            firstAsset.signature,
            genericCfg.publicKey,
          );
          if (!ok) {
            throw new Error('Signature verification failed; refusing this update');
          }
        }
      }
      // 2026-09 修复: 此前 pendingUpdate/cachedRollbackPackage 的 sha512
      // 恒为空串、path 是 CWD 相对路径 —— 回滚重装的两个完整性校验必然
      // 拒绝。下载完成后计算真实 sha512 并把安装包收进 userData 管理目录。
      // 任一步失败 (假路径/只读盘) 都降级为原相对路径, 不阻断下载。
      let managedPath = downloadedPath;
      let sha512 = '';
      try {
        const buf = await fs.readFile(downloadedPath);
        sha512 = crypto.createHash('sha512').update(buf).digest('hex');
        const managedDir = path.join(app.getPath('userData'), 'update-cache');
        await fs.mkdir(managedDir, { recursive: true });
        managedPath = path.join(managedDir, firstAsset.name);
        await fs.copyFile(downloadedPath, managedPath);
      } catch (hashErr) {
        logger.warn?.('provider download: hash/managed-copy failed', hashErr);
        managedPath = downloadedPath;
      }
      this.providerInstallerPath = managedPath;

      // 2026-09 Phase A (回滚语义重做): 落一份回滚元数据 —— 安装升级前,
      // prepareForUpgrade 会把"当前版本对应的安装包"登记为
      // cachedRollbackPackage (last-known-good), 元数据提供 hash/签名依据。
      try {
        const meta = {
          version: release.version,
          filename: firstAsset.name,
          sha512,
          size: firstAsset.size,
          signature: firstAsset.signature ?? '',
          fileUrl: firstAsset.downloadUrl,
        };
        const metaDir = path.dirname(managedPath);
        await fs.writeFile(path.join(metaDir, 'rollback-meta.json'), JSON.stringify(meta), 'utf-8');
      } catch (metaErr) {
        logger.warn?.('provider download: rollback meta write failed', metaErr);
      }

      // Maintain the legacy state-update contract so downstream consumers
      // (renderer's state-change listener) see a consistent UpdateState.
      if (updateOverride) {
        this.lastCheckedUpdate = updateOverride;
      }
      const state = await this.stateManager.getState();
      const newState: UpdateState = {
        ...state,
        updateAvailable: false,
        availableUpdate: null,
        pendingUpdate: {
          version: release.version,
          downloadedAt: new Date().toISOString(),
          releaseNotes: release.releaseNotes,
          fileUrl: firstAsset.downloadUrl,
          filename: firstAsset.name,
          sha512,
          size: firstAsset.size,
          signature: firstAsset.signature ?? '',
        },
        // 2026-09 Phase A (回滚语义重做): cachedRollbackPackage 语义为
        // "last-known-good 安装包", 不在下载新版本时覆盖 (保留既有条目)。
        // 新版本包仅记录在 pendingUpdate + providerInstallerPath。
      };
      await this.stateManager.setState(newState);
      this.notifyStateChange(newState);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new Error(`Failed to download update: ${message}`);
    }
  }

  private async performCheckForUpdates(): Promise<CheckResult> {
    // Task 1.7: when a provider is wired up, delegate to it instead of
    // hitting the legacy fetch + manifest-validation path. The legacy path
    // remains for callers that construct UpdateManager without provider deps
    // (preserves backward compatibility with the existing 77-test suite in
    // electron/tests/, which will be rewritten on top of the provider API in
    // a later phase).
    if (this.activeProvider) {
      const config = await this.configManager.getConfig();
      return this.performProviderCheck(config.channel ?? 'stable');
    }
    this.lastCheckedUpdate = null;
    this.lastCheckedReleaseNotes = undefined;
    const config = await this.configManager.getConfig();
    const state = await this.stateManager.getState();

    try {
      // Fetch latest manifest from server
      const response = await fetchCompat(
        `${config.updateServerUrl}/api/v1/updates/latest?channel=${config.channel}`,
      );

      if (!response.ok) {
        this.lastCheckedUpdate = null;
        if (response.status === 404) {
          state.lastCheckTime = new Date().toISOString();
          state.updateAvailable = false;
          state.availableUpdate = null;
          await this.stateManager.setState(state);
          this.notifyStateChange(state);
          return { updateAvailable: false };
        }
        throw new Error(`Server returned ${response.status}`);
      }

      const manifest = this.validateManifest(await response.json());

      // Check if version is newer than current
      if (this.isNewerVersion(manifest.version, state.currentVersion)) {
        // Check if current version meets minimum upgradable version
        if (!this.meetsMinimumVersion(state.currentVersion, manifest.min_upgradable_version)) {
          this.lastCheckedUpdate = null;
          console.warn(
            `Current version ${state.currentVersion} cannot upgrade to ${manifest.version}`,
          );
          state.lastCheckTime = new Date().toISOString();
          state.updateAvailable = false;
          state.availableUpdate = null;
          await this.stateManager.setState(state);
          this.notifyStateChange(state);
          return { updateAvailable: false };
        }

        // Determine platform-specific file
        const platformKey = this.getPlatformKey();
        const fileMeta = manifest.files[platformKey];

        if (!fileMeta) {
          this.lastCheckedUpdate = null;
          console.warn(`No update file for platform ${platformKey}`);
          state.lastCheckTime = new Date().toISOString();
          state.updateAvailable = false;
          state.availableUpdate = null;
          await this.stateManager.setState(state);
          this.notifyStateChange(state);
          return { updateAvailable: false };
        }

        // Update state with check time and availability
        state.lastCheckTime = new Date().toISOString();
        state.updateAvailable = true;
        state.availableUpdate = {
          version: manifest.version,
          releaseNotes: manifest.release_notes,
        };
        await this.stateManager.setState(state);
        this.lastCheckedUpdate = {
          version: manifest.version,
          fileUrl: fileMeta.url,
          filename: fileMeta.filename,
          sha512: fileMeta.sha512,
          size: fileMeta.size,
          signature: fileMeta.signature,
          channel: config.channel,
        };
        this.lastCheckedReleaseNotes = manifest.release_notes;
        this.notifyStateChange(state);

        if (config.updateStrategy !== 'manual' && !this.automaticUpdateInProgress) {
          await this.runAutomaticUpdate(
            config.updateStrategy,
            this.lastCheckedUpdate,
            manifest.release_notes,
          );
        }

        return {
          updateAvailable: true,
          version: manifest.version,
          releaseNotes: manifest.release_notes,
          downloadUrl: fileMeta.url,
        };
      }

      // No update available
      this.lastCheckedUpdate = null;
      state.lastCheckTime = new Date().toISOString();
      state.updateAvailable = false;
      await this.stateManager.setState(state);
      this.notifyStateChange(state);

      return { updateAvailable: false };
    } catch (error) {
      console.error('Failed to check for updates:', error);
      throw error;
    }
  }

  private async runAutomaticUpdate(
    strategy: UpdateStrategy,
    checkedUpdate: CheckedUpdate,
    releaseNotes?: string,
  ): Promise<void> {
    this.automaticUpdateInProgress = true;
    try {
      await this.downloadUpdate(checkedUpdate, releaseNotes);
      if (strategy === 'auto-install') {
        await this.installUpdate();
      }
    } finally {
      this.automaticUpdateInProgress = false;
    }
  }

  async downloadUpdate(
    updateOverride?: CheckedUpdate,
    releaseNotesOverride?: string,
  ): Promise<void> {
    const mode = updateDeploymentMode();
    if (mode === 'offline' || (mode === 'intranet' && !this.activeProvider)) {
      throw new Error(
        'Download denied by deployment policy; use an approved provider or offline maintenance package',
      );
    }
    // Task 1.7: provider-delegating download path. When activeProvider is
    // set, route through provider.downloadAsset(). The publicKey source
    // comes from the provider's store config (GenericHttpConfig.publicKey)
    // rather than the asset payload, which only carries `signature` +
    // `checksum` per spec §4.1.
    if (this.activeProvider) {
      await this.performProviderDownload(updateOverride, releaseNotesOverride);
      return;
    }
    const checkedUpdate = updateOverride ?? this.lastCheckedUpdate;
    if (!checkedUpdate) {
      throw new Error('No update is available to download');
    }

    try {
      const feedUrl = this.getFeedUrl(checkedUpdate.fileUrl);
      this.updater.setFeedURL({
        provider: 'generic',
        url: feedUrl,
        channel: this.getUpdaterChannel(checkedUpdate.channel),
      });
      const updaterResult = (await this.updater.checkForUpdates()) as UpdaterCheckResult | null;
      const updaterVersion = updaterResult?.updateInfo?.version;
      if (!updaterVersion || updaterVersion !== checkedUpdate.version) {
        throw new Error('Updater metadata does not match the checked update');
      }
      const updaterFile = updaterResult?.updateInfo?.files?.find(
        (file) => this.getArtifactBasename(file.url, feedUrl) === checkedUpdate.filename,
      );
      if (
        !updaterFile ||
        updaterFile.sha512 !== checkedUpdate.sha512 ||
        updaterFile.size !== checkedUpdate.size
      ) {
        throw new Error('Updater metadata does not match the checked update');
      }
      const downloadedFiles = await this.updater.downloadUpdate();
      const downloadedFile = downloadedFiles.find(
        (file) => decodeURIComponent(path.basename(file)) === checkedUpdate.filename,
      );
      if (!downloadedFile || !this.isUpdaterCachePath(downloadedFile)) {
        throw new Error('Updater did not return a valid downloaded artifact path');
      }

      const state = await this.stateManager.getState();
      const newState: UpdateState = {
        ...state,
        updateAvailable: false,
        availableUpdate: null,
        pendingUpdate: {
          version: checkedUpdate.version,
          downloadedAt: new Date().toISOString(),
          releaseNotes: releaseNotesOverride ?? this.lastCheckedReleaseNotes,
          fileUrl: checkedUpdate.fileUrl,
          filename: checkedUpdate.filename,
          sha512: checkedUpdate.sha512,
          size: checkedUpdate.size,
          signature: checkedUpdate.signature,
        },
        cachedRollbackPackage: {
          path: downloadedFile,
          version: checkedUpdate.version,
          sha512: checkedUpdate.sha512,
          size: checkedUpdate.size,
          signature: checkedUpdate.signature,
          fileUrl: checkedUpdate.fileUrl,
        },
      };
      await this.stateManager.setState(newState);
      this.notifyStateChange(newState);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new Error(`Failed to download update: ${message}`);
    }
  }

  onDownloadProgress(callback: (percent: number) => void): () => void {
    const listener = (event: { percent: number }) => callback(event.percent);
    this.updater.on('download-progress', listener);
    return () => this.updater.off('download-progress', listener);
  }

  async setStrategy(strategy: UpdateStrategy): Promise<void> {
    // TODO (Task 10): read-modify-write is non-atomic; concurrent calls may
    // cause lost updates. Add mutex or atomic rename in ConfigManager.
    const config = await this.configManager.getConfig();
    await this.configManager.setConfig({ ...config, updateStrategy: strategy });
    this.notifyConfigChange();
  }

  async getConfig(): Promise<UpdateConfig> {
    return this.configManager.getConfig();
  }

  async setChannel(channel: UpdateChannel): Promise<void> {
    const config = await this.configManager.getConfig();
    await this.configManager.setConfig({ ...config, channel });
    // Channel change invalidates any cached check result from a previous
    // check (which may have targeted a different channel's manifest).
    this.lastCheckedUpdate = null;
    this.notifyConfigChange();
  }

  /**
   * Apply a partial update-config change (Settings advanced controls).
   *
   * Reads the current validated config, merges the patch, and persists through
   * ConfigManager so existing numeric/URL/enum validation still applies. Returns
   * the stored config so the renderer can confirm what was accepted.
   *
   * Channel or server changes invalidate the cached check result, mirroring
   * setChannel() — a stale manifest must not be reused for a new target.
   */
  async setConfigPatch(patch: Partial<UpdateConfig>): Promise<UpdateConfig> {
    const config = await this.configManager.getConfig();
    const next = { ...config, ...patch };
    await this.configManager.setConfig(next);
    if (next.channel !== config.channel || next.updateServerUrl !== config.updateServerUrl) {
      this.lastCheckedUpdate = null;
    }
    const stored = await this.configManager.getConfig();
    this.notifyConfigChange();
    return stored;
  }

  private isUpdaterCachePath(filePath: string): boolean {
    const resolved = path.resolve(filePath);
    const cacheRoot = path.resolve(app.getPath('userData'));
    return resolved.startsWith(`${cacheRoot}${path.sep}`);
  }
  private getFeedUrl(fileUrl: string): string {
    const url = new URL(fileUrl);
    const directoryPath = url.pathname.slice(0, url.pathname.lastIndexOf('/') + 1);
    return `${url.origin}${directoryPath}`;
  }

  private getUpdaterChannel(channel: string): string {
    return channel === 'stable' ? 'latest' : channel;
  }

  private getArtifactBasename(fileUrl: string | undefined, baseUrl: string): string | null {
    if (!fileUrl) return null;
    try {
      const pathname = new URL(fileUrl, baseUrl).pathname;
      const basename = pathname.slice(pathname.lastIndexOf('/') + 1);
      return decodeURIComponent(basename);
    } catch {
      return null;
    }
  }

  async installUpdate(): Promise<void> {
    const state = await this.stateManager.getState();

    if (!state.pendingUpdate) {
      throw new Error('No pending update to install');
    }

    // 2026-12-22: providerInstallerPath 只在本进程下载时赋值，重启后为 null；
    // 若不恢复会落入 updater.quitAndInstall() 空路径（provider 路径从未经
    // electron-updater 下载）并乐观翻转状态。先按 pendingUpdate 的 sha512
    // 从 userData/update-cache 找回安装包；找不到则直接失败、保持状态可重试，
    // 绝不落入 quitAndInstall。
    if (this.activeProvider && !this.providerInstallerPath) {
      this.providerInstallerPath = await this.resolveCachedInstaller(state);
    }
    if (this.activeProvider && !this.providerInstallerPath) {
      throw new Error('未找到已下载的安装包（可能已被清理）；请重新检查更新并下载后再安装');
    }

    // Prepare the filesystem before committing state. If preparation fails,
    // the current installation is still active and the pending update must
    // remain retryable rather than being recorded as already installed.
    const prepared = await this.prepareForUpgrade();
    const preparedAt = new Date().toISOString();
    try {
      await this.stateManager.setState({
        ...state,
        pendingInstallAttempt: {
          version: state.pendingUpdate.version,
          startedAt: preparedAt,
          phase: 'prepared',
          previousVersion: state.currentVersion,
          pendingUpdate: state.pendingUpdate,
        },
      });
    } catch (error) {
      if (prepared?.wasRenamed) await this.restorePreparedUpgrade(prepared);
      throw error;
    }

    // CRITICAL: persist the post-install state BEFORE calling quitAndInstall().
    // quitAndInstall() hands off to the native installer and may exit the
    // process synchronously (NSIS on Windows) or within milliseconds (Linux
    // AppImage). Writing first guarantees the next launch sees the intended
    // version and rollback baseline even if the process is killed mid-handoff.
    // 2026-09 Phase A (回滚语义重做): 把"当前版本"的安装包登记为
    // last-known-good 回滚数据 —— 此前 cachedRollbackPackage 存的是新版本
    // 包, 与 lastKnownGoodVersion 校验永假, 回滚必然拒绝。
    const lkgPackage = await this.findLastKnownGoodPackage(state.currentVersion);
    const newState: UpdateState = {
      ...state,
      currentVersion: state.pendingUpdate.version,
      lastKnownGoodVersion: state.currentVersion,
      lastKnownGoodInstallDate: new Date().toISOString(),
      crashCount: 0,
      pendingUpdate: null,
      updateAvailable: false,
      availableUpdate: null,
      cachedRollbackPackage: lkgPackage ?? state.cachedRollbackPackage,
      postInstallMarker: {
        version: state.pendingUpdate.version,
        installedAt: new Date().toISOString(),
      },
      pendingInstallAttempt: {
        version: state.pendingUpdate.version,
        startedAt: preparedAt,
        phase: 'requested',
        previousVersion: state.currentVersion,
        pendingUpdate: state.pendingUpdate,
      },
    };
    try {
      await this.stateManager.setState(newState);
    } catch (setStateError) {
      // State write failed after prepareForUpgrade renamed the install dir
      // (non-Windows). Attempt to restore before giving up so the app can
      // still launch from the previous installation.
      if (prepared?.wasRenamed) {
        await this.restorePreparedUpgrade(prepared);
      }
      throw setStateError;
    }
    this.notifyStateChange(newState);

    // 2026-09 修复: provider 路径此前直接调 electron-updater 的
    // quitAndInstall() —— 它从未经手下载 (downloadedUpdateHelper 为空),
    // 是静默 no-op; 而状态已乐观翻转成"已安装", 下次启动回滚后 UI 再次
    // 提示安装, 无限循环。Windows 下直接静默运行已下载的安装包 (与
    // reinstallFromPackage 同一套 NSIS /S /D= 契约), 非 Windows 给出
    // 明确的手动安装指引。
    if (this.providerInstallerPath) {
      if (process.platform !== 'win32') {
        const failedState: UpdateState = {
          ...state,
          pendingInstallAttempt: {
            version: state.pendingUpdate.version,
            startedAt: preparedAt,
            phase: 'failed',
            previousVersion: state.currentVersion,
            pendingUpdate: state.pendingUpdate,
          },
        };
        await this.stateManager.setState(failedState);
        if (prepared?.wasRenamed) await this.restorePreparedUpgrade(prepared);
        this.notifyStateChange(failedState);
        throw new Error(
          `Automatic install is Windows-only for provider updates; please run ${this.providerInstallerPath} manually`,
        );
      }
      const installDir = path.dirname(process.execPath);
      const { spawn } = await import('child_process');
      try {
        // electron-updater's NSIS contract: --updated marks this as an
        // upgrade, /S keeps the install silent, --force-run makes the assisted
        // installer relaunch the NEW build when it finishes. Without
        // --force-run the app would exit and never come back.
        const installer = spawn(
          this.providerInstallerPath,
          ['--updated', '/S', '--force-run', `/D=${installDir}`],
          { detached: true, stdio: 'ignore' },
        );
        await waitForInstallerSpawn(installer);
        installer.unref();
      } catch (spawnError) {
        const failedState: UpdateState = {
          ...state,
          pendingInstallAttempt: {
            version: state.pendingUpdate.version,
            startedAt: preparedAt,
            phase: 'failed',
            previousVersion: state.currentVersion,
            pendingUpdate: state.pendingUpdate,
          },
        };
        await this.stateManager.setState(failedState);
        if (prepared?.wasRenamed) await this.restorePreparedUpgrade(prepared);
        this.notifyStateChange(failedState);
        throw spawnError;
      }
      // Do NOT relaunch here: the old build would immediately compete with
      // the installer for the install directory — the original "Sage cannot
      // be closed" failure. The installer relaunches the new build itself.
      app.quit();
      return;
    }

    try {
      this.updater.quitAndInstall();
    } catch (error) {
      const failedState: UpdateState = {
        ...state,
        pendingInstallAttempt: {
          version: state.pendingUpdate.version,
          startedAt: preparedAt,
          phase: 'failed',
          previousVersion: state.currentVersion,
          pendingUpdate: state.pendingUpdate,
        },
      };
      await this.stateManager.setState(failedState);
      if (prepared?.wasRenamed) await this.restorePreparedUpgrade(prepared);
      this.notifyStateChange(failedState);
      throw error;
    }
  }

  async onAppStartup(
    getWindow: () => BrowserWindow | null,
    backendUrl = 'http://127.0.0.1:8765',
    getAuthToken: () => string | null = () => null,
  ): Promise<void> {
    const state = await this.stateManager.getState();

    const installAttempt = state.pendingInstallAttempt;
    if (installAttempt && app.getVersion() !== installAttempt.version) {
      // The native installer did not install the requested version. Reconcile
      // persisted optimistic state with the version that actually launched.
      const recoveredState: UpdateState = {
        ...state,
        currentVersion: app.getVersion(),
        lastKnownGoodVersion: installAttempt.previousVersion,
        pendingUpdate: installAttempt.pendingUpdate,
        pendingInstallAttempt: null,
        postInstallMarker: null,
      };
      await this.stateManager.setState(recoveredState);
      this.notifyStateChange(recoveredState);
      Object.assign(state, recoveredState);
    }

    // Reset crash count if version changed since last recording
    if (state.currentVersion !== state.lastRecordedVersion) {
      state.crashCount = 0;
      state.lastRecordedVersion = state.currentVersion;
      await this.stateManager.setState(state);
    }

    // 2026-09 Phase B (回滚语义重做): 上一次升级若注册了 RunOnce 回滚交换,
    // 此次启动说明交换已完成 (或未发生) —— 清理注册表项与残留 bat, 防止
    // 下次登录重复执行旧交换脚本。
    if (process.platform === 'win32' && !process.env.VITEST) {
      await clearRunOnce();
      try {
        const staleScript = path.join(
          path.dirname(path.dirname(process.execPath)),
          '.prepare-rollback.bat',
        );
        await fs.rm(staleScript, { force: true });
      } catch {
        // best-effort
      }
    }

    // Run post-startup health checks
    const healthChecker = new LauncherHealthChecker({ getWindow, backendUrl, getAuthToken });
    const health = await healthChecker.runPostStartupChecks();

    if (!health.passed) {
      // Auto-rollback only proceeds when a postInstallMarker confirms the
      // current version was genuinely installed (not just a stale state file
      // pointing at a version that never completed installation).
      const marker = state.postInstallMarker;
      if (marker && marker.version === state.currentVersion) {
        if (await this.onAppStartupFailure('health-check-failed')) return;
        const failedState = await this.stateManager.getState();
        const config = await this.configManager.getConfig();
        throw new Error(
          `Health check failed (${failedState.crashCount}/${config.autoRollbackThreshold})`,
        );
      }

      // No matching post-install marker: skip crash counting / auto-rollback
      // because the current version was not installed by this update flow.
      throw new Error('Health check failed (no post-install marker for current version)');
    }

    // Health checks passed: clear postInstallMarker and reset crash count
    const needsMarkerClear = !!state.postInstallMarker;
    const needsCrashReset = state.crashCount > 0;
    if (needsMarkerClear || needsCrashReset) {
      if (needsMarkerClear) state.postInstallMarker = null;
      if (needsCrashReset) state.crashCount = 0;
      await this.stateManager.setState(state);
    }
  }

  /** Record a failed boot even when no renderer/backend ever became ready.
   * One launch counts once, regardless of user retries or overlapping probes.
   * Returns true only after rollback was actually invoked successfully.
   */
  onAppStartupFailure(reason: string): Promise<boolean> {
    if (this.startupFailurePromise) return this.startupFailurePromise;
    this.startupFailurePromise = (async () => {
      const state = await this.stateManager.getState();
      const marker = state.postInstallMarker;
      if (
        !marker ||
        marker.version !== state.currentVersion ||
        marker.version !== app.getVersion()
      ) {
        return false;
      }
      if (state.lastRecordedVersion !== state.currentVersion) {
        state.crashCount = 0;
        state.lastRecordedVersion = state.currentVersion;
      }
      state.crashCount += 1;
      await this.stateManager.setState(state);
      this.notifyStateChange(state);
      const config = await this.configManager.getConfig();
      if (state.crashCount < config.autoRollbackThreshold) return false;
      await this.rollback(`auto-rollback:${reason}`);
      return true;
    })();
    return this.startupFailurePromise;
  }

  async rollback(reason: string): Promise<void> {
    const state = await this.stateManager.getState();

    // 1. Report rollback event (non-blocking)
    void this.reportRollbackEvent(reason, state);

    // 2. Check if .prev exists
    const installDir = path.dirname(process.execPath);
    const prevDir = path.join(path.dirname(installDir), '.prev');

    if (!(await this.pathExists(prevDir))) {
      // No .prev, try reinstalling from cached package
      await this.reinstallFromPackage(state);
      return;
    }

    // 3. Recoverable directory swap:
    //    a) rename installDir → tempDir (preserves data as fallback)
    //    b) rename prevDir → installDir
    //    c) only after (b) succeeds, delete tempDir
    //    On failure at any step, restore original layout before propagating.
    const tempDir = `${installDir}.rollback-temp-${Date.now()}`;
    try {
      await fs.rename(installDir, tempDir);
    } catch (renameCurrentErr) {
      throw new Error(
        `Failed to move current install for rollback: ${(renameCurrentErr as Error).message}`,
      );
    }

    try {
      await fs.rename(prevDir, installDir);
    } catch (renamePrevErr) {
      // Restore: move tempDir back to installDir
      try {
        await fs.rename(tempDir, installDir);
      } catch {
        // Best-effort; if this also fails the install dir is missing
      }
      throw new Error(
        `Failed to restore .prev as install dir: ${(renamePrevErr as Error).message}`,
      );
    }

    // Success — safe to remove the temp copy of the failed install
    try {
      await fs.rm(tempDir, { recursive: true, force: true });
    } catch {
      // Non-fatal: temp dir will be cleaned up on next rollback attempt
    }

    // 4. Update state
    await this.stateManager.setState({
      ...state,
      currentVersion: state.lastKnownGoodVersion,
      crashCount: 0,
    });

    // 5. Restart app
    app.relaunch();
    app.exit(0);
  }

  async canManualRollback(): Promise<{ allowed: boolean; reason?: string }> {
    const state = await this.stateManager.getState();

    if (!state.lastKnownGoodVersion) {
      return { allowed: false, reason: 'No known stable version available' };
    }

    if (state.currentVersion === state.lastKnownGoodVersion) {
      return { allowed: false, reason: 'Already on stable version' };
    }

    const config = await this.configManager.getConfig();
    const installDate = state.lastKnownGoodInstallDate
      ? new Date(state.lastKnownGoodInstallDate)
      : null;

    if (!installDate) {
      return { allowed: false, reason: 'Rollback window unknown' };
    }

    const daysSinceInstall = (Date.now() - installDate.getTime()) / (1000 * 60 * 60 * 24);

    if (daysSinceInstall > config.rollbackWindowDays) {
      return {
        allowed: false,
        reason: `Rollback window closed (${config.rollbackWindowDays} days)`,
      };
    }

    return { allowed: true };
  }

  private async reportRollbackEvent(reason: string, state: UpdateState): Promise<void> {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 2000);
    try {
      const config = await this.configManager.getConfig();
      if (!config.enableTelemetry || updateDeploymentMode() !== 'online') return;
      await fetchCompat(`${config.updateServerUrl}/api/v1/updates/rollbacks`, {
        method: 'POST',
        signal: controller.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          from_version: state.currentVersion,
          to_version: state.lastKnownGoodVersion,
          reason,
          crash_count: state.crashCount,
          timestamp: new Date().toISOString(),
        }),
      });
    } catch {
      // Telemetry never blocks local recovery.
    } finally {
      clearTimeout(timeout);
    }
  }

  private async reinstallFromPackage(state: UpdateState): Promise<void> {
    const cached = state.cachedRollbackPackage;
    if (!cached || cached.version !== state.lastKnownGoodVersion) {
      throw new Error('No verified rollback package available');
    }
    const packagePath = path.resolve(cached.path);
    const cacheRoot = path.resolve(app.getPath('userData'));
    if (!packagePath.startsWith(`${cacheRoot}${path.sep}`)) {
      throw new Error('Rollback package path is invalid');
    }
    if (!(await this.pathExists(packagePath))) {
      throw new Error('No verified rollback package available');
    }

    // Open with O_NOFOLLOW to reject symlinks — an attacker who replaces
    // the cached installer with a symlink could redirect hash verification
    // at an arbitrary file on disk.
    const noFollow = (fssync.constants as { O_NOFOLLOW?: number }).O_NOFOLLOW ?? 0;
    let handle: fs.FileHandle | undefined;
    try {
      handle = await fs.open(packagePath, fssync.constants.O_RDONLY | noFollow);
      const stats = await handle.stat();
      if (stats.isSymbolicLink()) {
        throw new Error('Rollback package is a symbolic link');
      }
      if (stats.size !== cached.size || !/^[a-f0-9]{128}$/i.test(cached.sha512)) {
        throw new Error('Rollback package integrity validation failed');
      }
      const digest = await this.hashFileHandle(handle);
      if (
        digest !== cached.sha512.toLowerCase() ||
        !this.verifyArtifactSignature({
          version: cached.version,
          filename: path.basename(packagePath),
          url:
            cached.fileUrl ??
            `https://updates.sage.app/releases/${cached.version}/${path.basename(packagePath)}`,
          sha512: digest,
          size: cached.size,
          signature: cached.signature,
        })
      ) {
        throw new Error('Rollback package signature validation failed');
      }
    } catch (err) {
      // Distinguish O_NOFOLLOW rejection (ELOOP) from other open failures
      if (
        err instanceof Error &&
        'code' in err &&
        (err as NodeJS.ErrnoException).code === 'ELOOP'
      ) {
        throw new Error('Rollback package is a symbolic link');
      }
      throw err;
    } finally {
      await handle?.close();
    }

    const installDir = path.dirname(process.execPath);
    const { spawn } = await import('child_process');
    // Same contract as installUpdate(): detached, silent, auto-relaunch.
    // Waiting for the installer to exit would deadlock — it terminates this
    // process first.
    const installer = spawn(packagePath, ['--updated', '/S', '--force-run', `/D=${installDir}`], {
      detached: true,
      stdio: 'ignore',
    });
    await waitForInstallerSpawn(installer);
    installer.unref();

    app.quit();
  }

  private async pathExists(p: string): Promise<boolean> {
    try {
      await fs.access(p);
      return true;
    } catch {
      return false;
    }
  }

  private async hashFileHandle(handle: fs.FileHandle): Promise<string> {
    const { size } = await handle.stat();
    const buffer = Buffer.alloc(size);
    await handle.read(buffer, 0, size, 0);
    return crypto.createHash('sha512').update(buffer).digest('hex');
  }

  /**
   * 2026-09 Phase A (回滚语义重做): 在 userData/update-cache 里找
   * "当前版本"的安装包 + 元数据, 作为 last-known-good 回滚数据。
   * 版本不匹配 / 元数据缺失 / hash 非法 → null (如实记录, 不放宽校验)。
   */
  private async findLastKnownGoodPackage(version: string): Promise<{
    path: string;
    version: string;
    sha512: string;
    size: number;
    signature: string;
    fileUrl: string;
  } | null> {
    try {
      const managedDir = path.join(app.getPath('userData'), 'update-cache');
      const metaRaw = await fs.readFile(path.join(managedDir, 'rollback-meta.json'), 'utf-8');
      const meta = JSON.parse(metaRaw) as {
        version?: string;
        filename?: string;
        sha512?: string;
        size?: number;
        signature?: string;
        fileUrl?: string;
      };
      if (meta.version !== version || !meta.filename || !meta.sha512) return null;
      if (!/^[a-f0-9]{128}$/i.test(meta.sha512)) return null;
      const packagePath = path.join(managedDir, meta.filename);
      const stats = await fs.stat(packagePath);
      return {
        path: packagePath,
        version: meta.version,
        sha512: meta.sha512,
        size: stats.size,
        signature: meta.signature ?? '',
        fileUrl: meta.fileUrl ?? '',
      };
    } catch {
      return null;
    }
  }

  private async prepareForUpgrade(): Promise<PreparedUpgradeInfo | null> {
    const installDir = path.dirname(process.execPath);
    const prevDir = path.join(path.dirname(installDir), '.prev');

    // Clean up stale .prev from a prior upgrade
    try {
      await fs.rm(prevDir, { recursive: true, force: true });
    } catch {
      // Ignore if absent or not removable
    }

    if (process.platform === 'win32') {
      // Windows locks the running executable's directory, so defer the rename
      // to a post-exit batch script that the installer can invoke.
      const scriptPath = path.join(path.dirname(installDir), '.prepare-rollback.bat');
      const script = [
        '@echo off',
        'timeout /t 2 /nobreak >nul',
        `move /y "${installDir}" "${prevDir}"`,
        'del "%~f0"',
        '',
      ].join('\r\n');
      await fs.writeFile(scriptPath, script, { mode: 0o755 });
      // 2026-09 Phase B (回滚语义重做): 此前 bat 写盘后没有任何机制执行它。
      // RunOnce 在下一次用户登录时执行一次并自清除 —— 无需服务/管理员。
      // vitest 下跳过 (避免测试写真实 HKCU)。
      if (!process.env.VITEST) {
        await registerRunOnceCommand(`cmd /c "${scriptPath}"`);
      }
      // On Windows the rename is deferred; no filesystem change to track
      return null;
    }

    // On Linux/macOS, rename the install directory directly.
    await fs.rename(installDir, prevDir);
    const info: PreparedUpgradeInfo = {
      version: '',
      installDir,
      prevDir,
      wasRenamed: true,
    };
    return info;
  }

  private async restorePreparedUpgrade(info: PreparedUpgradeInfo): Promise<void> {
    if (!info.wasRenamed) return;
    try {
      await fs.rename(info.prevDir, info.installDir);
    } catch {
      // Best-effort restoration; if this also fails the install dir is missing
    }
  }

  private isNewerVersion(latest: string, current: string): boolean {
    return (
      this.compareVersions(
        this.parseVersion(latest, 'latest'),
        this.parseVersion(current, 'currentVersion'),
      ) > 0
    );
  }

  private meetsMinimumVersion(current: string, minimum: string): boolean {
    return (
      this.compareVersions(
        this.parseVersion(current, 'currentVersion'),
        this.parseVersion(minimum, 'minimum'),
      ) >= 0
    );
  }

  private getPlatformKey(): string {
    const platform = process.platform;
    const arch = process.arch;

    if (platform === 'win32') {
      if (arch === 'x64') return 'win-x64';
      if (arch === 'ia32') return 'win-ia32';
      throw new Error(`Unsupported platform: ${platform}-${arch}`);
    } else if (platform === 'linux') {
      if (arch === 'x64') return 'linux-x64';
      throw new Error(`Unsupported platform: ${platform}-${arch}`);
    } else if (platform === 'darwin') {
      if (arch === 'x64') return 'mac-x64';
      if (arch === 'arm64') return 'mac-arm64';
      throw new Error(`Unsupported platform: ${platform}-${arch}`);
    }

    throw new Error(`Unsupported platform: ${platform}-${arch}`);
  }

  private parseVersion(version: string, field: string): SemVer {
    const match = SEMVER_PATTERN.exec(version);
    if (!match) throw new Error(`Invalid ${field}: ${JSON.stringify(version)}`);
    const prerelease = (match[4] ?? '')
      .split('.')
      .filter(Boolean)
      .map((identifier) => {
        if (/^\d+$/.test(identifier)) {
          if (identifier.length > 1 && identifier.startsWith('0')) {
            throw new Error(`Invalid ${field}: ${JSON.stringify(version)}`);
          }
          return identifier;
        }
        return identifier;
      });
    return {
      major: match[1],
      minor: match[2],
      patch: match[3],
      prerelease,
    };
  }

  private compareVersions(left: SemVer, right: SemVer): number {
    for (const field of ['major', 'minor', 'patch'] as const) {
      const comparison = this.compareNumericIdentifiers(left[field], right[field]);
      if (comparison !== 0) return comparison;
    }
    if (left.prerelease.length === 0 && right.prerelease.length === 0) return 0;
    if (left.prerelease.length === 0) return 1;
    if (right.prerelease.length === 0) return -1;
    const length = Math.max(left.prerelease.length, right.prerelease.length);
    for (let index = 0; index < length; index += 1) {
      const leftIdentifier = left.prerelease[index];
      const rightIdentifier = right.prerelease[index];
      if (leftIdentifier === undefined) return -1;
      if (rightIdentifier === undefined) return 1;
      if (leftIdentifier === rightIdentifier) continue;
      const leftIsNumeric = /^\d+$/.test(leftIdentifier);
      const rightIsNumeric = /^\d+$/.test(rightIdentifier);
      if (leftIsNumeric && !rightIsNumeric) return -1;
      if (!leftIsNumeric && rightIsNumeric) return 1;
      if (leftIsNumeric && rightIsNumeric) {
        const comparison = this.compareNumericIdentifiers(leftIdentifier, rightIdentifier);
        if (comparison !== 0) return comparison;
      } else {
        return leftIdentifier > rightIdentifier ? 1 : -1;
      }
    }
    return 0;
  }

  private compareNumericIdentifiers(left: string, right: string): number {
    const normalizedLeft = left.replace(/^0+(?=\d)/, '');
    const normalizedRight = right.replace(/^0+(?=\d)/, '');
    if (normalizedLeft.length !== normalizedRight.length) {
      return normalizedLeft.length > normalizedRight.length ? 1 : -1;
    }
    if (normalizedLeft === normalizedRight) return 0;
    return normalizedLeft > normalizedRight ? 1 : -1;
  }

  private validateManifest(value: unknown): UpdateManifest {
    if (!this.isRecord(value)) throw new Error('Invalid update manifest: expected an object');
    if (typeof value.version !== 'string') throw new Error('Invalid update manifest.version');
    if (typeof value.min_upgradable_version !== 'string') {
      throw new Error('Invalid update manifest.min_upgradable_version');
    }
    this.parseVersion(value.version, 'manifest.version');
    this.parseVersion(value.min_upgradable_version, 'manifest.min_upgradable_version');
    if (value.release_notes !== undefined && typeof value.release_notes !== 'string') {
      throw new Error('Invalid update manifest.release_notes');
    }
    if (!this.isRecord(value.files)) throw new Error('Invalid update manifest.files');
    const platformKey = this.getPlatformKey();
    const file = value.files[platformKey];
    if (!this.isRecord(file)) throw new Error(`Invalid update manifest.files.${platformKey}`);
    if (typeof file.filename !== 'string' || file.filename.length === 0) {
      throw new Error(`Invalid update manifest.files.${platformKey}.filename`);
    }
    if (typeof file.url !== 'string' || !this.isTrustedArtifactUrl(file.url)) {
      throw new Error(`Invalid update manifest.files.${platformKey}.url`);
    }
    if (typeof file.sha512 !== 'string' || !/^[a-fA-F0-9]{128}$/.test(file.sha512)) {
      throw new Error(`Invalid update manifest.files.${platformKey}.sha512`);
    }
    if (typeof file.size !== 'number' || !Number.isSafeInteger(file.size) || file.size <= 0) {
      throw new Error(`Invalid update manifest.files.${platformKey}.size`);
    }
    if (
      typeof file.signature !== 'string' ||
      !this.verifyArtifactSignature({
        version: value.version,
        filename: file.filename,
        url: file.url,
        sha512: file.sha512,
        size: file.size,
        signature: file.signature,
      })
    ) {
      throw new Error(`Invalid update manifest.files.${platformKey}.signature`);
    }
    return {
      version: value.version,
      min_upgradable_version: value.min_upgradable_version,
      release_notes: typeof value.release_notes === 'string' ? value.release_notes : undefined,
      files: {
        [platformKey]: {
          filename: file.filename,
          url: file.url,
          sha512: file.sha512,
          size: file.size,
          signature: file.signature,
        },
      },
    };
  }

  private isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
  }

  private isTrustedArtifactUrl(value: string): boolean {
    try {
      const url = new URL(value);
      return url.protocol === 'https:' && url.hostname === 'updates.sage.app';
    } catch {
      return false;
    }
  }

  private verifyArtifactSignature(metadata: {
    version: string;
    filename: string;
    url: string;
    sha512: string;
    size: number;
    signature: string;
  }): boolean {
    try {
      const verifier = crypto.createVerify('RSA-SHA256');
      verifier.update(
        [
          metadata.version,
          metadata.filename,
          metadata.url,
          metadata.sha512.toLowerCase(),
          String(metadata.size),
        ].join('\n'),
        'utf8',
      );
      verifier.end();
      return verifier.verify(UPDATE_SIGNING_PUBLIC_KEY, Buffer.from(metadata.signature, 'base64'));
    } catch {
      return false;
    }
  }
}
