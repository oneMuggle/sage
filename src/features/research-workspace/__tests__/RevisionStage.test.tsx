/**
 * RevisionStage 测试：修订补丁提议 / 应用写回稿件 / delta 展示（P1-3）。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { revisionCoachApi } from '../../../shared/api/revisionCoachApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { RevisionStage } from '../stages/RevisionStage';
import type { PeerReviewReport, RevisionPatchView, RevisionSession, RrMatrixView } from '../types';

vi.mock('../../../shared/api/revisionCoachApi', () => ({
  revisionCoachApi: {
    start: vi.fn(),
    turn: vi.fn(),
    completeRound: vi.fn(),
    nextRound: vi.fn(),
    getSession: vi.fn(),
    proposePatch: vi.fn(),
    applyPatch: vi.fn(),
    rrMatrix: vi.fn(),
  },
}));

const mockApi = vi.mocked(revisionCoachApi);

const EMPTY_MATRIX: RrMatrixView = {
  items: [],
  summary: {
    total: 0,
    applied: 0,
    patch_pending: 0,
    addressed: 0,
    open: 0,
    verified: 0,
    verification_failed: 0,
  },
  findings_check: null,
};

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
    max_rounds: 2,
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
    mockApi.rrMatrix.mockResolvedValue(EMPTY_MATRIX);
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

  it('R&R 追溯矩阵：展示汇总、行状态、复验徽标与原文复验', async () => {
    mockApi.rrMatrix.mockResolvedValue({
      items: [
        {
          item: '补充对照实验',
          priority: 1,
          patches_total: 1,
          patches_applied: 1,
          rounds: [1],
          status: 'applied',
          verified: true,
          detail: '已修订并复验通过：补丁新文仍在当前稿件中',
        },
        {
          item: '重写讨论',
          priority: 2,
          patches_total: 1,
          patches_applied: 0,
          rounds: [1],
          status: 'patch_pending',
          verified: null,
          detail: '补丁待应用',
        },
      ],
      summary: {
        total: 2,
        applied: 1,
        patch_pending: 1,
        addressed: 0,
        open: 0,
        verified: 1,
        verification_failed: 0,
      },
      findings_check: { checked: 2, resolved: 1, still_present: 1, unverifiable: 0 },
    });
    setup(makeSession({ roadmap: ['补充对照实验', '重写讨论'] }));

    expect(await screen.findByText('R&R 追溯矩阵')).toBeInTheDocument();
    expect(await screen.findByText(/共 2 条 · 已修订 1（复验通过 1）/)).toBeInTheDocument();
    expect(screen.getByText('已修订')).toBeInTheDocument();
    expect(screen.getByText('待应用补丁')).toBeInTheDocument();
    expect(screen.getByText('✔ 通过')).toBeInTheDocument();
    expect(screen.getByText(/审稿意见原文复验：2 条带逐字证据的意见中/)).toBeInTheDocument();
    expect(mockApi.rrMatrix).toHaveBeenCalledWith('rs1', { draft: DRAFT, findings: [] });
  });

  it('R&R 追溯矩阵：把审稿意见证据一并提交复验', async () => {
    const report = makeReport();
    report.reviewer_reports = [
      {
        role: 'methodology_reviewer',
        summary: 's',
        rebuttal_strength: 0,
        findings: [
          {
            role: 'methodology_reviewer',
            severity: 'major',
            title: '缺少对照',
            detail: 'd',
            suggestion: '',
            location: '',
            evidence: '实验只覆盖了单一模型',
            evidence_ok: true,
          },
        ],
      },
    ];
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p1',
      draft: DRAFT,
      peerReviewReport: report,
      revisionSession: makeSession(),
    });
    render(<RevisionStage />);

    await waitFor(() =>
      expect(mockApi.rrMatrix).toHaveBeenCalledWith('rs1', {
        draft: DRAFT,
        findings: [
          {
            role: 'methodology_reviewer',
            severity: 'major',
            title: '缺少对照',
            evidence: '实验只覆盖了单一模型',
            evidence_ok: true,
          },
        ],
      }),
    );
  });

  it('R&R 追溯矩阵：失败时展示错误并可刷新恢复', async () => {
    mockApi.rrMatrix.mockRejectedValue(new Error('会话不存在'));
    setup(makeSession());
    expect(await screen.findByText('会话不存在')).toBeInTheDocument();

    mockApi.rrMatrix.mockResolvedValue(EMPTY_MATRIX);
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    expect(await screen.findByText(/共 0 条/)).toBeInTheDocument();
  });
});

describe('RevisionStage 轮次上限', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.rrMatrix.mockResolvedValue(EMPTY_MATRIX);
  });

  it('轮次上限读自 session.max_rounds（动态渲染）', () => {
    setup(makeSession({ max_rounds: 3 }));
    expect(screen.getByText('第 1 / 3 轮')).toBeInTheDocument();
    expect(screen.getByText(/最多 3 轮/)).toBeInTheDocument();
  });
});

describe('RevisionStage 早停 / 达上限裁决提示 / 上限透传', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.rrMatrix.mockResolvedValue(EMPTY_MATRIX);
  });

  it('round_completed 且全部处理：展示早停提示', async () => {
    mockApi.rrMatrix.mockResolvedValue({
      items: [],
      summary: {
        total: 2,
        applied: 2,
        patch_pending: 0,
        addressed: 0,
        open: 0,
        verified: 2,
        verification_failed: 0,
      },
      findings_check: null,
    });
    setup(makeSession({ status: 'round_completed' }));
    expect(await screen.findByText(/早停，无需开启下一轮/)).toBeInTheDocument();
  });

  it('max_rounds_reached 且有未关闭项：展示裁决警告', async () => {
    mockApi.rrMatrix.mockResolvedValue({
      items: [],
      summary: {
        total: 2,
        applied: 0,
        patch_pending: 1,
        addressed: 0,
        open: 1,
        verified: 0,
        verification_failed: 0,
      },
      findings_check: null,
    });
    setup(makeSession({ status: 'max_rounds_reached' }));
    expect(
      await screen.findByText(/已达修订轮次上限：仍有 1 项未处理 \/ 1 项补丁待应用/),
    ).toBeInTheDocument();
  });

  it('开始修订会话透传 pipelineState.max_revision_rounds', async () => {
    mockApi.start.mockResolvedValue(makeSession({ max_rounds: 3 }));
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p1',
      draft: DRAFT,
      peerReviewReport: makeReport(),
      revisionSession: null,
      pipelineState: {
        project_id: 'p1',
        current_stage: 'revision',
        status: 'active',
        revision_round: 1,
        max_revision_rounds: 3,
        checkpoints: [],
        created_at: '',
        updated_at: '',
        next_stage_hint: null,
      },
    });
    render(<RevisionStage />);
    fireEvent.click(screen.getByRole('button', { name: '开始修订会话' }));
    await waitFor(() => expect(mockApi.start).toHaveBeenCalledWith('p1', '', ['补充对照实验'], 3));
  });
});

describe('RevisionStage 复验失败时的提示收敛（检阅修复）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.rrMatrix.mockResolvedValue(EMPTY_MATRIX);
  });

  it('复验未过时不给早停提示', async () => {
    mockApi.rrMatrix.mockResolvedValue({
      items: [],
      summary: {
        total: 2,
        applied: 2,
        patch_pending: 0,
        addressed: 0,
        open: 0,
        verified: 0,
        verification_failed: 2,
      },
      findings_check: null,
    });
    setup(makeSession({ status: 'round_completed' }));
    expect(await screen.findByText(/共 2 条/)).toBeInTheDocument();
    expect(screen.queryByText(/早停，无需开启下一轮/)).not.toBeInTheDocument();
  });

  it('max_rounds_reached 且复验未过：裁决警告注明复验未过', async () => {
    mockApi.rrMatrix.mockResolvedValue({
      items: [],
      summary: {
        total: 2,
        applied: 2,
        patch_pending: 0,
        addressed: 0,
        open: 0,
        verified: 0,
        verification_failed: 2,
      },
      findings_check: null,
    });
    setup(makeSession({ status: 'max_rounds_reached' }));
    expect(await screen.findByText(/另有 2 项复验未过/)).toBeInTheDocument();
  });
});
