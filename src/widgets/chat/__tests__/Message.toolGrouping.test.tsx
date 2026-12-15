// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';
import type { Message as MessageType } from '../../../shared/lib/store';
import { Message } from '../Message';

describe('Message tool-call category grouping', () => {
  it('groups consecutive bash calls into a collapsible Execute group', () => {
    const msg: MessageType = {
      id: 'm-group-1',
      session_id: 's1',
      role: 'assistant',
      content: '完成。',
      created_at: 0,
      tool_calls: [
        { name: 'bash', args: { command: 'echo step-1' }, result: 'step-1' },
        { name: 'bash', args: { command: 'echo step-2' }, result: 'step-2' },
      ],
    };
    render(
      <MemoryRouter>
        <I18nProvider defaultLocale="zh">
          <Message message={msg} />
        </I18nProvider>
      </MemoryRouter>,
    );
    const group = screen.getByTestId('tool-run-group');
    expect(group).toBeInTheDocument();
    // 完成态默认折叠：子项不渲染；展开后出现第一条命令
    expect(screen.queryByText(/echo step-1/)).toBeNull();
    fireEvent.click(screen.getByTestId('tool-run-group-toggle'));
    expect(screen.getAllByText(/echo step-1/).length).toBeGreaterThan(0);
  });
});
