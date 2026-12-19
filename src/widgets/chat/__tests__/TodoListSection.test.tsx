import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { TodoItem } from '../../../shared/api';
import { TodoListSection } from '../progress/TodoListSection';

const TODOS: TodoItem[] = [
  { content: '调研方案', status: 'completed' },
  { content: '写实现', status: 'in_progress', activeForm: '正在写实现' },
  { content: '补测试', status: 'pending' },
];

describe('TodoListSection', () => {
  it('renders all items with status glyphs', () => {
    render(<TodoListSection todos={TODOS} />);
    expect(screen.getByTestId('todo-list')).toBeInTheDocument();
    expect(screen.getByText('调研方案')).toBeInTheDocument();
    expect(screen.getByText('写实现')).toBeInTheDocument();
    expect(screen.getByText('补测试')).toBeInTheDocument();
    expect(screen.getByTestId('todo-item-0')).toHaveTextContent('☑');
    expect(screen.getByTestId('todo-item-1')).toHaveTextContent('◐');
    expect(screen.getByTestId('todo-item-2')).toHaveTextContent('○');
  });

  it('shows progress counter', () => {
    render(<TodoListSection todos={TODOS} />);
    expect(screen.getByTestId('todo-progress')).toHaveTextContent('1/3');
  });

  it('renders nothing when empty', () => {
    const { container } = render(<TodoListSection todos={[]} />);
    expect(container.querySelector('[data-testid="todo-list"]')).toBeNull();
  });

  it('marks in_progress item with active label', () => {
    render(
      <TodoListSection
        todos={[{ content: '写实现', status: 'in_progress', activeForm: '正在写实现' }]}
      />,
    );
    expect(screen.getByText(/正在写实现/)).toBeInTheDocument();
  });

  it('renders blocked badge when pending item depends on unfinished item', () => {
    render(
      <TodoListSection
        todos={[
          { content: '实现', status: 'in_progress' },
          { content: '测试', status: 'pending', depends_on: ['实现'] },
        ]}
      />,
    );
    expect(screen.getByTestId('todo-blocked-1')).toHaveTextContent('阻塞：等待 实现');
    expect(screen.queryByTestId('todo-blocked-0')).toBeNull();
  });

  it('does not mark blocked when dependencies completed or item completed', () => {
    render(
      <TodoListSection
        todos={[
          { content: '实现', status: 'completed' },
          { content: '测试', status: 'pending', depends_on: ['实现'] },
          { content: '旧任务', status: 'completed', depends_on: ['未完成'] },
        ]}
      />,
    );
    expect(screen.queryByTestId('todo-blocked-1')).toBeNull();
    expect(screen.queryByTestId('todo-blocked-2')).toBeNull();
  });

  it('truncates blocked dependency list beyond three with ellipsis', () => {
    render(
      <TodoListSection
        todos={[
          { content: 'A', status: 'pending' },
          { content: 'B', status: 'pending' },
          { content: 'C', status: 'pending' },
          { content: 'D', status: 'pending' },
          { content: '汇总', status: 'pending', depends_on: ['A', 'B', 'C', 'D'] },
        ]}
      />,
    );
    expect(screen.getByTestId('todo-blocked-4')).toHaveTextContent('阻塞：等待 A、B、C…');
  });

  it('trims content when matching dependencies (backend parity)', () => {
    render(
      <TodoListSection
        todos={[
          { content: ' 调研 ', status: 'completed' },
          { content: '实现', status: 'pending', depends_on: ['调研'] },
        ]}
      />,
    );
    expect(screen.queryByTestId('todo-blocked-1')).toBeNull();
  });

  it('uses first occurrence status for duplicate content (backend parity)', () => {
    render(
      <TodoListSection
        todos={[
          { content: 'A', status: 'pending' },
          { content: 'A', status: 'completed' },
          { content: 'B', status: 'pending', depends_on: ['A'] },
        ]}
      />,
    );
    expect(screen.getByTestId('todo-blocked-2')).toHaveTextContent('阻塞：等待 A');
  });
});
