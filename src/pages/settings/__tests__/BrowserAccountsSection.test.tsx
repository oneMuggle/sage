// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';
import { BrowserAccountsSection } from '../BrowserAccountsSection';

const mocks = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  fetchBrowserAccounts: vi.fn(),
  createBrowserAccount: vi.fn(),
  deleteBrowserAccount: vi.fn(),
  switchBrowserAccount: vi.fn(),
  startAccountLogin: vi.fn(),
  waitForSiteLogin: vi.fn(),
}));

vi.mock('sonner', () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

vi.mock('../../../shared/api/webAccessClient', () => ({
  fetchBrowserAccounts: mocks.fetchBrowserAccounts,
  createBrowserAccount: mocks.createBrowserAccount,
  deleteBrowserAccount: mocks.deleteBrowserAccount,
  switchBrowserAccount: mocks.switchBrowserAccount,
  startAccountLogin: mocks.startAccountLogin,
  waitForSiteLogin: mocks.waitForSiteLogin,
  isLoginInProgressError: (error: unknown) =>
    (error instanceof Error ? error.message : String(error)).includes('login_in_progress'),
}));

const ACCOUNT = {
  id: 'acct-a',
  label: '工作号',
  domain: 'cnki.net',
  color: '#2563eb',
  notes: null,
  is_default: true,
  created_at: 0,
  updated_at: 0,
};

function renderSection(): ReturnType<typeof render> {
  return render(
    <I18nProvider>
      <BrowserAccountsSection />
    </I18nProvider>,
  );
}

beforeEach(() => {
  Object.values(mocks).forEach((mock) => mock.mockReset());
  mocks.fetchBrowserAccounts.mockResolvedValue([ACCOUNT]);
  mocks.startAccountLogin.mockResolvedValue({ jobId: 'job-1', accountId: 'acct-a' });
  mocks.waitForSiteLogin.mockResolvedValue({ status: 'success', error: null });
});

describe('BrowserAccountsSection per-account login', () => {
  it('lists accounts grouped by domain', async () => {
    renderSection();
    expect(await screen.findByTestId('account-row-acct-a')).toBeTruthy();
    expect(screen.getByText('工作号')).toBeTruthy();
  });

  it('starts a login job for the account domain and reports success', async () => {
    renderSection();
    fireEvent.click(await screen.findByTestId('account-login-acct-a'));

    await waitFor(() =>
      expect(mocks.startAccountLogin).toHaveBeenCalledWith({
        url: 'https://cnki.net',
        accountId: 'acct-a',
        accountLabel: '工作号',
      }),
    );
    await waitFor(() => expect(mocks.waitForSiteLogin).toHaveBeenCalledWith('job-1'));
    await waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalled());
    // 登录成功后刷新账号列表（新建账号 / 凭据状态可能变化）
    await waitFor(() => expect(mocks.fetchBrowserAccounts).toHaveBeenCalledTimes(2));
  });

  it('disables the button and shows the waiting label while the job runs', async () => {
    let release: (value: { status: string; error: string | null }) => void = () => {};
    mocks.waitForSiteLogin.mockReturnValue(
      new Promise((resolve) => {
        release = resolve as (value: { status: string; error: string | null }) => void;
      }),
    );
    renderSection();
    fireEvent.click(await screen.findByTestId('account-login-acct-a'));

    await waitFor(() => {
      const button = screen.getByTestId('account-login-acct-a') as HTMLButtonElement;
      expect(button.disabled).toBe(true);
      expect(button.textContent).toContain('等待登录');
    });
    release({ status: 'success', error: null });
    await waitFor(() =>
      expect((screen.getByTestId('account-login-acct-a') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
  });

  it('maps 409 login_in_progress to the dedicated toast', async () => {
    mocks.startAccountLogin.mockRejectedValueOnce(
      Object.assign(new Error('login_in_progress'), { status: 409 }),
    );
    renderSection();
    fireEvent.click(await screen.findByTestId('account-login-acct-a'));
    await waitFor(() =>
      expect(mocks.toastError).toHaveBeenCalledWith('该账号已有登录窗口在等待操作'),
    );
  });

  it('maps a login_busy job failure to the busy toast', async () => {
    mocks.waitForSiteLogin.mockResolvedValueOnce({
      status: 'failed',
      error: 'login_busy: 当前对话已有登录窗口在等待操作',
    });
    renderSection();
    fireEvent.click(await screen.findByTestId('account-login-acct-a'));
    await waitFor(() =>
      expect(mocks.toastError).toHaveBeenCalledWith('当前会话已有登录窗口在等待操作'),
    );
  });

  it('surfaces generic login failures with the error text', async () => {
    mocks.waitForSiteLogin.mockResolvedValueOnce({
      status: 'failed',
      error: 'timeout',
    });
    renderSection();
    fireEvent.click(await screen.findByTestId('account-login-acct-a'));
    await waitFor(() =>
      expect(mocks.toastError).toHaveBeenCalledWith(expect.stringContaining('timeout')),
    );
  });
});
