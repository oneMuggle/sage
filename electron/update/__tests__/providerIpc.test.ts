import { describe, it, expect, vi } from 'vitest';
import { registerProviderIpc } from '../../../electron/update/providerIpc';

type IpcHandler = (event: unknown, payload?: unknown) => unknown;

function setup() {
  const handlers: Record<string, IpcHandler> = {};
  const store = {
    add: vi.fn(async () => 'new-id'),
    get: vi.fn(async () => null),
    update: vi.fn(async () => undefined),
  };
  const ipcMain = {
    handle: (ch: string, h: IpcHandler) => {
      handlers[ch] = h;
    },
  };
  registerProviderIpc(ipcMain as never, {
    providerStore: store as never,
    updateManager: {} as never,
    isTrustedSender: () => true,
  });
  return { handlers, store };
}

describe('providerIpc', () => {
  it('registers all 8 channels', () => {
    const handlers: Record<string, IpcHandler> = {};
    const ipcMain = {
      handle: (ch: string, h: IpcHandler) => {
        handlers[ch] = h;
      },
    };
    registerProviderIpc(ipcMain as never, {
      providerStore: {} as never,
      updateManager: {} as never,
      isTrustedSender: () => true,
    });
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

  it('persists the merged config on a partial provider:update (keeps owner/repo/channelMap)', async () => {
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
        owner: 'oneMuggle',
        repo: 'sage',
        channelMap: { stable: true },
        requireArtifactSignature: true,
      },
    } as never);
    await handlers['provider:update'](
      { sender: {} },
      { id: 'gh', patch: { config: { excludeTagPatterns: ['-win7$'] } } },
    );

    expect(store.update).toHaveBeenCalledWith(
      'gh',
      expect.objectContaining({
        config: expect.objectContaining({
          owner: 'oneMuggle',
          repo: 'sage',
          channelMap: { stable: true },
          requireArtifactSignature: true,
          excludeTagPatterns: ['-win7$'],
        }),
      }),
    );
  });

  it('rejects a non-object patch.config on provider:update', async () => {
    const { handlers, store } = setup();
    await expect(
      handlers['provider:update']({ sender: {} }, { id: 'gh', patch: { config: 'oops' } }),
    ).rejects.toThrow(/无效的更新源配置/);
    expect(store.update).not.toHaveBeenCalled();
  });
});
