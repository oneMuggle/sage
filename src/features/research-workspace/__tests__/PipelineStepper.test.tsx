/**
 * PipelineStepper 组件测试（M6）。
 *
 * 覆盖：未初始化占位、9 阶段渲染、已完成阶段打勾、未来阶段禁用、
 * 点击历史阶段回看、点击未来阶段无效。
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { PipelineStepper } from '../PipelineStepper';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { PIPELINE_STAGES } from '../types';

function seedStage(stage: 'ideation' | 'writing' | 'review') {
  useResearchWorkspaceStore.setState({
    pipelineState: {
      project_id: 'project-1',
      current_stage: stage,
      status: 'active',
      revision_round: 0,
      checkpoints: [],
      created_at: '2026-12-04T00:00:00Z',
      updated_at: '2026-12-04T00:00:00Z',
      next_stage_hint: null,
    },
    viewingStage: null,
  });
}

describe('PipelineStepper', () => {
  beforeEach(() => {
    useResearchWorkspaceStore.setState({ pipelineState: null, viewingStage: null });
  });

  it('无流水线状态时显示占位文案', () => {
    render(<PipelineStepper />);
    expect(screen.getByText('未初始化流水线')).toBeInTheDocument();
  });

  it('渲染全部 9 个阶段按钮', () => {
    seedStage('writing');
    render(<PipelineStepper />);
    expect(screen.getAllByRole('button')).toHaveLength(PIPELINE_STAGES.length);
  });

  it('已完成阶段启用、未来阶段禁用，当前阶段处于可点击边界', () => {
    seedStage('writing');
    render(<PipelineStepper />);
    const buttons = screen.getAllByRole('button');
    const currentIdx = PIPELINE_STAGES.indexOf('writing');

    buttons.forEach((button, idx) => {
      if (idx > currentIdx) expect(button).toBeDisabled();
      else expect(button).toBeEnabled();
    });
  });

  it('已完成阶段显示对勾，当前阶段显示序号', () => {
    seedStage('writing');
    render(<PipelineStepper />);
    const buttons = screen.getAllByRole('button');
    expect(buttons[0]).toHaveTextContent('✓');
    expect(buttons[PIPELINE_STAGES.indexOf('writing')]).toHaveTextContent('4');
  });

  it('点击历史阶段写入 viewingStage', () => {
    seedStage('review');
    render(<PipelineStepper />);

    fireEvent.click(screen.getAllByRole('button')[0]);

    expect(useResearchWorkspaceStore.getState().viewingStage).toBe('ideation');
  });

  it('点击未来阶段被禁用且不改变 viewingStage', () => {
    seedStage('review');
    render(<PipelineStepper />);

    const finalizeIdx = PIPELINE_STAGES.indexOf('finalize');
    fireEvent.click(screen.getAllByRole('button')[finalizeIdx]);

    expect(useResearchWorkspaceStore.getState().viewingStage).toBeNull();
  });
});
