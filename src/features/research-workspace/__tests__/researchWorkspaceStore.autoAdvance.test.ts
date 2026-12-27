/**
 * researchWorkspaceStore 测试（P2）：信任模式快路径与 setAutoAdvance。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { CheckpointView, PipelineStateView } from '../types';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    autoAdvance: vi.fn(),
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

function makeState(overrides: Partial<PipelineStateView> = {}): PipelineStateView {
  return {
    project_id: 'project-1',
    current_stage: 'ideation',
    status: 'active',
    revision_round: 0,
    checkpoints: [makeCheckpoint()],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    next_stage_hint: null,
    ...overrides,
  };
}

describe('researchWorkspaceStore 信任模式', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-1',
      pipelineState: makeState(),
      viewingStage: null,
      loading: false,
      error: null,
    });
  });

  it('信任模式 + 非强制 + streak<4：跳过 confirmCheckpoint 直接 advance', async () => {
    mockPipeline.advance.mockResolvedValue(makeState({ current_stage: 'literature' }));
    useResearchWorkspaceStore.setState({
      pipelineState: makeState({ auto_advance: true, auto_advance_streak: 1 }),
    });

    await useResearchWorkspaceStore.getState().completeStageAndAdvance();

    expect(mockPipeline.confirmCheckpoint).not.toHaveBeenCalled();
    expect(mockPipeline.advance).toHaveBeenCalledWith('project-1', {
      decision: undefined,
      integrityPassed: undefined,
    });
  });

  it('带备注的确认不走快路径（note 经显式 confirm 落库，不静默丢弃）', async () => {
    const state = makeState({ auto_advance: true, auto_advance_streak: 1 });
    mockPipeline.confirmCheckpoint.mockResolvedValue(state);
    mockPipeline.advance.mockResolvedValue(makeState({ current_stage: 'literature' }));
    useResearchWorkspaceStore.setState({ pipelineState: state });

    await useResearchWorkspaceStore.getState().completeStageAndAdvance({ note: 'ok' });

    expect(mockPipeline.confirmCheckpoint).toHaveBeenCalledWith('project-1', 'cp-1', {
      decision: undefined,
      note: 'ok',
    });
    expect(mockPipeline.advance).toHaveBeenCalled();
  });

  it('信任模式下空理由跳过调用 skipCheckpoint("")', async () => {
    const state = makeState({ auto_advance: true });
    mockPipeline.skipCheckpoint.mockResolvedValue(state);
    mockPipeline.advance.mockResolvedValue(makeState({ current_stage: 'literature' }));
    useResearchWorkspaceStore.setState({ pipelineState: state });

    await useResearchWorkspaceStore.getState().skipStageAndAdvance('');

    expect(mockPipeline.skipCheckpoint).toHaveBeenCalledWith('project-1', 'cp-1', '');
    expect(mockPipeline.advance).toHaveBeenCalled();
  });

  it('强制阶段（pre_integrity）即使信任模式也走显式确认', async () => {
    const state = makeState({
      current_stage: 'pre_integrity',
      auto_advance: true,
      checkpoints: [makeCheckpoint({ stage: 'pre_integrity' })],
    });
    mockPipeline.confirmCheckpoint.mockResolvedValue(state);
    mockPipeline.advance.mockResolvedValue(
      makeState({ current_stage: 'review', auto_advance: true }),
    );
    useResearchWorkspaceStore.setState({ pipelineState: state });

    await useResearchWorkspaceStore.getState().completeStageAndAdvance({ integrityPassed: true });

    expect(mockPipeline.confirmCheckpoint).toHaveBeenCalledWith('project-1', 'cp-1', {
      decision: undefined,
      note: undefined,
    });
    expect(mockPipeline.advance).toHaveBeenCalledWith('project-1', {
      decision: undefined,
      integrityPassed: true,
    });
  });

  it('awareness guard（streak=4）命中时仍走显式确认', async () => {
    const state = makeState({ auto_advance: true, auto_advance_streak: 4 });
    mockPipeline.confirmCheckpoint.mockResolvedValue(state);
    mockPipeline.advance.mockResolvedValue(makeState({ current_stage: 'literature' }));
    useResearchWorkspaceStore.setState({ pipelineState: state });

    await useResearchWorkspaceStore.getState().completeStageAndAdvance();

    expect(mockPipeline.confirmCheckpoint).toHaveBeenCalled();
    expect(mockPipeline.advance).toHaveBeenCalled();
  });

  it('未开启信任模式时按旧路径 confirm + advance', async () => {
    mockPipeline.confirmCheckpoint.mockResolvedValue(
      makeState({ checkpoints: [makeCheckpoint({ status: 'confirmed' })] }),
    );
    mockPipeline.advance.mockResolvedValue(makeState({ current_stage: 'literature' }));

    await useResearchWorkspaceStore.getState().completeStageAndAdvance();

    expect(mockPipeline.confirmCheckpoint).toHaveBeenCalled();
    expect(mockPipeline.advance).toHaveBeenCalled();
  });

  it('setAutoAdvance 调 api 并更新流水线状态', async () => {
    const updated = makeState({ auto_advance: true, auto_advance_streak: 0 });
    mockPipeline.autoAdvance.mockResolvedValue(updated);

    await useResearchWorkspaceStore.getState().setAutoAdvance(true);

    expect(mockPipeline.autoAdvance).toHaveBeenCalledWith('project-1', true);
    expect(useResearchWorkspaceStore.getState().pipelineState?.auto_advance).toBe(true);
    expect(useResearchWorkspaceStore.getState().loading).toBe(false);
  });

  it('setAutoAdvance 失败写 error', async () => {
    mockPipeline.autoAdvance.mockRejectedValue(new Error('流水线未初始化'));
    await useResearchWorkspaceStore.getState().setAutoAdvance(true);
    expect(useResearchWorkspaceStore.getState().error).toBe('流水线未初始化');
  });
});
