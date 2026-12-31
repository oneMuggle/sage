import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { Notice } from '../Notice/Notice';

describe('Notice 统一提示横幅', () => {
  it('info 默认档：role=status + data-tone=info + 语义 token 类', () => {
    render(<Notice>同步完成</Notice>);
    const el = screen.getByRole('status');
    expect(el).toHaveTextContent('同步完成');
    expect(el).toHaveAttribute('data-tone', 'info');
    expect(el).toHaveClass('border-info/40');
    expect(el).toHaveClass('bg-info/5');
  });

  it('error 档使用 role=alert 与 error token', () => {
    render(<Notice tone="error">保存失败</Notice>);
    const el = screen.getByRole('alert');
    expect(el).toHaveAttribute('data-tone', 'error');
    expect(el).toHaveClass('border-error/40');
    expect(el).toHaveClass('bg-error/5');
  });

  it('warning 与 success 档渲染对应 token', () => {
    const { rerender } = render(<Notice tone="warning">注意</Notice>);
    expect(screen.getByRole('status')).toHaveClass('border-warning/40');
    rerender(<Notice tone="success">已保存</Notice>);
    expect(screen.getByRole('status')).toHaveClass('border-success/40');
  });

  it('icon=false 时不渲染默认图标', () => {
    const { container } = render(<Notice icon={false}>纯文本</Notice>);
    expect(container.querySelector('svg')).toBeNull();
  });

  it('默认渲染一个图标 svg', () => {
    const { container } = render(<Notice>带图标</Notice>);
    expect(container.querySelector('svg')).not.toBeNull();
  });

  it('actions 渲染在右侧动作区', () => {
    render(<Notice actions={<button type="button">重试</button>}>加载失败</Notice>);
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
  });
});
