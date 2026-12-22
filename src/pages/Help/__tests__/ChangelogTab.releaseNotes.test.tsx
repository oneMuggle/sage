// @vitest-environment jsdom
/**
 * ChangelogTab 的 release-notes 渲染路径。
 *
 * 回归点：parseChangelog() 产出的版本号带 `v` 前缀（`v0.4.9-alpha.89`），
 * 而 listReleaseNotes() 之前会剥掉 `v`，导致「用户说明」徽章永不出现、
 * 读取路径拼出 `vv...md`、版本标题渲染成 `vv0.4.9-alpha.89`。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ChangelogTab } from '../ChangelogTab';

const CHANGELOG = `# Changelog

## [v0.4.9-alpha.89] - 2026-11-29

### Added
- 示例功能

### Fixed
- 示例修复

## [v0.4.9-alpha.88] - 2026-11-20

### Added
- 旧版本功能
`;

const RELEASE_NOTES = `# Sage v0.4.9-alpha.89

## ✨ 新功能
- 用户友好的说明条目
`;

const mocks = vi.hoisted(() => ({
  read: vi.fn(),
  readReleaseNotes: vi.fn(),
  listReleaseNotes: vi.fn(),
}));

function renderTab(): void {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <ChangelogTab />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mocks.read.mockReset().mockResolvedValue(CHANGELOG);
  mocks.readReleaseNotes.mockReset().mockResolvedValue(RELEASE_NOTES);
  mocks.listReleaseNotes.mockReset().mockResolvedValue(['v0.4.9-alpha.89', 'v0.4.9-alpha.88']);
  (window as unknown as { electronAPI?: unknown }).electronAPI = {
    changelogAPI: {
      read: mocks.read,
      readReleaseNotes: mocks.readReleaseNotes,
      listReleaseNotes: mocks.listReleaseNotes,
    },
  };
});

afterEach(() => {
  delete (window as unknown as { electronAPI?: unknown }).electronAPI;
});

describe('ChangelogTab release-notes 渲染', () => {
  it('渲染带 v 前缀的当前版本标题，不重复 v', async () => {
    renderTab();

    await waitFor(() => expect(mocks.read).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText('当前版本: v0.4.9-alpha.89')).toBeInTheDocument());
    expect(screen.queryByText('当前版本: vv0.4.9-alpha.89')).not.toBeInTheDocument();
  });

  it('版本命中 release-notes 时展示用户说明内容', async () => {
    renderTab();

    await waitFor(() => expect(mocks.readReleaseNotes).toHaveBeenCalled());
    expect(mocks.readReleaseNotes).toHaveBeenCalledWith('v0.4.9-alpha.89');
    await waitFor(() => expect(screen.getByText('用户友好的说明条目')).toBeInTheDocument());
  });

  it('历史版本命中 release-notes 时展示「用户说明」徽章', async () => {
    renderTab();

    await waitFor(() => expect(screen.getByText('用户说明')).toBeInTheDocument());
  });

  it('历史版本标题同样只带一个 v', async () => {
    renderTab();

    await waitFor(() => expect(screen.getByText('v0.4.9-alpha.88')).toBeInTheDocument());
    expect(screen.queryByText('vv0.4.9-alpha.88')).not.toBeInTheDocument();
  });

  it('没有 release-notes 时回退到技术详情', async () => {
    mocks.listReleaseNotes.mockResolvedValue([]);
    renderTab();

    await waitFor(() => expect(screen.getByText('重大功能 (1)')).toBeInTheDocument());
    expect(screen.queryByText('用户友好的说明条目')).not.toBeInTheDocument();
  });
});

describe('ChangelogTab 远端更新日志 (2026-12-22)', () => {
  it('优先使用 readRemote 并在来源栏显示公开仓库与刷新按钮', async () => {
    const readRemote = vi.fn().mockResolvedValue({
      source: 'remote',
      content: CHANGELOG,
      fetchedAt: '2026-12-22T10:00:00.000Z',
    });
    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      changelogAPI: {
        read: mocks.read,
        readRemote,
        readReleaseNotes: mocks.readReleaseNotes,
        listReleaseNotes: mocks.listReleaseNotes,
      },
    };
    renderTab();

    await waitFor(() => expect(readRemote).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText('当前版本: v0.4.9-alpha.89')).toBeInTheDocument());
    expect(screen.getByTestId('changelog-source')).toHaveTextContent('来自公开仓库');
    expect(screen.getByTestId('changelog-refresh')).toBeInTheDocument();
    expect(mocks.read).not.toHaveBeenCalled();
  });

  it('readRemote 不可用时回退到本地 read', async () => {
    renderTab();

    await waitFor(() => expect(mocks.read).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText('当前版本: v0.4.9-alpha.89')).toBeInTheDocument());
    expect(screen.getByTestId('changelog-source')).toHaveTextContent('应用内置');
  });

  it('点击刷新按钮以 force=true 调 readRemote（绕过主进程 TTL 缓存）', async () => {
    const readRemote = vi.fn().mockResolvedValue({
      source: 'remote',
      content: CHANGELOG,
      fetchedAt: '2026-12-22T10:00:00.000Z',
    });
    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      changelogAPI: {
        read: mocks.read,
        readRemote,
        readReleaseNotes: mocks.readReleaseNotes,
        listReleaseNotes: mocks.listReleaseNotes,
      },
    };
    renderTab();
    await waitFor(() => expect(readRemote).toHaveBeenCalledTimes(1));

    fireEvent.click(await screen.findByTestId('changelog-refresh'));

    await waitFor(() => expect(readRemote).toHaveBeenCalledWith(true));
  });
});
