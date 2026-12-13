// src/widgets/chat/toolRenderers/__tests__/BashToolRenderer.waiting.test.tsx
//
// 2026-12-06：专用卡共享外壳（ToolCallCard）的「等待审批」状态。
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { usePermissionState } from '../../../../entities/permission/permissionState';
import { I18nProvider } from '../../../../shared/lib/i18n';
import type { ToolCall } from '../../../../shared/lib/store';
import { BashToolRenderer } from '../BashToolRenderer';

beforeEach(() => {
  usePermissionState.setState({ pendingBySession: {}, currentRequest: null });
});

function renderBash(tc: ToolCall) {
  return render(
    <I18nProvider>
      <BashToolRenderer tc={tc} />
    </I18nProvider>,
  );
}

describe('BashToolRenderer waiting approval', () => {
  it('shows the waiting state on the shared card shell when the tool call is pending', () => {
    usePermissionState.setState({
      pendingBySession: {
        s1: {
          request_id: 'req-1',
          tool_name: 'bash',
          args_summary: '',
          risk: 'destructive',
          message: '需要确认',
          created_at: 0,
          tool_call_id: 'call-9',
        },
      },
      currentRequest: null,
    });

    renderBash({ id: 'call-9', name: 'bash', args: { command: 'rm -rf build' } });

    expect(screen.getByTestId('tool-call-status')).toHaveAttribute('aria-label', '等待审批');
  });

  it('stays running for unrelated pending approvals', () => {
    usePermissionState.setState({
      pendingBySession: {
        s1: {
          request_id: 'req-1',
          tool_name: 'bash',
          args_summary: '',
          risk: 'safe',
          message: '需要确认',
          created_at: 0,
          tool_call_id: 'call-other',
        },
      },
      currentRequest: null,
    });

    renderBash({ id: 'call-9', name: 'bash', args: { command: 'ls' } });

    expect(screen.getByTestId('tool-call-status')).toHaveAttribute('aria-label', '运行中');
  });
});
