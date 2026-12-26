/**
 * ApprovalDialog — M1 工具审批模态框渲染 + 应答行为测试。
 *
 * 策略:
 *   - mock desktopInvoke.invoke（与 useChat.test.ts 同约定）,验证
 *     permissions_answer 的调用参数与 store 清理。
 *   - mock sonner.toast,验证 ok=false / 抛错时的错误暴露。
 *   - 用 usePermissionState.setState 直接灌入请求（store 单元测试已覆盖
 *     setFromEvent,这里只关心「store 有请求 → 对话框行为」）。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import type { PermissionRequest } from '../../../shared/api';
import { I18nProvider } from '../../../shared/lib/i18n';
import { useStore, type Session } from '../../../shared/lib/store';
import { ApprovalDialog } from '../ApprovalDialog';

const invokeMock = vi.fn();
vi.mock('../../../shared/api/desktopInvoke', () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

const toastErrorMock = vi.fn();
vi.mock('sonner', () => ({
  toast: { error: (...args: unknown[]) => toastErrorMock(...args) },
}));

function makeRequest(overrides: Partial<PermissionRequest> = {}): PermissionRequest {
  return {
    request_id: 'req-42',
    tool_name: 'terminal',
    args_summary: '{"command": "rm -rf /tmp/x"}',
    risk: 'destructive',
    message: 'execute 能力工具 terminal 需要用户逐次确认',
    created_at: 1753718400.123,
    ...overrides,
  };
}

function renderDialog(): void {
  render(
    <I18nProvider>
      <ApprovalDialog />
    </I18nProvider>,
  );
}

function seedRequest(
  overrides: Partial<PermissionRequest> = {},
  sessionId?: string,
): PermissionRequest {
  const req = makeRequest(overrides);
  usePermissionState.getState().setFromEvent(req, sessionId);
  return req;
}

function seedSession(overrides: Partial<Session> = {}): Session {
  const session: Session = {
    id: 'sess-abc',
    title: '重构认证模块',
    created_at: 1753718400000,
    updated_at: 1753718400000,
    last_message_at: null,
    message_count: 0,
    is_pinned: false,
    ...overrides,
  };
  useStore.setState({ sessions: [session] });
  return session;
}

beforeEach(() => {
  invokeMock.mockReset();
  toastErrorMock.mockReset();
  invokeMock.mockResolvedValue({ ok: true });
  usePermissionState.setState({
    currentRequest: null,
    pendingBySession: {},
    dockSessionId: null,
  });
  useStore.setState({ sessions: [] });
});

describe('ApprovalDialog', () => {
  it('renders nothing when no request is pending', () => {
    renderDialog();
    expect(screen.queryByTestId('permission-approval-dialog')).toBeNull();
  });

  it('renders tool name, risk badge, message and args when store has a request', () => {
    seedRequest();
    renderDialog();

    expect(screen.getByTestId('permission-approval-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('permission-tool-name')).toHaveTextContent('terminal');
    expect(screen.getByTestId('permission-risk-badge')).toHaveTextContent('危险');
    expect(screen.getByTestId('permission-message')).toHaveTextContent(
      'execute 能力工具 terminal 需要用户逐次确认',
    );
    expect(screen.getByTestId('permission-args')).toHaveTextContent('rm -rf /tmp/x');
  });

  it('shows the owning plugin banner when backend injected plugin_name (R108)', () => {
    seedRequest({ tool_name: 'plugin__demo__echo', plugin_name: 'demo' });
    renderDialog();

    expect(screen.getByTestId('permission-tool-name')).toHaveTextContent('plugin__demo__echo');
    expect(screen.getByTestId('permission-plugin-context')).toHaveTextContent('所属插件: demo');
  });

  it('omits the plugin banner for non-plugin tools (R108)', () => {
    seedRequest();
    renderDialog();

    expect(screen.queryByTestId('permission-plugin-context')).toBeNull();
  });

  it('shows the source session title when the request comes from a session', () => {
    seedSession({ id: 'sess-abc', title: '重构认证模块' });
    seedRequest({}, 'sess-abc');
    renderDialog();

    const ctx = screen.getByTestId('permission-session-context');
    expect(ctx).toHaveTextContent('来自会话');
    expect(ctx).toHaveTextContent('重构认证模块');
  });

  it('falls back to the session id prefix when the session title is unknown', () => {
    seedRequest({}, 'sess-xyz');
    renderDialog();

    expect(screen.getByTestId('permission-session-context')).toHaveTextContent('sess-xyz');
  });

  it('omits the session banner for requests without a session (remote MCP)', () => {
    seedRequest();
    renderDialog();

    expect(screen.queryByTestId('permission-session-context')).toBeNull();
  });

  it('renders long command arguments in full without CSS truncation', () => {
    const longCommand = 'echo ' + 'a'.repeat(600);
    seedRequest({ args_summary: JSON.stringify({ command: longCommand }) });
    renderDialog();

    const args = screen.getByTestId('permission-args');
    expect(args).toHaveTextContent(longCommand);
    expect(args.className).not.toContain('truncate');
  });

  it('renders neutral/amber badges for safe/suspicious risk levels', () => {
    seedRequest({ risk: 'suspicious' });
    const { unmount } = render(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );
    expect(screen.getByTestId('permission-risk-badge')).toHaveTextContent('可疑');
    unmount();

    // 2026-09 修复: 后到者不再覆盖已展示请求 —— 先 resolve 再投递新请求
    usePermissionState.getState().resolve();
    usePermissionState.getState().setFromEvent(makeRequest({ risk: 'safe' }));
    render(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );
    const badges = screen.getAllByTestId('permission-risk-badge');
    expect(badges[badges.length - 1]).toHaveTextContent('安全');
  });

  it('approve click invokes permissions_answer with approved=true and clears the store', async () => {
    seedRequest({ request_id: 'req-approve' });
    renderDialog();

    fireEvent.click(screen.getByTestId('permission-approve'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('permissions_answer', {
        requestId: 'req-approve',
        approved: true,
        remember: false,
        rememberScope: 'tool',
        rememberDuration: 'permanent',
        reason: '',
      });
    });
    await waitFor(() => {
      expect(usePermissionState.getState().currentRequest).toBeNull();
    });
    expect(screen.queryByTestId('permission-approval-dialog')).toBeNull();
    expect(toastErrorMock).not.toHaveBeenCalled();
  });

  it('remember checkbox is forwarded as remember=true', async () => {
    seedRequest({ request_id: 'req-remember' });
    renderDialog();

    fireEvent.click(screen.getByTestId('permission-remember'));
    fireEvent.click(screen.getByTestId('permission-approve'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('permissions_answer', {
        requestId: 'req-remember',
        approved: true,
        remember: true,
        rememberScope: 'tool',
        rememberDuration: 'permanent',
        reason: '',
      });
    });
  });

  it('does not show remember scope choices for non-plugin requests', () => {
    seedRequest({ request_id: 'req-non-plugin' });
    renderDialog();

    fireEvent.click(screen.getByTestId('permission-remember'));

    expect(screen.queryByTestId('permission-remember-scope')).toBeNull();
  });

  it('plugin request can explicitly remember the whole plugin', async () => {
    seedRequest({
      request_id: 'req-plugin-scope',
      tool_name: 'plugin__demo__hello',
      plugin_name: 'demo',
    });
    renderDialog();

    expect(screen.queryByTestId('permission-remember-scope')).toBeNull();
    fireEvent.click(screen.getByTestId('permission-remember'));

    const scope = screen.getByTestId('permission-remember-scope');
    expect(scope).toHaveTextContent('plugin__demo__hello');
    expect(scope).toHaveTextContent('plugin__demo__*');
    expect((screen.getByTestId('permission-remember-scope-tool') as HTMLInputElement).checked).toBe(
      true,
    );

    fireEvent.click(screen.getByTestId('permission-remember-scope-plugin'));
    expect(screen.getByTestId('permission-remember-scope-plugin-warning')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('permission-approve'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('permissions_answer', {
        requestId: 'req-plugin-scope',
        approved: true,
        remember: true,
        rememberScope: 'plugin',
        rememberDuration: 'permanent',
        reason: '',
      });
    });
  });

  it('shows duration choices only when remember is checked, permanent by default', () => {
    seedRequest({ request_id: 'req-duration-visibility' });
    renderDialog();

    expect(screen.queryByTestId('permission-remember-duration')).toBeNull();
    fireEvent.click(screen.getByTestId('permission-remember'));

    expect(screen.getByTestId('permission-remember-duration')).toBeInTheDocument();
    expect(
      (screen.getByTestId('permission-remember-duration-permanent') as HTMLInputElement).checked,
    ).toBe(true);
    expect(
      (screen.getByTestId('permission-remember-duration-session') as HTMLInputElement).checked,
    ).toBe(false);
  });

  it('forwards rememberDuration=session when session-only is chosen', async () => {
    seedRequest({ request_id: 'req-duration-session' });
    renderDialog();

    fireEvent.click(screen.getByTestId('permission-remember'));
    fireEvent.click(screen.getByTestId('permission-remember-duration-session'));
    fireEvent.click(screen.getByTestId('permission-approve'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('permissions_answer', {
        requestId: 'req-duration-session',
        approved: true,
        remember: true,
        rememberScope: 'tool',
        rememberDuration: 'session',
        reason: '',
      });
    });
  });

  it('combines whole-plugin scope with session duration', async () => {
    seedRequest({
      request_id: 'req-duration-plugin-session',
      tool_name: 'plugin__demo__hello',
      plugin_name: 'demo',
    });
    renderDialog();

    fireEvent.click(screen.getByTestId('permission-remember'));
    fireEvent.click(screen.getByTestId('permission-remember-scope-plugin'));
    fireEvent.click(screen.getByTestId('permission-remember-duration-session'));
    fireEvent.click(screen.getByTestId('permission-approve'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('permissions_answer', {
        requestId: 'req-duration-plugin-session',
        approved: true,
        remember: true,
        rememberScope: 'plugin',
        rememberDuration: 'session',
        reason: '',
      });
    });
  });

  it('resets remember duration to permanent when a new request arrives', async () => {
    seedRequest({ request_id: 'req-duration-a' });
    const { rerender } = render(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('permission-remember'));
    fireEvent.click(screen.getByTestId('permission-remember-duration-session'));
    expect(
      (screen.getByTestId('permission-remember-duration-session') as HTMLInputElement).checked,
    ).toBe(true);

    usePermissionState.getState().setFromEvent(makeRequest({ request_id: 'req-duration-b' }));
    rerender(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );

    await waitFor(() => {
      expect((screen.getByTestId('permission-remember') as HTMLInputElement).checked).toBe(false);
    });
    fireEvent.click(screen.getByTestId('permission-remember'));
    expect(
      (screen.getByTestId('permission-remember-duration-permanent') as HTMLInputElement).checked,
    ).toBe(true);
  });

  it('deny click expands feedback input first, second click submits with empty reason', async () => {
    seedRequest({ request_id: 'req-deny' });
    renderDialog();

    // 第一次点击：展开反馈输入框，不提交
    fireEvent.click(screen.getByTestId('permission-deny'));
    expect(screen.getByTestId('permission-deny-reason')).toBeInTheDocument();
    expect(invokeMock).not.toHaveBeenCalled();

    // 第二次点击（按钮变「确认拒绝」）：留空提交
    fireEvent.click(screen.getByTestId('permission-deny'));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('permissions_answer', {
        requestId: 'req-deny',
        approved: false,
        remember: false,
        rememberScope: 'tool',
        rememberDuration: 'permanent',
        reason: '',
      });
    });
    await waitFor(() => {
      expect(usePermissionState.getState().currentRequest).toBeNull();
    });
  });

  it('deny with user feedback forwards trimmed reason to permissions_answer (ZCode freeText)', async () => {
    seedRequest({ request_id: 'req-feedback' });
    renderDialog();

    fireEvent.click(screen.getByTestId('permission-deny'));
    fireEvent.change(screen.getByTestId('permission-deny-reason'), {
      target: { value: '  路径不对，应该写到 docs/ 目录  ' },
    });
    fireEvent.click(screen.getByTestId('permission-deny'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('permissions_answer', {
        requestId: 'req-feedback',
        approved: false,
        remember: false,
        rememberScope: 'tool',
        rememberDuration: 'permanent',
        reason: '路径不对，应该写到 docs/ 目录',
      });
    });
  });

  it('surfaces toast but still clears the store when backend answers ok=false', async () => {
    invokeMock.mockResolvedValueOnce({ ok: false, error: 'unknown_or_expired' });
    seedRequest({ request_id: 'req-expired' });
    renderDialog();

    fireEvent.click(screen.getByTestId('permission-approve'));

    await waitFor(() => {
      expect(toastErrorMock).toHaveBeenCalled();
    });
    expect(String(toastErrorMock.mock.calls[0][0])).toContain('unknown_or_expired');
    await waitFor(() => {
      expect(usePermissionState.getState().currentRequest).toBeNull();
    });
  });

  it('surfaces toast but still clears the store when invoke throws (IPC failure)', async () => {
    invokeMock.mockRejectedValueOnce(new Error('bridge down'));
    seedRequest({ request_id: 'req-ipc-fail' });
    renderDialog();

    // 拒绝两段式：先展开反馈输入框，再确认提交
    fireEvent.click(screen.getByTestId('permission-deny'));
    fireEvent.click(screen.getByTestId('permission-deny'));

    await waitFor(() => {
      expect(toastErrorMock).toHaveBeenCalled();
    });
    expect(String(toastErrorMock.mock.calls[0][0])).toContain('bridge down');
    await waitFor(() => {
      expect(usePermissionState.getState().currentRequest).toBeNull();
    });
  });

  it('resets remember checkbox when a new request arrives', async () => {
    seedRequest({ request_id: 'req-a' });
    const { rerender } = render(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('permission-remember'));
    expect((screen.getByTestId('permission-remember') as HTMLInputElement).checked).toBe(true);

    // 新请求替换 — 组件不卸载,局部 state 必须重置
    usePermissionState.getState().setFromEvent(makeRequest({ request_id: 'req-b' }));
    rerender(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );

    await waitFor(() => {
      expect((screen.getByTestId('permission-remember') as HTMLInputElement).checked).toBe(false);
    });
  });

  it('resets plugin remember scope when a new request arrives', async () => {
    seedRequest({
      request_id: 'req-plugin-a',
      tool_name: 'plugin__demo__hello',
      plugin_name: 'demo',
    });
    const { rerender } = render(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('permission-remember'));
    fireEvent.click(screen.getByTestId('permission-remember-scope-plugin'));
    expect(
      (screen.getByTestId('permission-remember-scope-plugin') as HTMLInputElement).checked,
    ).toBe(true);

    usePermissionState.getState().setFromEvent(
      makeRequest({
        request_id: 'req-plugin-b',
        tool_name: 'plugin__demo__hello',
        plugin_name: 'demo',
      }),
    );
    rerender(
      <I18nProvider>
        <ApprovalDialog />
      </I18nProvider>,
    );

    await waitFor(() => {
      expect((screen.getByTestId('permission-remember') as HTMLInputElement).checked).toBe(false);
    });
    fireEvent.click(screen.getByTestId('permission-remember'));
    expect((screen.getByTestId('permission-remember-scope-tool') as HTMLInputElement).checked).toBe(
      true,
    );
    expect(
      (screen.getByTestId('permission-remember-scope-plugin') as HTMLInputElement).checked,
    ).toBe(false);
  });

  // U15: 写类工具 diff 预览 — 有 diff_preview 时展示, 用户不再"盲批"
  it('renders diff preview when the request carries one', () => {
    seedRequest({
      tool_name: 'write_file',
      diff_preview: '--- a/main.py\n+++ b/main.py\n@@ -1,1 +1,1 @@\n-old\n+new',
    });
    renderDialog();

    const diff = screen.getByTestId('permission-diff');
    expect(diff).toBeInTheDocument();
    expect(diff).toHaveTextContent('-old');
    expect(diff).toHaveTextContent('+new');
  });

  it('omits the diff section when no preview is present', () => {
    seedRequest({ tool_name: 'terminal' });
    renderDialog();

    expect(screen.queryByTestId('permission-diff')).toBeNull();
    expect(screen.getByTestId('permission-args')).toBeInTheDocument();
  });

  it('Ctrl/Cmd+Enter approves the request via keyboard', async () => {
    seedRequest();
    renderDialog();
    const overlay = screen.getByTestId('permission-approval-dialog').parentElement!;
    fireEvent.keyDown(overlay, { key: 'Enter', ctrlKey: true });
    await waitFor(() =>
      expect(invokeMock).toHaveBeenCalledWith(
        'permissions_answer',
        expect.objectContaining({ requestId: 'req-42', approved: true }),
      ),
    );
  });

  it('Cmd+Enter also approves the request via keyboard', async () => {
    seedRequest();
    renderDialog();
    const overlay = screen.getByTestId('permission-approval-dialog').parentElement!;
    fireEvent.keyDown(overlay, { key: 'Enter', metaKey: true });
    await waitFor(() =>
      expect(invokeMock).toHaveBeenCalledWith(
        'permissions_answer',
        expect.objectContaining({ requestId: 'req-42', approved: true }),
      ),
    );
  });

  it('Esc denies the request via keyboard', async () => {
    seedRequest();
    renderDialog();
    const overlay = screen.getByTestId('permission-approval-dialog').parentElement!;
    fireEvent.keyDown(overlay, { key: 'Escape' });
    await waitFor(() =>
      expect(invokeMock).toHaveBeenCalledWith(
        'permissions_answer',
        expect.objectContaining({ requestId: 'req-42', approved: false }),
      ),
    );
  });

  it('Ctrl+Enter inside the deny feedback textarea denies with reason instead of approving', async () => {
    seedRequest();
    renderDialog();
    fireEvent.click(screen.getByTestId('permission-deny'));
    const textarea = screen.getByTestId('permission-deny-reason');
    fireEvent.change(textarea, { target: { value: '路径不对' } });
    fireEvent.keyDown(textarea, { key: 'Enter', ctrlKey: true });
    await waitFor(() =>
      expect(invokeMock).toHaveBeenCalledWith(
        'permissions_answer',
        expect.objectContaining({ requestId: 'req-42', approved: false, reason: '路径不对' }),
      ),
    );
    expect(invokeMock).not.toHaveBeenCalledWith(
      'permissions_answer',
      expect.objectContaining({ approved: true }),
    );
  });
});

// ============================================================================
// 2026-12-26：Chat 页 ApprovalDock 让位
// ============================================================================

describe('ApprovalDialog — dock yield', () => {
  it('yields to the chat ApprovalDock when dockSessionId matches the request session', () => {
    seedRequest({ request_id: 'req-dock' }, 'sess-1');
    usePermissionState.setState({ dockSessionId: 'sess-1' });
    renderDialog();
    expect(screen.queryByTestId('permission-approval-dialog')).toBeNull();
  });

  it('still renders when the dock owns another session', () => {
    seedRequest({ request_id: 'req-dock2' }, 'sess-1');
    usePermissionState.setState({ dockSessionId: 'sess-other' });
    renderDialog();
    expect(screen.getByTestId('permission-approval-dialog')).toBeInTheDocument();
  });
});
