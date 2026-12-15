import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import { I18nProvider } from '../../../shared/lib/i18n';
import { ToolRunGroupCard } from '../ToolRunGroupCard';

const renderCard = (ui: React.ReactElement) =>
  render(<I18nProvider defaultLocale="zh">{ui}</I18nProvider>);

afterEach(() => {
  usePermissionState.setState({ pendingBySession: {}, currentRequest: null });
});

describe('ToolRunGroupCard', () => {
  const items = [
    { tc: { name: 'bash', args: { command: 'ls' }, result: 'ok' }, idx: 0 },
    { tc: { name: 'bash', args: { command: 'pwd' }, result: 'ok' }, idx: 1 },
  ];

  it('renders category label + count and starts collapsed when all completed', () => {
    renderCard(
      <ToolRunGroupCard
        category="execute"
        items={items}
        status="success"
        renderItem={(t) => <span key={String(t.args.command)}>{String(t.args.command)}</span>}
      />,
    );
    const toggle = screen.getByTestId('tool-run-group-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent('执行命令');
    expect(toggle).toHaveTextContent('2');
    expect(screen.queryByText('ls')).toBeNull();
  });

  it('starts expanded while running and collapses on completion', () => {
    const { rerender } = renderCard(
      <ToolRunGroupCard
        category="execute"
        items={items}
        status="running"
        renderItem={(t) => <span key={String(t.args.command)}>{String(t.args.command)}</span>}
      />,
    );
    expect(screen.getByTestId('tool-run-group-toggle')).toHaveAttribute('aria-expanded', 'true');
    rerender(
      <I18nProvider defaultLocale="zh">
        <ToolRunGroupCard
          category="execute"
          items={items}
          status="success"
          renderItem={(t) => <span key={String(t.args.command)}>{String(t.args.command)}</span>}
        />
      </I18nProvider>,
    );
    expect(screen.getByTestId('tool-run-group-toggle')).toHaveAttribute('aria-expanded', 'false');
  });

  it('expands children on toggle click', () => {
    renderCard(
      <ToolRunGroupCard
        category="explore"
        items={[
          { tc: { name: 'read_file', args: { path: 'a.ts' }, result: 'ok' }, idx: 0 },
          { tc: { name: 'read_file', args: { path: 'b.ts' }, result: 'ok' }, idx: 1 },
        ]}
        status="success"
        renderItem={(t) => <span key={String(t.args.path)}>{String(t.args.path)}</span>}
      />,
    );
    fireEvent.click(screen.getByTestId('tool-run-group-toggle'));
    expect(screen.getByText('a.ts')).toBeTruthy();
    expect(screen.getByText('b.ts')).toBeTruthy();
  });

  it('shows waiting-approval status when a child awaits permission', () => {
    usePermissionState.setState({
      pendingBySession: { s1: { tool_call_id: 'tc-1' } as never },
    });
    renderCard(
      <ToolRunGroupCard
        category="execute"
        items={[
          { tc: { id: 'tc-1', name: 'bash', args: { command: 'ls' }, result: undefined }, idx: 0 },
          { tc: { id: 'tc-2', name: 'bash', args: { command: 'pwd' }, result: 'ok' }, idx: 1 },
        ]}
        status="running"
        renderItem={(t) => <span key={String(t.args.command)}>{String(t.args.command)}</span>}
      />,
    );
    expect(screen.getByLabelText('等待审批')).toBeTruthy();
  });
});
