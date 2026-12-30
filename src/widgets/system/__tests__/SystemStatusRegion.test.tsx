/**
 * SystemStatusRegion — 全局系统状态单槽（P0-3, 2026-12-30）。
 *
 * 三源（backend / endpoint / startup）按严重度只展示最高级一条；其余折叠进
 * 「另有 N 条状态提示」切换按钮。用 partial mock 替换三个 hook（视图用真实
 * 实现）验证判级与展开行为。
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';
import type { StartupStatusSnapshot } from '../../../shared/types/electron-api';
import { SystemStatusRegion } from '../SystemStatusRegion';

interface BackendModel {
  state: string;
  attempt: number;
}
interface EndpointIssue {
  kind: string;
  baseUrl?: string;
  host?: string;
  model?: string | null;
  status?: number | null;
  message?: string;
  at: number;
}
interface EndpointModel {
  online: boolean;
  issue: EndpointIssue | null;
  dismissed: boolean;
  relevant: boolean;
  checking: boolean;
  endpointBaseUrl: string | null;
  host: string;
  text: string;
  recheck: (silent: boolean) => Promise<void>;
  openSettings: () => void;
}
interface StartupModel {
  snapshot: StartupStatusSnapshot | null;
  degraded: Array<[string, StartupStatusSnapshot['modules'][string]]>;
  level: 'hidden' | 'warming' | 'degraded';
}

const models = vi.hoisted(() => ({
  backend: { state: 'ok', attempt: 0 } as BackendModel,
  endpoint: null as EndpointModel | null,
  startup: { snapshot: null, degraded: [], level: 'hidden' } as StartupModel,
}));

vi.mock('../BackendStatusBanner', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../BackendStatusBanner')>();
  return { ...actual, useBackendBannerState: () => models.backend };
});
vi.mock('../EndpointStatusBanner', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../EndpointStatusBanner')>();
  return { ...actual, useEndpointBannerState: () => models.endpoint };
});
vi.mock('../StartupStatusIndicator', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../StartupStatusIndicator')>();
  return { ...actual, useStartupStatusState: () => models.startup };
});

const warmingSnapshot: StartupStatusSnapshot = {
  status: 'warming',
  phase: 'L2',
  boot_ms: 4100,
  modules: {
    database: { state: 'ready', layer: 1, elapsed_ms: 812, detail: null },
    mcp: { state: 'warming', layer: 3, elapsed_ms: null, detail: null },
  },
  warmup: { done: 8, total: 15 },
};

const degradedSnapshot: StartupStatusSnapshot = {
  status: 'degraded',
  phase: 'L3',
  boot_ms: 9000,
  modules: {
    database: { state: 'ready', layer: 1, elapsed_ms: 812, detail: null },
    mcp: { state: 'degraded', layer: 3, elapsed_ms: 9000, detail: { servers: [] } },
  },
  warmup: { done: 2, total: 2 },
};

function quietEndpoint(): EndpointModel {
  return {
    online: true,
    issue: null,
    dismissed: false,
    relevant: false,
    checking: false,
    endpointBaseUrl: 'https://api.example.com/v1',
    host: 'api.example.com',
    text: '',
    recheck: async () => undefined,
    openSettings: () => undefined,
  };
}

function failingEndpoint(): EndpointModel {
  return {
    ...quietEndpoint(),
    issue: {
      kind: 'network',
      baseUrl: 'https://api.example.com/v1',
      host: 'api.example.com',
      model: 'gpt-test',
      status: null,
      message: 'connect ECONNREFUSED',
      at: 1,
    },
    relevant: true,
    text: '无法连接模型端点 api.example.com，请检查网络或代理设置（模型 gpt-test）',
  };
}

function degradedStartup(): StartupModel {
  return {
    snapshot: degradedSnapshot,
    degraded: [['mcp', degradedSnapshot.modules.mcp]],
    level: 'degraded',
  };
}

function warmingStartup(): StartupModel {
  return {
    snapshot: warmingSnapshot,
    degraded: [],
    level: 'warming',
  };
}

function renderRegion(): void {
  render(
    <I18nProvider defaultLocale="zh">
      <SystemStatusRegion />
    </I18nProvider>,
  );
}

beforeEach(() => {
  models.backend = { state: 'ok', attempt: 0 };
  models.endpoint = quietEndpoint();
  models.startup = { snapshot: null, degraded: [], level: 'hidden' };
});

describe('SystemStatusRegion', () => {
  it('renders nothing when all three sources are quiet', () => {
    renderRegion();
    expect(screen.queryByTestId('system-status-region')).toBeNull();
    expect(screen.queryByTestId('system-status-region-toggle')).toBeNull();
  });

  it('shows only the highest-severity banner (backend auth_failed) and folds the rest', () => {
    models.backend = { state: 'auth_failed', attempt: 0 };
    models.endpoint = failingEndpoint();
    models.startup = degradedStartup();
    renderRegion();

    expect(screen.getByTestId('backend-banner-auth_failed')).toBeInTheDocument();
    expect(screen.queryByTestId('endpoint-banner')).toBeNull();
    expect(screen.queryByTestId('startup-status-indicator')).toBeNull();

    const toggle = screen.getByTestId('system-status-region-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent('另有 2 条状态提示');
  });

  it('expands the remaining banners on toggle click', () => {
    models.backend = { state: 'auth_failed', attempt: 0 };
    models.endpoint = failingEndpoint();
    models.startup = degradedStartup();
    renderRegion();

    fireEvent.click(screen.getByTestId('system-status-region-toggle'));
    expect(screen.getByTestId('endpoint-banner')).toBeInTheDocument();
    expect(screen.getByTestId('startup-status-indicator')).toHaveAttribute(
      'data-state',
      'degraded',
    );
    const toggle = screen.getByTestId('system-status-region-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveTextContent('收起状态提示');

    fireEvent.click(toggle);
    expect(screen.queryByTestId('endpoint-banner')).toBeNull();
    expect(screen.queryByTestId('startup-status-indicator')).toBeNull();
  });

  it('ranks endpoint failure above startup degraded and folds only one banner', () => {
    models.endpoint = failingEndpoint();
    models.startup = degradedStartup();
    renderRegion();

    expect(screen.getByTestId('endpoint-banner')).toBeInTheDocument();
    expect(screen.queryByTestId('startup-status-indicator')).toBeNull();
    expect(screen.getByTestId('system-status-region-toggle')).toHaveTextContent(
      '另有 1 条状态提示',
    );
  });

  it('ranks backend starting above endpoint failure', () => {
    models.backend = { state: 'starting', attempt: 0 };
    models.endpoint = failingEndpoint();
    renderRegion();

    expect(screen.getByTestId('backend-banner-starting')).toBeInTheDocument();
    expect(screen.queryByTestId('endpoint-banner')).toBeNull();
    expect(screen.getByTestId('system-status-region-toggle')).toHaveTextContent(
      '另有 1 条状态提示',
    );
  });

  it('shows a lone startup warming banner without a toggle', () => {
    models.startup = warmingStartup();
    renderRegion();

    expect(screen.getByTestId('startup-status-indicator')).toHaveAttribute(
      'data-state',
      'warming',
    );
    expect(screen.queryByTestId('system-status-region-toggle')).toBeNull();
  });

  it('shows the offline endpoint notice as the endpoint candidate', () => {
    models.endpoint = { ...quietEndpoint(), online: false };
    renderRegion();

    expect(screen.getByTestId('endpoint-banner-offline')).toBeInTheDocument();
  });
});
