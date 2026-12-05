/**
 * SourcePanel 产物链测试：渲染已登记的阶段产物、空态。
 */

import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { SourcePanel } from '../SourcePanel';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    get: vi.fn(),
    init: vi.fn(),
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    integrityCheck: vi.fn(),
    recordArtifact: vi.fn(),
    listArtifacts: vi.fn(),
  },
}));

vi.mock('../../../shared/api/projectApi', () => ({
  projectApi: {
    listMaterials: vi.fn().mockResolvedValue([]),
    updateMaterial: vi.fn(),
    addMaterial: vi.fn(),
    removeMaterial: vi.fn(),
  },
}));

const mockPipeline = vi.mocked(researchPipelineApi);

describe('SourcePanel 产物链', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(projectApi.listMaterials).mockResolvedValue([]);
    useResearchWorkspaceStore.setState({
      pipelineState: {
        project_id: 'project-1',
        current_stage: 'literature',
        status: 'active',
        revision_round: 0,
        checkpoints: [],
        created_at: '2026-12-05T08:00:00+00:00',
        updated_at: '2026-12-05T08:00:00+00:00',
        next_stage_hint: null,
      },
      viewingStage: null,
      materials: [],
      materialsLoading: false,
    });
  });

  it('渲染登记的产物并按阶段标注', async () => {
    mockPipeline.listArtifacts.mockResolvedValue({
      artifacts: [
        {
          id: 'a1',
          project_id: 'project-1',
          stage: 'ideation',
          kind: 'rq_brief',
          path: null,
          sha256: null,
          metadata: { research_question: 'R' },
          created_at: '2026-12-05T08:00:00+00:00',
        },
        {
          id: 'a2',
          project_id: 'project-1',
          stage: 'literature',
          kind: 'passport',
          path: '/ws/export/passport.zip',
          sha256: null,
          metadata: { papers: 5 },
          created_at: '2026-12-05T08:01:00+00:00',
        },
      ],
    });

    render(<SourcePanel />);

    expect(await screen.findByText('产物链')).toBeInTheDocument();
    await waitFor(() => expect(mockPipeline.listArtifacts).toHaveBeenCalledWith('project-1'));
    expect(screen.getByText(/rq_brief/)).toBeInTheDocument();
    expect(screen.getByTitle('/ws/export/passport.zip')).toBeInTheDocument();
  });

  it('无产物时显示空态', async () => {
    mockPipeline.listArtifacts.mockResolvedValue({ artifacts: [] });

    render(<SourcePanel />);

    expect(await screen.findByText('尚无阶段产物')).toBeInTheDocument();
  });
});
