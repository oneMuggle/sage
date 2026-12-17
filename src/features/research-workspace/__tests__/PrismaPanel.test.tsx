/**
 * PrismaPanel 测试：读取已存报告 / 运行筛选（criteria 映射）/ 人工覆盖 / 错误态。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { literatureApi, type PrismaReport } from '../../../shared/api/literatureApi';
import { PrismaPanel } from '../components/literature/PrismaPanel';

vi.mock('../../../shared/api/literatureApi', () => ({
  literatureApi: {
    getPrisma: vi.fn(),
    prismaScreen: vi.fn(),
    prismaDecide: vi.fn(),
  },
}));

const mockApi = vi.mocked(literatureApi);

function makeReport(overrides: Partial<PrismaReport> = {}): PrismaReport {
  return {
    criteria: {
      include_keywords: ['LLM'],
      exclude_keywords: [],
      min_year: 2020,
      max_year: null,
    },
    overrides: [],
    flow: {
      records_identified: 3,
      duplicates_removed: 1,
      records_screened: 2,
      records_excluded: 1,
      exclusion_reasons: { year_out_of_range: 1 },
      studies_included: 1,
    },
    items: [
      {
        paper_key: 'p1',
        title: 'LLM Hallucination Survey',
        year: '2024',
        decision: 'include',
        reason: 'included',
        duplicate_of: null,
      },
      {
        paper_key: 'p2',
        title: 'Old Study',
        year: '2010',
        decision: 'exclude',
        reason: 'year_out_of_range',
        duplicate_of: null,
      },
      {
        paper_key: 'p3',
        title: 'LLM Hallucination Survey',
        year: '2024',
        decision: 'duplicate',
        reason: 'duplicate',
        duplicate_of: 'p1',
      },
    ],
    generated_at: '2026-12-17T00:00:00+00:00',
    ...overrides,
  };
}

describe('PrismaPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('未运行过筛查（getPrisma 返回 null）时展示引导文案', async () => {
    mockApi.getPrisma.mockResolvedValue(null);
    render(<PrismaPanel workspacePath="/ws" runId="run-1" />);
    expect(await screen.findByText(/尚未运行 PRISMA 筛查/)).toBeInTheDocument();
    expect(mockApi.getPrisma).toHaveBeenCalledWith('/ws', 'run-1');
  });

  it('展示流程计数、排除原因与条目决策（重复条目无覆盖按钮）', async () => {
    mockApi.getPrisma.mockResolvedValue(makeReport());
    render(<PrismaPanel workspacePath="/ws" runId="run-1" />);

    expect(
      await screen.findByText(/识别 3 · 去重 -1 · 筛查 2 · 排除 -1 · 纳入/),
    ).toBeInTheDocument();
    expect(screen.getByText(/year_out_of_range ×1/)).toBeInTheDocument();
    expect(screen.getByText('重复')).toBeInTheDocument();
    expect(screen.getByText(/（重复于 p1）/)).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '排除' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: '纳入' })).toHaveLength(1);
  });

  it('运行筛选：提交解析后的 criteria 并展示新报告', async () => {
    mockApi.getPrisma.mockResolvedValue(null);
    mockApi.prismaScreen.mockResolvedValue(makeReport());
    render(<PrismaPanel workspacePath="/ws" runId="run-1" />);
    await screen.findByText(/尚未运行 PRISMA 筛查/);

    fireEvent.change(screen.getByLabelText('纳入关键词'), {
      target: { value: 'LLM, 幻觉' },
    });
    fireEvent.change(screen.getByLabelText('排除关键词'), {
      target: { value: 'retracted' },
    });
    fireEvent.change(screen.getByLabelText('起始年份'), { target: { value: '2020' } });
    fireEvent.change(screen.getByLabelText('截止年份'), { target: { value: '2025' } });
    fireEvent.click(screen.getByRole('button', { name: '运行筛选' }));

    await waitFor(() =>
      expect(mockApi.prismaScreen).toHaveBeenCalledWith(
        '/ws',
        'run-1',
        {
          include_keywords: ['LLM', '幻觉'],
          exclude_keywords: ['retracted'],
          min_year: 2020,
          max_year: 2025,
        },
        [],
      ),
    );
    expect(await screen.findByText(/识别 3 · 去重 -1/)).toBeInTheDocument();
  });

  it('回填已存报告的 criteria，重跑筛选时保留已有 overrides', async () => {
    const existing = makeReport({
      overrides: [{ paper_key: 'p2', decision: 'include', reason: '经典奠基工作' }],
    });
    mockApi.getPrisma.mockResolvedValue(existing);
    mockApi.prismaScreen.mockResolvedValue(existing);
    render(<PrismaPanel workspacePath="/ws" runId="run-1" />);

    await waitFor(() => expect(screen.getByLabelText('纳入关键词')).toHaveValue('LLM'));
    expect(screen.getByLabelText('起始年份')).toHaveValue('2020');
    expect(screen.getByLabelText('排除关键词')).toHaveValue('');
    expect(screen.getByLabelText('截止年份')).toHaveValue('');

    fireEvent.click(screen.getByRole('button', { name: '运行筛选' }));
    await waitFor(() =>
      expect(mockApi.prismaScreen).toHaveBeenCalledWith(
        '/ws',
        'run-1',
        { include_keywords: ['LLM'], exclude_keywords: [], min_year: 2020 },
        [{ paper_key: 'p2', decision: 'include', reason: '经典奠基工作' }],
      ),
    );
  });

  it('人工覆盖：对 include 行点击「排除」调用 prismaDecide 并展示更新', async () => {
    mockApi.getPrisma.mockResolvedValue(makeReport());
    mockApi.prismaDecide.mockResolvedValue(
      makeReport({
        flow: {
          ...makeReport().flow,
          records_excluded: 2,
          studies_included: 0,
          exclusion_reasons: { year_out_of_range: 1, 人工覆盖: 1 },
        },
        items: [
          {
            paper_key: 'p1',
            title: 'LLM Hallucination Survey',
            year: '2024',
            decision: 'exclude',
            reason: '人工覆盖',
            duplicate_of: null,
          },
        ],
      }),
    );
    render(<PrismaPanel workspacePath="/ws" runId="run-1" />);

    const excludeButton = await screen.findByRole('button', { name: '排除' });
    fireEvent.click(excludeButton);

    await waitFor(() =>
      expect(mockApi.prismaDecide).toHaveBeenCalledWith('/ws', 'run-1', [
        { paper_key: 'p1', decision: 'exclude', reason: '人工覆盖' },
      ]),
    );
    expect(await screen.findByText(/人工覆盖 ×1/)).toBeInTheDocument();
  });

  it('加载失败展示错误信息', async () => {
    mockApi.getPrisma.mockRejectedValue(new Error('读取 PRISMA 报告失败'));
    render(<PrismaPanel workspacePath="/ws" runId="run-1" />);
    expect(await screen.findByText('读取 PRISMA 报告失败')).toBeInTheDocument();
  });
});
