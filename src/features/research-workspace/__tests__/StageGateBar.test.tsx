/**
 * StageGateBar 组件测试。
 *
 * 覆盖：pending 态展示确认/跳过、强制阶段无跳过按钮、
 * disabledReason 禁用主按钮、点击确认触发 confirm + advance。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { StageGateBar } from '../components/StageGateBar';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { CheckpointView, PipelineStateView } from '../types';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    get: vi.fn(),
    init: vi.fn(),
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    integrityCheck: vi.fn(),
  },
}));

const mockPipeline = vi.mocked(researchPipelineApi);

function makeCheckpoint(overrides: Partial<CheckpointView> = {}): CheckpointView {
  return {
    id: 'cp-1',
    project_id: 'project-1',
    stage: 'ideation',
    status: 'pending',
    created_at: '2026-12-04T00:00:00Z',
    confirmed_at: null,
    user_decision: null,
    revision_round: 0,
    note: null,
    ...overrides,
  };
}

function seedState(stage: PipelineStateView['current_stage'], checkpoints: CheckpointView[]) {
  useResearchWorkspaceStore.setState({
    activeProjectId: 'project-1',
    pipelineState: {
      project_id: 'project-1',
      current_stage: stage,
      status: 'active',
      revision_round: 0,
      checkpoints,
      created_at: '2026-12-04T00:00:00Z',
      updated_at: '2026-12-04T00:00:00Z',
      next_stage_hint: null,
    },
    loading: false,
    error: null,
  });
}

describe('StageGateBar', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      loading: false,
      error: null,
    });
  });

  it('无流水线状态时不渲染', () => {
    const { container } = render(<StageGateBar />);
    expect(container).toBeEmptyDOMElement();
  });

  it('pending 阶段显示确认按钮与跳过按钮', () => {
    seedState('ideation', [makeCheckpoint()]);
    render(<StageGateBar confirmLabel="确认构思" />);

    expect(screen.getByText('本阶段待确认')).toBeInTheDocument();
    expect(screen.getByText('确认构思')).toBeInTheDocument();
    expect(screen.getByText('跳过本阶段')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('确认备注（可选）')).toBeInTheDocument();
  });

  it('强制阶段（review）不显示跳过按钮', () => {
    seedState('review', [makeCheckpoint({ stage: 'review' })]);
    render(<StageGateBar />);

    expect(screen.getByText('本阶段待确认')).toBeInTheDocument();
    expect(screen.queryByText('跳过本阶段')).toBeNull();
  });

  it('disabledReason 禁用确认与跳过', () => {
    seedState('writing', [makeCheckpoint({ stage: 'writing' })]);
    render(<StageGateBar disabledReason="稿件为空" />);

    expect(screen.getByText('稿件为空')).toBeInTheDocument();
    expect(screen.getByText('确认并进入下一阶段')).toBeDisabled();
    expect(screen.getByText('跳过本阶段')).toBeDisabled();
  });

  it('点击确认先 confirm 再 advance', async () => {
    const confirmed = {
      project_id: 'project-1',
      current_stage: 'ideation' as const,
      status: 'active' as const,
      revision_round: 0,
      checkpoints: [makeCheckpoint({ status: 'confirmed' as const })],
      created_at: '2026-12-04T00:00:00Z',
      updated_at: '2026-12-04T00:00:00Z',
      next_stage_hint: null,
    };
    const advanced = { ...confirmed, current_stage: 'literature' as const };
    mockPipeline.confirmCheckpoint.mockResolvedValue(confirmed);
    mockPipeline.advance.mockResolvedValue(advanced);
    seedState('ideation', [makeCheckpoint()]);

    render(<StageGateBar confirmLabel="确认构思" />);
    fireEvent.change(screen.getByPlaceholderText('确认备注（可选）'), {
      target: { value: '方向确认' },
    });
    fireEvent.click(screen.getByText('确认构思'));

    await waitFor(() => {
      expect(mockPipeline.confirmCheckpoint).toHaveBeenCalledWith('project-1', 'cp-1', {
        decision: undefined,
        note: '方向确认',
      });
    });
    await waitFor(() => {
      expect(mockPipeline.advance).toHaveBeenCalledWith('project-1', {
        decision: undefined,
        integrityPassed: undefined,
      });
    });
    expect(useResearchWorkspaceStore.getState().pipelineState?.current_stage).toBe('literature');
  });

  it('已确认未推进时显示进入下一阶段', () => {
    seedState('ideation', [makeCheckpoint({ status: 'confirmed' })]);
    render(<StageGateBar />);

    expect(screen.getByText('本阶段已确认')).toBeInTheDocument();
    expect(screen.getByText('进入下一阶段')).toBeInTheDocument();
    expect(screen.queryByText('跳过本阶段')).toBeNull();
  });

  it('点击跳过展开理由输入，填写后跳过并推进', async () => {
    const skipped = {
      project_id: 'project-1',
      current_stage: 'ideation' as const,
      status: 'active' as const,
      revision_round: 0,
      checkpoints: [makeCheckpoint({ status: 'skipped' as const })],
      created_at: '2026-12-04T00:00:00Z',
      updated_at: '2026-12-04T00:00:00Z',
      next_stage_hint: null,
    };
    const advanced = { ...skipped, current_stage: 'literature' as const };
    mockPipeline.skipCheckpoint.mockResolvedValue(skipped);
    mockPipeline.advance.mockResolvedValue(advanced);
    seedState('ideation', [makeCheckpoint()]);

    render(<StageGateBar />);
    fireEvent.click(screen.getByText('跳过本阶段'));

    expect(screen.getByPlaceholderText('跳过理由（必填）')).toBeInTheDocument();
    expect(screen.getByText('确认跳过')).toBeDisabled();

    fireEvent.change(screen.getByPlaceholderText('跳过理由（必填）'), {
      target: { value: '  方向已确认  ' },
    });
    fireEvent.click(screen.getByText('确认跳过'));

    await waitFor(() => {
      expect(mockPipeline.skipCheckpoint).toHaveBeenCalledWith('project-1', 'cp-1', '方向已确认');
    });
    await waitFor(() => {
      expect(mockPipeline.advance).toHaveBeenCalledWith('project-1');
    });
    expect(useResearchWorkspaceStore.getState().pipelineState?.current_stage).toBe('literature');
  });

  it('跳过理由输入可取消或按 Esc 关闭', () => {
    seedState('ideation', [makeCheckpoint()]);
    render(<StageGateBar />);

    fireEvent.click(screen.getByText('跳过本阶段'));
    fireEvent.click(screen.getByText('取消'));
    expect(screen.queryByPlaceholderText('跳过理由（必填）')).toBeNull();

    fireEvent.click(screen.getByText('跳过本阶段'));
    fireEvent.keyDown(screen.getByPlaceholderText('跳过理由（必填）'), { key: 'Escape' });
    expect(screen.queryByPlaceholderText('跳过理由（必填）')).toBeNull();
  });
});
