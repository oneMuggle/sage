import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { EmptyState } from '../EmptyState/EmptyState';

describe('EmptyState 空态占位', () => {
  it('渲染标题与描述', () => {
    render(<EmptyState title="暂无对话记录" description="开始一个新对话试试" />);
    expect(screen.getByText('暂无对话记录')).toBeInTheDocument();
    expect(screen.getByText('开始一个新对话试试')).toBeInTheDocument();
  });

  it('compact 档使用紧凑内边距与字号', () => {
    const { container } = render(<EmptyState title="暂无对话记录" compact />);
    const root = container.firstElementChild as HTMLElement;
    expect(root).toHaveClass('px-3');
    expect(root).toHaveClass('py-4');
    expect(root).toHaveClass('text-xs');
  });

  it('默认档使用宽松内边距', () => {
    const { container } = render(<EmptyState title="空" />);
    const root = container.firstElementChild as HTMLElement;
    expect(root).toHaveClass('px-6');
    expect(root).toHaveClass('py-8');
  });

  it('支持 icon 与 action', () => {
    render(
      <EmptyState
        title="空"
        icon={<span data-testid="empty-icon">◇</span>}
        action={<button type="button">新建</button>}
      />,
    );
    expect(screen.getByTestId('empty-icon')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新建' })).toBeInTheDocument();
  });
});
