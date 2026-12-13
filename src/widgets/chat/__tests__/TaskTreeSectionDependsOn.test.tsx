// src/widgets/chat/__tests__/TaskTreeSectionDependsOn.test.tsx
// 2026-11-02 进度面板优化: 依赖文本行（"↳ 依赖 t1"）下移到 TaskDetailView，
// 任务树只保留缩进标记；依赖文本断言迁至 TaskDetailView.test.tsx。
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { TaskBoard } from '../../../features/send-message/useChat';
import { TaskTreeSection } from '../progress/TaskTreeSection';

function makeBoard(plan: TaskBoard['plan']): TaskBoard {
  return { runId: 'orch-1', plan, statuses: {} };
}

describe('TaskTreeSection depends_on (P1-6)', () => {
  it('renders depends_on as indentation marker', () => {
    const board = makeBoard([
      { task_id: 't1', agent_id: 'primary', goal: 'g1' },
      { task_id: 't2', agent_id: 'writer', goal: 'g2', depends_on: ['t1'] },
    ]);
    render(<TaskTreeSection board={board} />);
    // t2 有依赖 → 缩进 ml-4
    expect(screen.getByTestId('task-tree-item-t2')).toHaveClass('ml-4');
    // t1 无依赖 → 无缩进
    expect(screen.getByTestId('task-tree-item-t1')).not.toHaveClass('ml-4');
  });

  it('renders without indentation when no depends_on present', () => {
    const board = makeBoard([{ task_id: 't1', agent_id: 'primary', goal: 'g1' }]);
    render(<TaskTreeSection board={board} />);
    expect(screen.getByTestId('task-tree-item-t1')).not.toHaveClass('ml-4');
  });

  it('tolerates plan items missing depends_on (backward compat)', () => {
    // 老 run 的 task_plan 无 depends_on 字段 → 不 crash,正常渲染 goal
    const board = makeBoard([{ task_id: 't1', agent_id: 'researcher', goal: '搜集资料' }]);
    render(<TaskTreeSection board={board} />);
    expect(screen.getByText('搜集资料')).toBeInTheDocument();
  });
});

describe('TaskTreeSection write scope overlap (P1-5)', () => {
  it('renders overlap badge for plan-member peers', () => {
    const board = makeBoard([
      { task_id: 't1', agent_id: 'coder', goal: 'g1', write_overlap_with: ['t2'] },
      { task_id: 't2', agent_id: 'coder', goal: 'g2', write_overlap_with: ['t1'] },
    ]);
    render(<TaskTreeSection board={board} />);
    expect(screen.getByTestId('task-tree-write-overlap-t1')).toHaveTextContent('写范围重叠');
    expect(screen.getByTestId('task-tree-write-overlap-t2')).toBeInTheDocument();
  });

  it('filters peers no longer in the plan', () => {
    const board = makeBoard([
      { task_id: 't1', agent_id: 'coder', goal: 'g1', write_overlap_with: ['t9'] },
    ]);
    render(<TaskTreeSection board={board} />);
    expect(screen.queryByTestId('task-tree-write-overlap-t1')).toBeNull();
  });
});
