// src/widgets/chat/__tests__/GenericToolCard.test.tsx
//
// 2026-12-06 工具卡展示重构：通用卡的等待审批状态 / 失败摘要 / 证据预览。
import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import { I18nProvider } from '../../../shared/lib/i18n';
import type { ToolCall } from '../../../shared/lib/store';
import { GenericToolCard } from '../GenericToolCard';

function makeTc(overrides: Partial<ToolCall> = {}): ToolCall {
  return { name: 'read_file', args: { path: 'src/x.ts' }, ...overrides };
}

function renderCard(tc: ToolCall) {
  return render(
    <I18nProvider>
      <GenericToolCard tc={tc} index={0} sessionId="s1" />
    </I18nProvider>,
  );
}

function seedPendingApproval(toolCallId: string) {
  usePermissionState.setState({
    pendingBySession: {
      s1: {
        request_id: 'req-1',
        tool_name: 'read_file',
        args_summary: '',
        risk: 'safe',
        message: '需要确认',
        created_at: 0,
        tool_call_id: toolCallId,
      },
    },
    currentRequest: null,
  });
}

beforeEach(() => {
  usePermissionState.setState({ pendingBySession: {}, currentRequest: null });
});

describe('GenericToolCard', () => {
  it('shows the waiting-approval state when a matching request is pending', () => {
    seedPendingApproval('call-1');
    renderCard(makeTc({ id: 'call-1' }));

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '等待审批');
  });

  it('stays running when the pending request belongs to another tool call', () => {
    seedPendingApproval('call-2');
    renderCard(makeTc({ id: 'call-1' }));

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '运行中');
  });

  it('renders an error summary from structured results', () => {
    renderCard(
      makeTc({
        name: 'bash',
        args: { command: 'npm test' },
        result: '{"exit_code":1,"stderr":"assertion failed at line 3\\nmore"}',
      }),
    );

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '失败');
    expect(screen.getByTestId('tool-error-summary').textContent).toBe('assertion failed at line 3');
  });

  it('previews read_file evidence instead of raw JSON', () => {
    renderCard(
      makeTc({
        result: JSON.stringify({ total_lines: 6, content: 'alpha\nbeta\ngamma\ndelta' }),
      }),
    );

    const evidence = screen.getByTestId('tool-evidence');
    expect(evidence.getAttribute('data-family')).toBe('read');
    expect(evidence.textContent).toContain('alpha');
    expect(evidence.textContent).not.toContain('total_lines');
  });

  it('renders edit_file diff lines', () => {
    renderCard(
      makeTc({
        name: 'edit_file',
        args: { file_path: 'src/x.ts', old_string: 'const a = 1;', new_string: 'const a = 2;' },
        result: '{"success":true}',
      }),
    );

    const evidence = screen.getByTestId('tool-evidence');
    expect(evidence.textContent).toContain('- const a = 1;');
    expect(evidence.textContent).toContain('+ const a = 2;');
  });

  it('allows expanding structured read errors without content', () => {
    renderCard(makeTc({ result: '{"is_error":true,"error":"ENOENT: no such file"}' }));

    const evidence = screen.getByTestId('tool-evidence');
    const toggle = within(evidence).getByTestId('tool-evidence-toggle');
    fireEvent.click(toggle);

    expect(within(evidence).getByTestId('tool-evidence-full').textContent).toContain('ENOENT');
  });

  it('shows a streaming args preview for draft tool calls (P2-O)', () => {
    renderCard(
      makeTc({
        name: 'write_file',
        args: {},
        streamingArgs: '{"path": "src/a.ts", "content": "x"}',
        streamingArgsLength: 380,
      }),
    );

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '运行中');
    expect(screen.getByTestId('tool-streaming-args').textContent).toContain('src/a.ts');
    expect(screen.getByTestId('tool-streaming-args-length').textContent).toBe('已生成 380 字符');
  });

  it('shows typed error code label with retryable hint for error_info envelopes (P1-1)', () => {
    renderCard(
      makeTc({
        name: 'bash',
        result: JSON.stringify({
          success: false,
          error: '命令执行超时（1 秒），子进程组已被终止',
          error_info: { code: 'timeout', retryable: true },
        }),
      }),
    );

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '失败');
    expect(screen.getByTestId('tool-error-code').textContent).toBe('超时 · 可重试');
  });

  it('shows non-retryable typed error code without the retryable suffix', () => {
    renderCard(
      makeTc({
        result: JSON.stringify({
          success: false,
          error: '文件不存在: /x',
          error_info: { code: 'not_found', retryable: false },
        }),
      }),
    );

    expect(screen.getByTestId('tool-error-code').textContent).toBe('未找到');
  });

  it('falls back to the tool_error label for unknown typed codes', () => {
    renderCard(makeTc({ result: JSON.stringify({ error_info: { code: 'quota_exceeded' } }) }));

    expect(screen.getByTestId('tool-error-code').textContent).toBe('工具错误');
  });

  it('prefers the typed error code over legacy prefix inference', () => {
    renderCard(
      makeTc({
        result: JSON.stringify({
          success: false,
          error: '[参数错误] x',
          error_info: { code: 'blocked', retryable: false },
        }),
      }),
    );

    expect(screen.getByTestId('tool-error-code').textContent).toBe('已拦截');
  });

  it('suppresses the typed error chip when the card is blocked', () => {
    renderCard(
      makeTc({
        name: 'web_fetch',
        result: '该页面需要登录后访问',
        metadata: { blockReason: 'login_wall' },
      }),
    );

    expect(screen.queryByTestId('tool-error-code')).toBeNull();
  });

  it('shows the structured display summary from the envelope', () => {
    renderCard(
      makeTc({
        name: 'bash',
        result: JSON.stringify({
          exit_code: 0,
          stdout: 'hi',
          display: { kind: 'terminal', summary: 'exit 0' },
        }),
      }),
    );

    expect(screen.getByTestId('tool-display-summary').textContent).toBe('exit 0');
    expect(screen.queryByTestId('tool-error-code')).toBeNull();
  });
});
