import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

import { I18nProvider } from '../../../lib/i18n';
import { ErrorState } from '../ErrorState';

describe('ErrorState', () => {
  it('renders default title and the message', () => {
    render(<ErrorState message="出大事了" />);
    expect(screen.getByText('出错了')).toBeInTheDocument();
    expect(screen.getByText('出大事了')).toBeInTheDocument();
  });

  it('renders custom title', () => {
    render(<ErrorState title="Custom" message="msg" />);
    expect(screen.getByText('Custom')).toBeInTheDocument();
  });

  it('renders retry button when onRetry provided and triggers callback', () => {
    const onRetry = vi.fn();
    render(<ErrorState message="msg" onRetry={onRetry} />);
    fireEvent.click(screen.getByText('重试'));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it('does NOT render retry button when onRetry omitted', () => {
    render(<ErrorState message="msg" />);
    expect(screen.queryByText('重试')).toBeNull();
  });

  it('has role=alert and aria-live=assertive', () => {
    const { container } = render(<ErrorState message="msg" />);
    const alert = container.querySelector('[role="alert"]');
    expect(alert).toBeInTheDocument();
    expect(alert).toHaveAttribute('aria-live', 'assertive');
  });

  it('不渲染隐藏的审计 copy spans（P0-4 清理）', () => {
    const { container } = render(<ErrorState message="msg" />);
    expect(container.querySelector('[data-testid^="error-state-copy"]')).toBeNull();
    expect(screen.queryByText('已复制快照')).toBeNull();
  });

  it('默认文案走 i18n（en locale）', () => {
    render(
      <I18nProvider defaultLocale="en">
        <ErrorState message="boom" onRetry={() => undefined} />
      </I18nProvider>,
    );
    expect(screen.getByText('Something went wrong')).toBeInTheDocument();
    expect(screen.getByText('Retry')).toBeInTheDocument();
  });
});
