import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { I18nProvider } from '../../../../shared/lib/i18n';
import type { ToolCall } from '../../../../shared/lib/store';
import { ToolCallCard } from '../ToolCallCard';

function renderCard(tc: ToolCall) {
  return render(
    <I18nProvider>
      <ToolCallCard tc={tc} toolName={tc.name} title={<span>{tc.name}</span>}>
        <div>body</div>
      </ToolCallCard>
    </I18nProvider>,
  );
}

describe('ToolCallCard structured envelope badges (P1-1)', () => {
  it('shows the typed error code chip with retryable hint for bash timeouts', () => {
    renderCard({
      id: 'c-1',
      name: 'bash',
      args: { command: 'sleep 30' },
      result: JSON.stringify({
        success: false,
        error: '命令执行超时（1 秒），子进程组已被终止',
        error_info: { code: 'timeout', retryable: true },
      }),
    });

    expect(screen.getByTestId('tool-error-code').textContent).toBe('超时 · 可重试');
  });

  it('shows the read display summary for read_file results', () => {
    renderCard({
      id: 'c-2',
      name: 'read_file',
      args: { path: 'a.txt' },
      result: JSON.stringify({
        total_lines: 3,
        content: 'a\nb\nc',
        display: { kind: 'read', summary: '3 行' },
      }),
    });

    expect(screen.getByTestId('tool-display-summary').textContent).toBe('3 行');
    expect(screen.queryByTestId('tool-error-code')).toBeNull();
  });

  it('suppresses both badges for blocked results', () => {
    renderCard({
      id: 'c-3',
      name: 'web_fetch',
      args: { url: 'https://x' },
      result: '需要登录',
      metadata: { blockReason: 'login_wall' },
    });

    expect(screen.queryByTestId('tool-error-code')).toBeNull();
    expect(screen.queryByTestId('tool-display-summary')).toBeNull();
  });
});
