/**
 * IdeationStage 测试：种子文献核验徽标（P2-1）。
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useIdeationStore } from '../../research-ideation/ideationStore';
import type { RQBrief } from '../../research-ideation/types';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { IdeationStage } from '../stages/IdeationStage';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    recordArtifact: vi.fn().mockResolvedValue(undefined),
    get: vi.fn(),
    init: vi.fn(),
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    integrityCheck: vi.fn(),
    listArtifacts: vi.fn(),
  },
}));

function makeBrief(): RQBrief {
  return {
    research_question: '如何检测 LLM 幻觉？',
    hypotheses: [],
    key_concepts: [],
    method_hints: [],
    user_intent: 'exploratory',
    seed_literature: [
      {
        title: '检索增强生成综述',
        authors: ['张三'],
        year: 2024,
        url: 'https://example.org/p2',
        relevance_note: '相关',
        is_verified: true,
        verified_paper_key: 'p2',
        verified_url: 'https://example.org/p2',
      },
      {
        title: 'Quantum Computing Survey',
        authors: [],
        year: null,
        url: null,
        relevance_note: '',
        is_verified: false,
      },
    ],
  };
}

function setup() {
  useIdeationStore.setState({
    sessionId: 's1',
    status: 'brief_ready',
    turns: [],
    brief: makeBrief(),
    isLoading: false,
    error: null,
    maxTurns: 10,
  });
  useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
  return render(<IdeationStage />);
}

describe('IdeationStage 种子文献核验', () => {
  it('渲染已核验/未核验徽标与真实链接', () => {
    setup();
    expect(screen.getByText('已核验')).toBeInTheDocument();
    expect(screen.getByText('未核验')).toBeInTheDocument();
    const link = screen.getByRole('link', { name: '原文' });
    expect(link).toHaveAttribute('href', 'https://example.org/p2');
    expect(link).toHaveAttribute('target', '_blank');
  });

  it('登记 RQ Brief 产物时带上种子文献数量', () => {
    setup();
    expect(vi.mocked(researchPipelineApi.recordArtifact)).toHaveBeenCalledWith(
      'p1',
      expect.objectContaining({
        stage: 'ideation',
        kind: 'rq_brief',
        metadata: expect.objectContaining({ seed_literature: 2 }),
      }),
    );
  });
});
