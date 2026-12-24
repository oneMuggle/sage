// electron/gpuPolicy.ts
/**
 * gpuPolicy — GPU 硬件加速策略分层纯逻辑（2026-12-23）。
 *
 * 背景：此前 main.ts 在所有平台无条件 `app.disableHardwareAcceleration()` +
 * `--disable-gpu`（Win7 额外降级 flag），把 Win7 老 GPU 驱动的闪退缓解套到了
 * 全部平台上 —— 非 Win7 用户也被迫走 CPU 软件合成（UI 卡顿最大放大器）。
 *
 * 新策略（参考 ZCode `desktopChromiumHardwareAccelerationEnabled` 默认开 +
 * 启动最早期读盘）：
 *   - 非 legacy 平台（Win10+ / macOS / Linux）默认开启硬件加速；
 *   - legacy Windows（NT major < 10，即 Win7/8）默认保持保守软件路径（零变化）；
 *   - `SAGE_DISABLE_GPU=1` 强制软件路径（最高优先级）；
 *   - `SAGE_ENABLE_GPU=1` 强制开启（用于 Win7 真机试开）；
 *   - 设置页开关持久化到 `<userData>/diagnostics/gpu-policy.json`（下次启动生效）；
 *   - packaged + 上次 boot 实际启用 GPU + 上次异常退出（unclean）→ 本次自动回落
 *     软件路径并持久化 `enabled:false`（reason 记为自动回落），防 crash loop。
 *
 * 本模块不依赖 Electron；main.ts 在 `app.whenReady()` 之前读取并应用 flags。
 */
import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';

export const CURRENT_SCHEMA = 1;
export const ENABLE_GPU_ENV = 'SAGE_ENABLE_GPU';
export const DISABLE_GPU_ENV = 'SAGE_DISABLE_GPU';

/** 自动回落的 reason 前缀（UI 据此提示「上次异常退出已自动回落」）。 */
export const AUTO_FALLBACK_REASON = 'auto fallback after unclean boot';

export interface GpuPolicyFile {
  schema: 1;
  /** 持久化偏好：true=启用硬件加速，false=强制软件渲染，null=按平台默认。 */
  enabled: boolean | null;
  reason: string;
  updatedAt: string;
  /** 上次 boot 实际采用的决策（unclean-boot 自动回落的判据）。 */
  lastBoot?: { hardwareAcceleration: boolean; at: string } | null;
}

export function defaultGpuPolicyFile(nowIso: string = new Date().toISOString()): GpuPolicyFile {
  return { schema: CURRENT_SCHEMA, enabled: null, reason: '', updatedAt: nowIso, lastBoot: null };
}

export function readGpuPolicy(file: string): GpuPolicyFile {
  try {
    const raw = readFileSync(file, 'utf-8');
    const parsed = JSON.parse(raw) as Partial<GpuPolicyFile>;
    if (!parsed || parsed.schema !== CURRENT_SCHEMA) return defaultGpuPolicyFile();
    const lb = parsed.lastBoot as
      | { hardwareAcceleration?: unknown; at?: unknown }
      | null
      | undefined;
    const lastBoot =
      lb &&
      typeof lb === 'object' &&
      typeof lb.hardwareAcceleration === 'boolean' &&
      typeof lb.at === 'string'
        ? { hardwareAcceleration: lb.hardwareAcceleration, at: lb.at }
        : null;
    return {
      schema: CURRENT_SCHEMA,
      enabled: typeof parsed.enabled === 'boolean' ? parsed.enabled : null,
      reason: typeof parsed.reason === 'string' ? parsed.reason : '',
      updatedAt: typeof parsed.updatedAt === 'string' ? parsed.updatedAt : new Date().toISOString(),
      lastBoot,
    };
  } catch {
    return defaultGpuPolicyFile();
  }
}

export function writeGpuPolicy(file: string, policy: GpuPolicyFile): void {
  mkdirSync(dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  writeFileSync(tmp, JSON.stringify(policy, null, 2), 'utf-8');
  renameSync(tmp, file);
}

/** 自动回落：持久化偏好置 false，保留 lastBoot，reason 标记自动回落。 */
export function markGpuAutoFallback(
  policy: GpuPolicyFile,
  nowIso: string = new Date().toISOString(),
): GpuPolicyFile {
  return { ...policy, enabled: false, reason: AUTO_FALLBACK_REASON, updatedAt: nowIso };
}

/** 记录本次 boot 实际采用的决策（供下次 unclean 判定）。 */
export function recordGpuBoot(
  policy: GpuPolicyFile,
  hardwareAcceleration: boolean,
  nowIso: string = new Date().toISOString(),
): GpuPolicyFile {
  return { ...policy, lastBoot: { hardwareAcceleration, at: nowIso } };
}

export type GpuPolicySource = 'env-disable' | 'env-enable' | 'safe-mode' | 'persisted' | 'default';

export interface GpuDecision {
  /** true = 启用硬件加速（Chromium 默认 GPU 路径）；false = 保守软件渲染。 */
  hardwareAcceleration: boolean;
  source: GpuPolicySource;
  /** 平台默认值：非 legacy 平台为 true，legacy Windows 为 false。 */
  platformDefault: boolean;
  /** 本次是否因上一次 unclean boot 自动回落。 */
  autoFailed: boolean;
  reason: string;
}

export interface ResolveGpuDecisionInput {
  /** 旧版 Windows（NT major < 10，即 Win7/8）。由调用方用 isLegacyWindows() 计算。 */
  legacyWindows: boolean;
  env?: Record<string, string | undefined>;
  persisted?: GpuPolicyFile;
  previousRunUnclean?: boolean;
  isPackaged?: boolean;
  /**
   * 安全模式 / 兼容档位 level >= 1（SAGE_SAFE_MODE=1..3 或 compatProfile.level >= 1）。
   * 安全模式优先走软件路径（与 L1 的 disable-gpu-compositing 降级语义一致），
   * 优先级高于 env-enable / 持久化偏好（仅低于 SAGE_DISABLE_GPU）。
   */
  safeMode?: boolean;
}

export function isTruthyEnv(value: string | undefined): boolean {
  if (typeof value !== 'string') return false;
  const v = value.trim().toLowerCase();
  return v === '1' || v === 'true';
}

export function resolveGpuDecision(input: ResolveGpuDecisionInput): GpuDecision {
  const env = input.env ?? {};
  const persisted = input.persisted ?? defaultGpuPolicyFile();
  const platformDefault = !input.legacyWindows;

  if (isTruthyEnv(env[DISABLE_GPU_ENV])) {
    return {
      hardwareAcceleration: false,
      source: 'env-disable',
      platformDefault,
      autoFailed: false,
      reason: `${DISABLE_GPU_ENV}=1`,
    };
  }
  if (input.safeMode === true) {
    return {
      hardwareAcceleration: false,
      source: 'safe-mode',
      platformDefault,
      autoFailed: false,
      reason: 'safe mode / compat level >= 1: software rendering',
    };
  }
  if (isTruthyEnv(env[ENABLE_GPU_ENV])) {
    return {
      hardwareAcceleration: true,
      source: 'env-enable',
      platformDefault,
      autoFailed: false,
      reason: `${ENABLE_GPU_ENV}=1`,
    };
  }

  const source: GpuPolicySource = persisted.enabled === null ? 'default' : 'persisted';
  const preference = persisted.enabled ?? platformDefault;
  if (!preference) {
    return {
      hardwareAcceleration: false,
      source,
      platformDefault,
      autoFailed: false,
      reason: source === 'default' ? 'legacy windows default: software' : 'persisted: disabled',
    };
  }
  if (
    input.previousRunUnclean === true &&
    input.isPackaged === true &&
    persisted.lastBoot?.hardwareAcceleration === true
  ) {
    return {
      hardwareAcceleration: false,
      source,
      platformDefault,
      autoFailed: true,
      reason: 'unclean boot while hardware acceleration was enabled',
    };
  }
  return {
    hardwareAcceleration: true,
    source,
    platformDefault,
    autoFailed: false,
    reason: source === 'default' ? 'platform default: hardware acceleration' : 'persisted: enabled',
  };
}

export interface GpuFlagSwitch {
  name: string;
  value?: string;
}

export interface GpuFlagPlan {
  disableHardwareAcceleration: boolean;
  switches: GpuFlagSwitch[];
}

/** 软件路径的 Win7 渲染降级 disable-features 基础串（保持与原实现一致）。 */
export const SOFTWARE_DISABLE_FEATURES_BASE =
  'Vulkan,UseSkiaRenderer,CalculateNativeWinOcclusion,UseChromeOSDirectVideoDecoder';

/**
 * 生成启动 flag 方案（只含 GPU / 渲染相关项；`js-flags`、`force-webrtc-*`、
 * `disable-background-*` 等公共 switch 由 main.ts 自行追加）。
 *
 * - 软件路径（hardwareAcceleration=false）：与历史实现逐字节一致；
 * - GPU 路径（hardwareAcceleration=true）：Chromium 默认 GPU 路径，仅保留
 *   `CalculateNativeWinOcclusion` 禁用（arena token 窗口反节流必需）。
 */
export function buildGpuFlagPlan(input: {
  hardwareAcceleration: boolean;
  legacyWindows: boolean;
  petTransparencyExperiment: boolean;
  needsNoSandbox: boolean;
}): GpuFlagPlan {
  const { hardwareAcceleration, legacyWindows, petTransparencyExperiment, needsNoSandbox } = input;
  const switches: GpuFlagSwitch[] = [];
  if (needsNoSandbox) switches.push({ name: 'no-sandbox' });

  if (hardwareAcceleration) {
    switches.push({ name: 'disable-features', value: 'CalculateNativeWinOcclusion' });
    return { disableHardwareAcceleration: false, switches };
  }

  switches.push({ name: 'disable-gpu' });
  switches.push({ name: 'disable-software-rasterizer' });
  switches.push({ name: 'in-process-gpu' });
  switches.push({
    name: 'disable-features',
    value: petTransparencyExperiment
      ? SOFTWARE_DISABLE_FEATURES_BASE
      : `VizDisplayCompositor,${SOFTWARE_DISABLE_FEATURES_BASE}`,
  });
  if (legacyWindows) {
    if (!petTransparencyExperiment) switches.push({ name: 'disable-gpu-compositing' });
    switches.push({ name: 'disable-gpu-sandbox' });
    switches.push({ name: 'disable-dev-shm-usage' });
  }
  return { disableHardwareAcceleration: true, switches };
}

/** compatProfile 里属于「软件路径降级」的 GPU flag —— GPU 开启时需过滤掉。 */
const GPU_CONFLICT_COMPAT_FLAGS = new Set([
  'disable-gpu-compositing',
  'disable-accelerated-2d-canvas',
]);

export function compatFlagsForGpu(flags: string[], hardwareAcceleration: boolean): string[] {
  if (!hardwareAcceleration) return [...flags];
  return flags.filter((flag) => !GPU_CONFLICT_COMPAT_FLAGS.has(flag));
}

/**
 * 启动最早期调用：读盘 → 决策 → 持久化（autoFallback 时写 enabled:false；
 * 记录本次 lastBoot）。写入失败 fail-open（通过 onWriteError 上报）。
 */
export function initGpuPolicyAtBoot(input: {
  policyFile: string;
  legacyWindows: boolean;
  env?: Record<string, string | undefined>;
  previousRunUnclean?: boolean;
  isPackaged?: boolean;
  safeMode?: boolean;
  onWriteError?: (err: unknown) => void;
}): GpuDecision {
  const before = readGpuPolicy(input.policyFile);
  const decision = resolveGpuDecision({
    legacyWindows: input.legacyWindows,
    env: input.env,
    persisted: before,
    previousRunUnclean: input.previousRunUnclean,
    isPackaged: input.isPackaged,
    safeMode: input.safeMode,
  });
  try {
    const next = recordGpuBoot(
      decision.autoFailed ? markGpuAutoFallback(before) : before,
      decision.hardwareAcceleration,
    );
    writeGpuPolicy(input.policyFile, next);
  } catch (err) {
    input.onWriteError?.(err);
  }
  return decision;
}
