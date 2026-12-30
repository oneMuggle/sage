/**
 * ApprovalDock — composer 上方非模态审批面板测试（2026-12-26）。
 *
 * 覆盖：会话级数据源（pendingBySession 隔离）/ dockSessionId 登记与清理 /
 * 非模态渲染 / 允许与 Ctrl+Enter 提交 / **Escape 不决定**（安全语义）/
 * 拒绝两步反馈。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import type { PermissionRequest } from '../../../shared/api';
import { I18nProvider } from '../../../shared/lib/i18n';
import { useStore } from '../../../shared/lib/store';
import { ApprovalDock } from '../ApprovalDock';

const invokeMock = vi.fn();
vi.mock('../../../shared/api/desktopInvoke', () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

vi.mock('sonner', () => ({
  toast: { error: vi.fn() },
}));

function makeRequest(overrides: Partial<PermissionRequest> = {}): PermissionRequest {
  return {
    request_id: 'req-dock-1',
    tool_name: 'terminal',
    args_summary: '{"command": "ls -la"}',
    risk: 'suspicious',
    message: 'execute 能力工具 terminal 需要用户逐次确认',
    created_at: 1753718400.123,
    ...overrides,
  };
}

function renderDock(sessionId: string | null = 'sess-1'): ReturnType<typeof render> {
  return render(
    <I18nProvider>
      <ApprovalDock sessionId={sessionId} />
    </I18nProvider>,
  );
}

beforeEach(() => {
  invokeMock.mockReset();
  invokeMock.mockResolvedValue({ ok: true });
  usePermissionState.setState({
    currentRequest: null,
    pendingBySession: {},
    dockSessionId: null,
  });
  useStore.setState({ sessions: [] });
});

describe('ApprovalDock', () => {
  it('renders nothing when the session has no pending request', () => {
    renderDock();
    expect(screen.queryByTestId('approval-dock')).toBeNull();
  });

  it('registers itself as dock owner for the session on mount and clears on unmount', () => {
    const { unmount } = renderDock('sess-1');
    expect(usePermissionState.getState().dockSessionId).toBe('sess-1');
    unmount();
    expect(usePermissionState.getState().dockSessionId).toBeNull();
  });

  it('renders the inline form for the session request (non-modal, no overlay)', () => {
    usePermissionState.getState().setFromEvent(makeRequest(), 'sess-1');
    renderDock('sess-1');
    expect(screen.getByTestId('approval-dock')).toBeInTheDocument();
    const card = screen.getByTestId('permission-approval-dialog');
    expect(card).toHaveAttribute('role', 'region');
    expect(card).toHaveTextContent('terminal');
    // 非模态：不再有全屏遮罩层
    expect(card.closest('.fixed.inset-0')).toBeNull();
  });

  it('does not display another session request', () => {
    usePermissionState.getState().setFromEvent(makeRequest(), 'sess-other');
    renderDock('sess-1');
    expect(screen.queryByTestId('approval-dock')).toBeNull();
  });

  it('approve click invokes permissions_answer with approved=true and clears the store', async () => {
    usePermissionState.getState().setFromEvent(makeRequest({ request_id: 'req-dock-2' }), 'sess-1');
    renderDock('sess-1');
    fireEvent.click(screen.getByTestId('permission-approve'));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith(
        'permissions_answer',
        expect.objectContaining({ requestId: 'req-dock-2', approved: true }),
      );
    });
    await waitFor(() => {
      expect(usePermissionState.getState().pendingBySession).toEqual({});
    });
    expect(screen.queryByTestId('approval-dock')).toBeNull();
  });

  it('Ctrl+Enter approves via keyboard inside the dock', async () => {
    usePermissionState.getState().setFromEvent(makeRequest({ request_id: 'req-dock-3' }), 'sess-1');
    renderDock('sess-1');
    fireEvent.keyDown(screen.getByTestId('permission-approval-dialog').parentElement!, {
      key: 'Enter',
      ctrlKey: true,
    });
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith(
        'permissions_answer',
        expect.objectContaining({ requestId: 'req-dock-3', approved: true }),
      );
    });
  });

  it('Escape does NOT decide inside the dock (security semantics)', () => {
    usePermissionState.getState().setFromEvent(makeRequest({ request_id: 'req-dock-4' }), 'sess-1');
    renderDock('sess-1');
    fireEvent.keyDown(screen.getByTestId('permission-approval-dialog').parentElement!, {
      key: 'Escape',
    });
    expect(invokeMock).not.toHaveBeenCalled();
    // 审批仍挂起（未被误拒）
    expect(usePermissionState.getState().pendingBySession['sess-1']?.request_id).toBe('req-dock-4');
  });

  it('deny click expands feedback first without submitting', () => {
    usePermissionState.getState().setFromEvent(makeRequest({ request_id: 'req-dock-5' }), 'sess-1');
    renderDock('sess-1');
    fireEvent.click(screen.getByTestId('permission-deny'));
    expect(screen.getByTestId('permission-deny-feedback')).toBeInTheDocument();
    expect(invokeMock).not.toHaveBeenCalled();
  });

  it('shows the countdown row for the pending approval (P0-2)', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      const nowSecs = Date.now() / 1000;
      usePermissionState.getState().setFromEvent(
        makeRequest({ created_at: nowSecs, expires_at: nowSecs + 90 }),
        'sess-1',
      );
      renderDock('sess-1');
      // 横幅让位给 Dock 后，倒计时由 Dock 自己展示
      const countdown = screen.getByTestId('approval-dock-countdown');
      expect(countdown).toHaveTextContent('剩余 1:30');
    } finally {
      vi.useRealTimers();
    }
  });
});
