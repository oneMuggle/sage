/**
 * RevisionStage 测试：修订补丁提议 / 应用写回稿件 / delta 展示（P1-3）。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { revisionCoachApi } from '../../../shared/api/revisionCoachApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { RevisionStage } from '../stages/RevisionStage';
import type { PeerReviewReport, RevisionPatchView, RevisionSession } from '../types';

vi.mock('../../../shared/api/revisionCoachApi', () => ({
  revisionCoachApi: {
    start: vi.fn(),
    turn: vi.fn(),
    completeRound: vi.fn(),
    nextRound: vi.fn(),
    getSession: vi.fn(),
    proposePatch: vi.fn(),
    applyPatch: vi.fn(),
  },
}));

const mockApi = vi.mocked(revisionCoachApi);

const DRAFT = '我们在三个数据集上做了实验。实验只覆盖了单一模型，缺少对照。';

function makePatch(overrides: Partial<RevisionPatchView> = {}): RevisionPatchView {
  return {
    id: 'patch-1',
    round_number: 1,
    roadmap_item: '补充对照实验',
    old_text: '实验只覆盖了单一模型',
    new_text: '实验覆盖了三个主流模型',
    rationale: '',
    applied: false,
    created_at: '2026-12-06T00:00:00Z',
    applied_at: null,
    ...overrides,
  };
}

function makeSession(overrides: Partial<RevisionSession> = {}): RevisionSession {
  return {
    id: 'rs1',
    project_id: 'p1',
    paper_title: '',
    status: 'active',
    current_round: 1,
    roadmap: ['补充对照实验'],
    turns: [
      { role: 'coach', content: '我们先从补充对照实验开始。', turn_number: 1, created_at: '' },
    ],
    rounds: [
      {
        round_number: 1,
        started_at: '',
        ended_at: null,
        addressed_titles: [],
        delta_summary: '',
      },
    ],
    patches: [],
    created_at: '',
    updated_at: '',
    ...overrides,
  };
}

function makeReport(): PeerReviewReport {
  return {
    project_id: 'p1',
    paper_title: 'T',
    decision: 'major',
    rationale: '',
    roadmap: [{ priority: 1, description: '补充对照实验' }],
    reviewer_reports: [],
    created_at: '',
    grounding: null,
  };
}

function setup(session: RevisionSession) {
  useResearchWorkspaceStore.setState({
    activeProjectId: 'p1',
    draft: DRAFT,
    peerReviewReport: makeReport(),
    revisionSession: session,
  });
  return render(<RevisionStage />);
}

describe('RevisionStage 修订补丁闭环', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('提议补丁调用 API 并展示未应用条目', async () => {
    mockApi.proposePatch.mockResolvedValue(makeSession({ patches: [makePatch()] }));
    setup(makeSession());

    fireEvent.change(screen.getByPlaceholderText(/原文片段/), {
      target: { value: '实验只覆盖了单一模型' },
    });
    fireEvent.change(screen.getByPlaceholderText('替换后的新文'), {
      target: { value: '实验覆盖了三个主流模型' },
    });
    fireEvent.click(screen.getByRole('button', { name: '提议补丁' }));

    await waitFor(() => {
      expect(mockApi.proposePatch).toHaveBeenCalledWith(
        'rs1',
        '实验只覆盖了单一模型',
        '实验覆盖了三个主流模型',
        '',
        '',
      );
    });
    expect(await screen.findByText('未应用')).toBeInTheDocument();
  });

  it('应用补丁把新稿件写回 store.draft 并显示已应用', async () => {
    const applied = makePatch({ applied: true, applied_at: '2026-12-06T01:00:00Z' });
    mockApi.applyPatch.mockResolvedValue({
      session: makeSession({ patches: [applied] }),
      draft: '我们在三个数据集上做了实验。实验覆盖了三个主流模型，缺少对照。',
    });
    setup(makeSession({ patches: [makePatch()] }));

    fireEvent.click(screen.getByRole('button', { name: '应用' }));

    await waitFor(() => {
      expect(mockApi.applyPatch).toHaveBeenCalledWith('rs1', 'patch-1', DRAFT);
    });
    expect(useResearchWorkspaceStore.getState().draft).toContain('实验覆盖了三个主流模型');
    expect(await screen.findByText('已应用')).toBeInTheDocument();
    expect(await screen.findByText('✔ 已回应：补充对照实验')).toBeInTheDocument();
  });

  it('展示确定性轮次 delta 摘要', () => {
    setup(
      makeSession({
        rounds: [
          {
            round_number: 1,
            started_at: '',
            ended_at: '2026-12-06T01:00:00Z',
            addressed_titles: ['补充对照实验'],
            delta_summary: '第 1 轮应用 1 处修改：\n· 补充对照实验',
          },
        ],
      }),
    );
    expect(screen.getByText(/第 1 轮应用 1 处修改/)).toBeInTheDocument();
  });
});
