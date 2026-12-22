// electron/update/providerIpc.ts
import type { IpcMain } from 'electron';
import type { ProviderStore } from './providerStore';
import type { UpdateManager } from '../updateManager';
import type { ProviderInstanceConfig } from './providerConfig';

const CHANNELS = [
  'provider:list',
  'provider:get',
  'provider:add',
  'provider:update',
  'provider:remove',
  'provider:set-default',
  'provider:test',
  'update:check-with',
] as const;

export type ProviderChannel = (typeof CHANNELS)[number];

export function registerProviderIpc(
  ipcMain: IpcMain,
  deps: {
    providerStore: ProviderStore;
    updateManager: UpdateManager;
    /** 2026-09 修复: provider 配置携带凭据, 所有通道必须过信任校验
     *  (与 main.ts 的 isTrustedRenderer 同源, 由调用方注入)。 */
    isTrustedSender: (sender: Electron.WebContents) => boolean;
  },
): () => void {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const handlers: Record<string, (event: unknown, payload: any) => unknown> = {
    'provider:list': async () => {
      const list = await deps.providerStore.list();
      return list.map((c) => maskToken(c));
    },
    'provider:get': async (
      _e: unknown,
      { id }: { id: string },
    ): Promise<ProviderInstanceConfig | null> => {
      const cfg = await deps.providerStore.get(id);
      return cfg ? maskToken(cfg) : null;
    },
    'provider:add': async (
      _e: unknown,
      cfg: Omit<ProviderInstanceConfig, 'id' | 'createdAt' | 'updatedAt'>,
    ): Promise<{ id: string }> => {
      if (cfg.type === 'github') validateGithubConfig(cfg.config);
      const id = await deps.providerStore.add(cfg);
      return { id };
    },
    'provider:update': async (
      _e: unknown,
      { id, patch }: { id: string; patch: Partial<ProviderInstanceConfig> },
    ): Promise<{ ok: boolean }> => {
      // 2026-12-22: patch 携带 config 时先合并再校验（excludeTagPatterns 正则 /
      // requireArtifactSignature 布尔），并在校验通过后把合并结果作为
      // patch.config 落盘 —— ProviderStore.update 对 config 是顶层替换，
      // 直接传 partial 会抹掉 owner/repo 等未提及字段。
      let effectivePatch = patch;
      if (patch.config !== undefined) {
        if (
          typeof patch.config !== 'object' ||
          patch.config === null ||
          Array.isArray(patch.config)
        ) {
          throw new Error('无效的更新源配置');
        }
        const existing = await deps.providerStore.get(id);
        if (existing?.type === 'github') {
          const mergedConfig: Record<string, unknown> = {
            ...(existing.config as unknown as Record<string, unknown>),
            ...(patch.config as unknown as Record<string, unknown>),
          };
          validateGithubConfig(mergedConfig);
          effectivePatch = {
            ...patch,
            config: mergedConfig as unknown as ProviderInstanceConfig['config'],
          };
        }
      }
      await deps.providerStore.update(id, effectivePatch);
      return { ok: true };
    },
    'provider:remove': async (_e: unknown, { id }: { id: string }): Promise<{ ok: boolean }> => {
      await deps.providerStore.remove(id);
      return { ok: true };
    },
    'provider:set-default': async (
      _e: unknown,
      { id }: { id: string },
    ): Promise<{ ok: boolean }> => {
      await deps.providerStore.setDefault(id);
      const mgr = deps.updateManager as unknown as {
        switchProvider?: (id: string) => Promise<void>;
      };
      if (typeof mgr.switchProvider === 'function') {
        await mgr.switchProvider(id);
      }
      return { ok: true };
    },
    'provider:test': async (
      _e: unknown,
      { id }: { id: string },
    ): Promise<{ ok: boolean; latencyMs: number; error?: string }> => {
      const cfg = await deps.providerStore.get(id);
      if (!cfg) return { ok: false, latencyMs: 0, error: 'Provider not found' };
      // 这里直接调用 provider.ping（Phase 1.9 main.ts 注入；Task 1.7 注入也需要补 switchProvider + pingProvider）
      const mgr = deps.updateManager as unknown as {
        pingProvider?: (id: string) => Promise<{ ok: boolean; latencyMs: number; error?: string }>;
      };
      return typeof mgr.pingProvider === 'function'
        ? mgr.pingProvider(id)
        : { ok: false, latencyMs: 0, error: 'pingProvider not implemented' };
    },
    'update:check-with': async (
      _e: unknown,
      { providerId, channel }: { providerId: string; channel: string },
    ): Promise<unknown> => {
      const mgr = deps.updateManager as unknown as {
        checkWithProvider?: (providerId: string, channel: string) => Promise<unknown>;
      };
      return typeof mgr.checkWithProvider === 'function'
        ? mgr.checkWithProvider(providerId, channel)
        : null;
    },
  };

  for (const ch of CHANNELS) {
    ipcMain.handle(ch, (event, payload) => {
      if (!deps.isTrustedSender(event.sender)) {
        throw new Error('未授权的窗口请求');
      }
      return handlers[ch](event, payload);
    });
  }

  return () => {
    for (const ch of CHANNELS) ipcMain.removeHandler(ch);
  };
}

function maskToken(cfg: ProviderInstanceConfig): ProviderInstanceConfig {
  if ('token' in cfg.config && cfg.config.token) {
    return { ...cfg, config: { ...cfg.config, token: '***masked***' } };
  }
  return cfg;
}

/** 2026-12-22: GitHub 更新源配置字段校验（用户表单新增字段的落盘门禁）。 */
function validateGithubConfig(config: unknown): void {
  if (typeof config !== 'object' || config === null || Array.isArray(config)) {
    throw new Error('无效的更新源配置');
  }
  const cfg = config as Record<string, unknown>;
  if (cfg.excludeTagPatterns !== undefined) {
    if (
      !Array.isArray(cfg.excludeTagPatterns) ||
      cfg.excludeTagPatterns.some((p) => typeof p !== 'string')
    ) {
      throw new Error('excludeTagPatterns 必须是字符串数组');
    }
    for (const pattern of cfg.excludeTagPatterns as string[]) {
      try {
        new RegExp(pattern);
      } catch {
        throw new Error(`excludeTagPatterns 含无效正则: ${pattern}`);
      }
    }
  }
  if (
    cfg.requireArtifactSignature !== undefined &&
    typeof cfg.requireArtifactSignature !== 'boolean'
  ) {
    throw new Error('requireArtifactSignature 必须是布尔值');
  }
}
