/**
 * researchWorkspaceStore 测试（P1）：jumpStage / completePipeline。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { PipelineStateView } from '../types';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    jump: vi.fn(),
    complete: vi.fn(),
  },
}));

const mockPipeline = vi.mocked(researchPipelineApi);

function makeState(overrides: Partial<PipelineStateView> = {}): PipelineStateView {
  return {
    project_id: 'project-1',
    current_stage: 'ideation',
    status: 'active',
    revision_round: 0,
    checkpoints: [],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    next_stage_hint: null,
    ...overrides,
  };
}

describe('jumpStage / completePipeline', () => {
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

  it('jumpStage 调用 jump API 并清空 viewingStage', async () => {
    const next = makeState({ current_stage: 'writing' });
    mockPipeline.jump.mockResolvedValue(next);
    useResearchWorkspaceStore.setState({ viewingStage: 'ideation' });

    await useResearchWorkspaceStore.getState().jumpStage('revision', '已有初稿');

    expect(mockPipeline.jump).toHaveBeenCalledWith('project-1', 'revision', '已有初稿');
    const state = useResearchWorkspaceStore.getState();
    expect(state.pipelineState?.current_stage).toBe('writing');
    expect(state.viewingStage).toBeNull();
    expect(state.loading).toBe(false);
  });

  it('jumpStage 失败写 error', async () => {
    mockPipeline.jump.mockRejectedValue(new Error('只能向前跳转'));
    await useResearchWorkspaceStore.getState().jumpStage('planning');
    expect(useResearchWorkspaceStore.getState().error).toBe('只能向前跳转');
    expect(useResearchWorkspaceStore.getState().loading).toBe(false);
  });

  it('completePipeline 调用 complete API 并置 completed 状态', async () => {
    const done = makeState({ status: 'completed' });
    mockPipeline.complete.mockResolvedValue(done);

    await useResearchWorkspaceStore.getState().completePipeline();

    expect(mockPipeline.complete).toHaveBeenCalledWith('project-1');
    expect(useResearchWorkspaceStore.getState().pipelineState?.status).toBe('completed');
  });

  it('completePipeline 失败写 error', async () => {
    mockPipeline.complete.mockRejectedValue(new Error('流水线未初始化'));
    await useResearchWorkspaceStore.getState().completePipeline();
    expect(useResearchWorkspaceStore.getState().error).toBe('流水线未初始化');
  });
});
