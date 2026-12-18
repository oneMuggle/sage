/**
 * PlanningStage 测试：空态提示、手动添加章节、标准骨架、
 * 重命名/下移/删除，以及大纲为空时的推进门禁。
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { PlanningStage } from '../stages/PlanningStage';
import type { CheckpointView, PipelineStateView } from '../types';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    getPlanningOutline: vi
      .fn()
      .mockResolvedValue({ project_id: 'project-1', items: [], updated_at: null }),
    savePlanningOutline: vi.fn().mockResolvedValue({
      project_id: 'project-1',
      items: [],
      updated_at: '2026-12-18T00:00:00+00:00',
    }),
  },
}));

function makeCheckpoint(status: CheckpointView['status'] = 'pending'): CheckpointView {
  return {
    id: 'cp-planning',
    project_id: 'project-1',
    stage: 'planning',
    status,
    created_at: '2026-12-04T00:00:00Z',
    confirmed_at: null,
    user_decision: null,
    revision_round: 0,
    note: null,
  };
}

function makePipelineState(): PipelineStateView {
  return {
    project_id: 'project-1',
    current_stage: 'planning',
    status: 'active',
    revision_round: 0,
    checkpoints: [makeCheckpoint()],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    next_stage_hint: null,
  };
}

function seedOutline(outline: Array<{ id: string; title: string; level: 1 | 2 | 3 }> = []) {
  useResearchWorkspaceStore.setState({
    activeProjectId: 'project-1',
    pipelineState: makePipelineState(),
    loading: false,
    error: null,
    outline,
    draft: '',
  });
}

describe('PlanningStage', () => {
  beforeEach(() => {
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      outline: [],
      draft: '',
      loading: false,
      error: null,
    });
  });

  it('空大纲时显示提示并禁用推进', () => {
    seedOutline();
    render(<PlanningStage />);

    expect(screen.getByText(/大纲为空。手动添加章节/)).toBeInTheDocument();
    expect(screen.getByText('0 节')).toBeInTheDocument();
    expect(screen.getByText('确认大纲，进入写作阶段')).toBeDisabled();
  });

  it('手动添加章节后出现在列表且可推进', () => {
    seedOutline();
    render(<PlanningStage />);

    fireEvent.change(screen.getByPlaceholderText('新章节标题...'), {
      target: { value: '方法' },
    });
    fireEvent.click(screen.getByText('添加'));

    expect(screen.getByText('方法')).toBeInTheDocument();
    expect(screen.getByText('1 节')).toBeInTheDocument();
    expect(screen.getByText('确认大纲，进入写作阶段')).not.toBeDisabled();
    expect(useResearchWorkspaceStore.getState().outline).toHaveLength(1);
  });

  it('插入标准章节填充七节骨架', () => {
    seedOutline();
    render(<PlanningStage />);

    fireEvent.click(screen.getByText('插入标准章节'));

    expect(screen.getByText('7 节')).toBeInTheDocument();
    expect(screen.getByText('摘要')).toBeInTheDocument();
    expect(screen.getByText('实验与结果')).toBeInTheDocument();
    expect(useResearchWorkspaceStore.getState().outline.map((item) => item.title)).toEqual([
      '摘要',
      '引言',
      '相关工作',
      '方法',
      '实验与结果',
      '讨论',
      '结论',
    ]);
  });

  it('支持重命名、下移与删除条目', () => {
    seedOutline([
      { id: 'a', title: '甲', level: 1 },
      { id: 'b', title: '乙', level: 2 },
    ]);
    render(<PlanningStage />);

    fireEvent.click(screen.getAllByTitle('下移')[0]);
    expect(useResearchWorkspaceStore.getState().outline.map((item) => item.title)).toEqual([
      '乙',
      '甲',
    ]);

    fireEvent.click(screen.getAllByTitle('重命名')[0]);
    const editInput = screen.getByDisplayValue('乙');
    fireEvent.change(editInput, { target: { value: '乙改' } });
    fireEvent.keyDown(editInput, { key: 'Enter' });
    expect(useResearchWorkspaceStore.getState().outline[0].title).toBe('乙改');

    fireEvent.click(screen.getAllByTitle('删除')[1]);
    expect(useResearchWorkspaceStore.getState().outline.map((item) => item.title)).toEqual([
      '乙改',
    ]);
  });
});
