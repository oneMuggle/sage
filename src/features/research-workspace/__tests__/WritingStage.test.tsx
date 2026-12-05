/**
 * WritingStage 测试：能力探测回退 + 后端分节写作关键路径。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import {
  researchWritingApi,
  type WritingSessionView,
} from '../../../shared/api/researchWritingApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { WritingStage } from '../stages/WritingStage';

vi.mock('../../../shared/api/researchWritingApi', () => ({
  researchWritingApi: {
    listTemplates: vi.fn(),
    listSessions: vi.fn(),
    getSession: vi.fn(),
    createSession: vi.fn(),
    generateOutline: vi.fn(),
    confirmOutline: vi.fn(),
    generateSection: vi.fn(),
    saveSection: vi.fn(),
    confirmSection: vi.fn(),
    assemble: vi.fn(),
  },
}));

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
    getLocation: vi.fn(),
    listMaterials: vi.fn().mockResolvedValue([]),
    updateMaterial: vi.fn(),
    addMaterial: vi.fn(),
    removeMaterial: vi.fn(),
  },
}));

const mockWriting = vi.mocked(researchWritingApi);
const mockPipeline = vi.mocked(researchPipelineApi);
const mockProject = vi.mocked(projectApi);

function makeSession(overrides: Partial<WritingSessionView> = {}): WritingSessionView {
  return {
    id: 's1',
    workspace_id: 'project-1',
    ideation_session_id: 'i1',
    passport_dir: '/ws/.sage/literature_runs/run-1/export/passport',
    template_id: 'imrad',
    title: 'LLM 幻觉检测综述',
    status: 'writing',
    outline: {
      title: 'LLM 幻觉检测综述',
      sections: [
        {
          id: 'methodology',
          title: '方法',
          summary: '',
          source_keys: ['p1'],
          order: 0,
        },
      ],
      rejected_keys: [],
    },
    sections: [
      {
        section_id: 'methodology',
        position: 0,
        status: 'drafted',
        content: '方法正文 [cite:p1]。',
        word_count: 10,
        verification: { ok: true, unknown_keys: [], min_sources_ok: true },
        updated_at: '2026-12-05T08:00:00+00:00',
      },
    ],
    draft: '',
    created_at: '2026-12-05T08:00:00+00:00',
    updated_at: '2026-12-05T08:00:00+00:00',
    ...overrides,
  };
}

describe('WritingStage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-1',
      pipelineState: null,
      loading: false,
      error: null,
    });
    mockProject.getLocation.mockResolvedValue('/ws');
    mockPipeline.listArtifacts.mockResolvedValue({ artifacts: [] });
  });

  it('后端写作能力不可用时回退本地草稿编辑器', async () => {
    mockWriting.listTemplates.mockRejectedValue(new Error('404'));

    render(<WritingStage />);

    expect(await screen.findByText('本地草稿模式（后端分节写作不可用）')).toBeInTheDocument();
    expect(mockProject.getLocation).not.toHaveBeenCalled();
  });

  it('已有写作会话时展示分节与引用核验并可确认', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.confirmSection.mockResolvedValue(makeSession().sections[0]);
    mockWriting.getSession.mockResolvedValue(
      makeSession({
        sections: [
          {
            ...makeSession().sections[0],
            status: 'reviewed',
          },
        ],
      }),
    );

    render(<WritingStage />);

    expect(await screen.findByText('分节写作中')).toBeInTheDocument();
    expect(screen.getByText('方法')).toBeInTheDocument();
    expect(screen.getByText('引用核验通过')).toBeInTheDocument();

    fireEvent.click(screen.getByText('确认本节'));

    await waitFor(() =>
      expect(mockWriting.confirmSection).toHaveBeenCalledWith('s1', 'methodology'),
    );
    await waitFor(() => expect(mockWriting.getSession).toHaveBeenCalledWith('s1'));
  });

  it('能力可用但无会话时展示创建入口', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([]);

    render(<WritingStage />);

    expect(await screen.findByRole('button', { name: '创建写作会话' })).toBeInTheDocument();
    expect(screen.getByText(/构思阶段 RQ Brief/)).toBeInTheDocument();
    expect(screen.getByText(/文献阶段生成的护照/)).toBeInTheDocument();
  });
});
