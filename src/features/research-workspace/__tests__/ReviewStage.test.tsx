/**
 * ReviewStage 测试：证据绑定展示（P1-2 并行互盲 + 证据绑定）。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { peerReviewApi } from '../../../shared/api/peerReviewApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { ReviewStage } from '../stages/ReviewStage';
import type { PeerReviewReport } from '../types';

vi.mock('../../../shared/api/peerReviewApi', () => ({
  peerReviewApi: {
    run: vi.fn(),
    roles: vi.fn().mockResolvedValue([]),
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

const mockPeerReview = vi.mocked(peerReviewApi);

function makeReport(overrides: Partial<PeerReviewReport> = {}): PeerReviewReport {
  return {
    project_id: 'p1',
    paper_title: 'T',
    decision: 'major',
    rationale: '存在对照不足',
    roadmap: [{ priority: 1, description: '补充对照实验' }],
    created_at: '2026-12-06T00:00:00Z',
    grounding: { checked: true, paper_count: 2, unbound_count: 1 },
    reviewer_reports: [
      {
        role: 'methodology_reviewer',
        summary: '总体可接受',
        rebuttal_strength: 2,
        bound_count: 1,
        unbound_count: 1,
        findings: [
          {
            role: 'methodology_reviewer',
            severity: 'major',
            title: '缺少对照',
            detail: '未说明对照设置',
            suggestion: '补充对照',
            location: '第3节',
            evidence: '三个数据集上对比基线方法',
            evidence_ok: true,
          },
          {
            role: 'methodology_reviewer',
            severity: 'minor',
            title: '表述模糊',
            detail: '结论表述含混',
            suggestion: '',
            location: '',
            evidence: '',
            evidence_ok: false,
          },
        ],
      },
    ],
    ...overrides,
  };
}

function setup(report: PeerReviewReport) {
  useResearchWorkspaceStore.setState({
    activeProjectId: 'p1',
    draft: '实验设置：我们在三个数据集上对比基线方法。',
    peerReviewReport: report,
  });
  return render(<ReviewStage />);
}

describe('ReviewStage 证据绑定', () => {
  beforeEach(() => {
    mockPeerReview.roles.mockResolvedValue([]);
    vi.mocked(researchPipelineApi.recordArtifact).mockReset();
  });

  it('渲染已绑定意见的逐字证据', () => {
    setup(makeReport());
    expect(screen.getByText(/证据：「三个数据集上对比基线方法」/)).toBeInTheDocument();
  });

  it('未绑定证据的意见显示徽标', () => {
    setup(makeReport());
    expect(screen.getByText('未绑定证据')).toBeInTheDocument();
    expect(screen.getByText('证据：未能引用稿件原文')).toBeInTheDocument();
  });

  it('展示文献池接地统计与审稿人绑定计数', () => {
    setup(makeReport());
    expect(screen.getByText(/证据绑定：对照文献池 2 篇，1 条意见未绑定证据/)).toBeInTheDocument();
    expect(screen.getByText('证据 1/2')).toBeInTheDocument();
  });

  it('无护照时提示文献池未参与校验', () => {
    setup(
      makeReport({
        grounding: { checked: false, paper_count: 0, unbound_count: 0 },
      }),
    );
    expect(screen.getByText(/文献池未参与 cite key 核对（未找到护照）/)).toBeInTheDocument();
  });

  it('稿件为空时提供前往写作与导入已有稿件入口', () => {
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1', draft: '' });
    render(<ReviewStage />);

    expect(screen.getByText('前往写作阶段')).toBeInTheDocument();
    fireEvent.click(screen.getByText('导入已有稿件'));
    expect(screen.getByRole('heading', { name: '导入已有稿件' })).toBeInTheDocument();
  });

  it('填写目标期刊/会议时透传 venue；空值时保持原调用签名', async () => {
    mockPeerReview.run.mockResolvedValue(makeReport());
    vi.mocked(researchPipelineApi.recordArtifact).mockResolvedValue({} as never);
    setup(makeReport());

    fireEvent.change(screen.getByLabelText('目标期刊/会议'), {
      target: { value: ' Nature Machine Intelligence ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '重新审稿' }));
    await waitFor(() =>
      expect(mockPeerReview.run).toHaveBeenCalledWith(
        'p1',
        '实验设置：我们在三个数据集上对比基线方法。',
        '',
        undefined,
        'Nature Machine Intelligence',
      ),
    );

    mockPeerReview.run.mockClear();
    fireEvent.change(screen.getByLabelText('目标期刊/会议'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: '重新审稿' }));
    await waitFor(() =>
      expect(mockPeerReview.run).toHaveBeenCalledWith(
        'p1',
        '实验设置：我们在三个数据集上对比基线方法。',
      ),
    );
  });

  it('渲染 Journal-Fit 审稿人标签', () => {
    const report = makeReport();
    report.reviewer_reports = [
      {
        role: 'journal_fit_reviewer',
        summary: '契合度可接受',
        rebuttal_strength: 0,
        bound_count: 1,
        unbound_count: 0,
        findings: [
          {
            role: 'journal_fit_reviewer',
            severity: 'minor',
            title: 'scope 偏广',
            detail: '需收窄',
            suggestion: '聚焦',
            location: '',
            evidence: '实验设置：我们在三个数据集上对比基线方法。',
            evidence_ok: true,
          },
        ],
      },
    ];
    setup(report);
    expect(screen.getByText('期刊契合度审稿人')).toBeInTheDocument();
    expect(screen.getByText('scope 偏广')).toBeInTheDocument();
  });
});
