import { describe, it, expect, vi } from 'vitest';
import { registerProviderIpc } from '../../../electron/update/providerIpc';

function setup() {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const handlers: Record<string, any> = {};
  const store = {
    add: vi.fn(async () => 'new-id'),
    get: vi.fn(async () => null),
    update: vi.fn(async () => undefined),
  };
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const ipcMain = { handle: (ch: string, h: any) => { handlers[ch] = h; } };
  registerProviderIpc(ipcMain as never, {
    providerStore: store as never,
    updateManager: {} as never,
    isTrustedSender: () => true,
  });
  return { handlers, store };
}

describe('providerIpc', () => {
  it('registers all 8 channels', () => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const handlers: Record<string, any> = {};
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const ipcMain = { handle: (ch: string, h: any) => { handlers[ch] = h; } };
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    registerProviderIpc(ipcMain as any, { providerStore: {} as any, updateManager: {} as any, isTrustedSender: () => true });
    expect(handlers['provider:list']).toBeDefined();
    expect(handlers['provider:get']).toBeDefined();
    expect(handlers['provider:add']).toBeDefined();
    expect(handlers['provider:update']).toBeDefined();
    expect(handlers['provider:remove']).toBeDefined();
    expect(handlers['provider:set-default']).toBeDefined();
    expect(handlers['provider:test']).toBeDefined();
    expect(handlers['update:check-with']).toBeDefined();
  });

  it('accepts a github provider with valid excludeTagPatterns and boolean requireArtifactSignature', async () => {
    const { handlers, store } = setup();
    await handlers['provider:add'](
      { sender: {} },
      {
        type: 'github',
        displayName: 'Mirror',
        enabled: true,
        isDefault: false,
        config: {
          owner: 'oneMuggle',
          repo: 'sage',
          channelMap: { stable: true },
          requireArtifactSignature: true,
          excludeTagPatterns: ['-win7$'],
        },
      },
    );
    expect(store.add).toHaveBeenCalledTimes(1);
  });

  it('rejects github providers with an invalid excludeTagPatterns regex', async () => {
    const { handlers, store } = setup();
    await expect(
      handlers['provider:add'](
        { sender: {} },
        {
          type: 'github',
          displayName: 'Broken',
          enabled: true,
          isDefault: false,
          config: {
            owner: 'o',
            repo: 'r',
            channelMap: { stable: true },
            requireArtifactSignature: true,
            excludeTagPatterns: ['-win7$', '('],
          },
        },
      ),
    ).rejects.toThrow(/无效正则/);
    expect(store.add).not.toHaveBeenCalled();
  });

  it('rejects non-array excludeTagPatterns and non-boolean requireArtifactSignature', async () => {
    const { handlers, store } = setup();
    await expect(
      handlers['provider:add'](
        { sender: {} },
        {
          type: 'github',
          displayName: 'Broken',
          enabled: true,
          isDefault: false,
          config: {
            owner: 'o',
            repo: 'r',
            channelMap: { stable: true },
            requireArtifactSignature: true,
            excludeTagPatterns: '-win7$',
          },
        },
      ),
    ).rejects.toThrow(/字符串数组/);
    await expect(
      handlers['provider:add'](
        { sender: {} },
        {
          type: 'github',
          displayName: 'Broken',
          enabled: true,
          isDefault: false,
          config: {
            owner: 'o',
            repo: 'r',
            channelMap: { stable: true },
            requireArtifactSignature: 'yes',
          },
        },
      ),
    ).rejects.toThrow(/布尔值/);
    expect(store.add).not.toHaveBeenCalled();
  });

  it('validates merged config on provider:update for github providers', async () => {
    const { handlers, store } = setup();
    store.get.mockResolvedValueOnce({
      id: 'gh',
      type: 'github',
      displayName: 'GH',
      enabled: true,
      isDefault: false,
      createdAt: '',
      updatedAt: '',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { stable: true },
        requireArtifactSignature: true,
      },
    } as never);
    await expect(
      handlers['provider:update'](
        { sender: {} },
        { id: 'gh', patch: { config: { excludeTagPatterns: ['['] } } },
      ),
    ).rejects.toThrow(/无效正则/);
    expect(store.update).not.toHaveBeenCalled();
  });
});