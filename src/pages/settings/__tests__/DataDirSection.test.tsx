// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';
import { DataDirSection } from '../DataDirSection';

const DEFAULT_STATE = {
  isPackaged: true,
  currentUserDataDir: 'C:\\Users\\u\\AppData\\Roaming\\Sage',
  currentHomeDir: 'C:\\Users\\u\\.sage',
  defaultUserDataDir: 'C:\\Users\\u\\AppData\\Roaming\\Sage',
  isCustom: false,
  envOverride: false,
};

function installBridge(overrides: Partial<Record<string, unknown>> = {}) {
  const dataDir = {
    getState: vi.fn(async () => ({ ...DEFAULT_STATE })),
    migrate: vi.fn(async (targetDir: string) => ({
      ok: true,
      targetDir,
      restartRequired: true,
      files: 5,
      bytes: 1024,
      skippedSymlinks: 0,
      copiedHome: true,
    })),
    relaunch: vi.fn(async () => ({ ok: true })),
    ...overrides,
  };
  const selectDirectory = vi.fn(async () => 'D:\\SageData');
  (window as unknown as { electronAPI?: unknown }).electronAPI = { dataDir, selectDirectory };
  return { dataDir, selectDirectory };
}

function renderSection() {
  return render(
    <I18nProvider defaultLocale="zh">
      <DataDirSection />
    </I18nProvider>,
  );
}

describe('DataDirSection', () => {
  afterEach(() => {
    delete (window as { electronAPI?: unknown }).electronAPI;
  });

  it('renders nothing without the electronAPI.dataDir bridge (web mode)', () => {
    const { container } = renderSection();
    expect(container.querySelector('[data-testid="data-dir-section"]')).toBeNull();
  });

  it('shows current dirs and default badge', async () => {
    installBridge();
    renderSection();
    expect(await screen.findByTestId('data-dir-current')).toHaveTextContent(
      'C:\\Users\\u\\AppData\\Roaming\\Sage',
    );
    expect(screen.getByTestId('data-dir-home')).toHaveTextContent('C:\\Users\\u\\.sage');
    expect(screen.getByTestId('data-dir-badge')).toHaveTextContent('默认');
    expect(screen.queryByTestId('data-dir-revert')).toBeNull();
    expect(screen.getByTestId('data-dir-change')).not.toBeDisabled();
  });

  it('migrates to a picked directory then offers restart', async () => {
    const { dataDir, selectDirectory } = installBridge();
    renderSection();
    await screen.findByTestId('data-dir-current');

    fireEvent.click(screen.getByTestId('data-dir-change'));
    expect(await screen.findByTestId('data-dir-confirm')).toHaveTextContent('D:\\SageData');
    expect(selectDirectory).toHaveBeenCalledWith(
      expect.objectContaining({ intent: 'create', defaultPath: DEFAULT_STATE.currentUserDataDir }),
    );

    fireEvent.click(screen.getByTestId('data-dir-confirm-button'));
    expect(await screen.findByTestId('data-dir-done')).toBeInTheDocument();
    expect(dataDir.migrate).toHaveBeenCalledWith('D:\\SageData');
    expect(dataDir.getState).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByTestId('data-dir-restart'));
    await waitFor(() => expect(dataDir.relaunch).toHaveBeenCalledTimes(1));
  });

  it('cancelling the confirm step returns to idle without migrating', async () => {
    const { dataDir } = installBridge();
    renderSection();
    await screen.findByTestId('data-dir-current');
    fireEvent.click(screen.getByTestId('data-dir-change'));
    await screen.findByTestId('data-dir-confirm');
    fireEvent.click(screen.getByTestId('data-dir-cancel'));
    expect(screen.queryByTestId('data-dir-confirm')).toBeNull();
    expect(dataDir.migrate).not.toHaveBeenCalled();
  });

  it('shows an error message when migration fails and no restart button', async () => {
    installBridge({
      migrate: vi.fn(async () => ({
        ok: false,
        code: 'target-not-empty',
        error: '迁移目标目录非空',
      })),
    });
    renderSection();
    await screen.findByTestId('data-dir-current');
    fireEvent.click(screen.getByTestId('data-dir-change'));
    await screen.findByTestId('data-dir-confirm');
    fireEvent.click(screen.getByTestId('data-dir-confirm-button'));
    const error = await screen.findByTestId('data-dir-error');
    expect(error).toHaveTextContent('目标目录非空');
    expect(screen.queryByTestId('data-dir-restart')).toBeNull();
  });

  it('offers revert to default when the location is custom', async () => {
    const { dataDir } = installBridge({
      getState: vi.fn(async () => ({
        ...DEFAULT_STATE,
        currentUserDataDir: 'D:\\SageData',
        currentHomeDir: 'D:\\SageData\\.sage',
        isCustom: true,
      })),
    });
    renderSection();
    expect(await screen.findByTestId('data-dir-badge')).toHaveTextContent('自定义');
    fireEvent.click(screen.getByTestId('data-dir-revert'));
    expect(await screen.findByTestId('data-dir-confirm')).toHaveTextContent(
      DEFAULT_STATE.defaultUserDataDir,
    );
    fireEvent.click(screen.getByTestId('data-dir-confirm-button'));
    await screen.findByTestId('data-dir-done');
    expect(dataDir.migrate).toHaveBeenCalledWith(DEFAULT_STATE.defaultUserDataDir);
  });

  it('disables changes when SAGE_USER_DATA_DIR overrides the location', async () => {
    installBridge({
      getState: vi.fn(async () => ({ ...DEFAULT_STATE, envOverride: true })),
    });
    renderSection();
    await screen.findByTestId('data-dir-current');
    expect(screen.getByTestId('data-dir-change')).toBeDisabled();
    expect(screen.getByTestId('data-dir-env-note')).toBeInTheDocument();
  });

  it('disables changes in dev (not packaged) builds', async () => {
    installBridge({
      getState: vi.fn(async () => ({ ...DEFAULT_STATE, isPackaged: false })),
    });
    renderSection();
    await screen.findByTestId('data-dir-current');
    expect(screen.getByTestId('data-dir-change')).toBeDisabled();
    expect(screen.getByTestId('data-dir-devmode-note')).toBeInTheDocument();
  });
});
