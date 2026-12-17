/**
 * 单环节工具页测试：页签切换、项目文献池选择、四个工具的运行与结果展示。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useSearchParams } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { peerReviewApi } from '../../../shared/api/peerReviewApi';
import { projectApi, type ProjectSummary } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { researchWritingApi } from '../../../shared/api/researchWritingApi';
import {
  StandaloneToolPage,
  isStandaloneToolId,
  type StandaloneToolId,
} from '../standalone/StandaloneToolPage';
import type { PeerReviewReport } from '../types';

vi.mock('../../../shared/api/projectApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/projectApi')>();
  return {
    ...actual,
    projectApi: { ...actual.projectApi, list: vi.fn() },
  };
});

vi.mock('../../../shared/api/peerReviewApi', () => ({
  peerReviewApi: { run: vi.fn(), roles: vi.fn(), calibrate: vi.fn() },
}));

vi.mock('../../../shared/api/researchPipelineApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/researchPipelineApi')>();
  return {
    ...actual,
    researchPipelineApi: {
      ...actual.researchPipelineApi,
      standaloneIntegrityCheck: vi.fn(),
      citationCheck: vi.fn(),
      standaloneFactCheck: vi.fn(),
    },
  };
});

vi.mock('../../../shared/api/researchWritingApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/researchWritingApi')>();
  return {
    ...actual,
    researchWritingApi: {
      ...actual.researchWritingApi,
      listTemplates: vi.fn(),
      standaloneOutline: vi.fn(),
      standaloneBilingualAbstract: vi.fn(),
    },
  };
});

function makeProject(overrides: Partial<ProjectSummary> = {}): ProjectSummary {
  return {
    id: 'p-1',
    name: '论文项目',
    path: '/ws/paper',
    createdAt: 1,
    lastOpenedAt: 2,
    sessionCount: 0,
    lastSessionId: null,
    allowedPaths: [],
    ...overrides,
  };
}

/** 与 ResearchWorkspace 相同：从 ?tool= 派生当前工具页签。 */
function ToolPageHost() {
  const [params] = useSearchParams();
  const raw = params.get('tool');
  const tool: StandaloneToolId = isStandaloneToolId(raw) ? raw : 'review';
  return <StandaloneToolPage tool={tool} />;
}

function renderPage(url = '/research?tool=review') {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <ToolPageHost />
    </MemoryRouter>,
  );
}

const REVIEW_REPORT: PeerReviewReport = {
  project_id: 'p-1',
  paper_title: '',
  decision: 'minor',
  rationale: '整体可行，需要补充对照。',
  roadmap: [{ priority: 1, description: '补充对照组' }],
  reviewer_reports: [
    {
      role: 'methodology_reviewer',
      summary: '方法基本成立',
      rebuttal_strength: 1,
      bound_count: 1,
      unbound_count: 0,
      findings: [
        {
          role: 'methodology_reviewer',
          severity: 'major',
          title: '缺少对照设置',
          detail: '未说明对照',
          suggestion: '补充对照',
          location: '第3节',
        },
      ],
    },
  ],
  created_at: '2026-12-15T00:00:00Z',
  grounding: { checked: true, paper_count: 2, unbound_count: 0 },
};

describe('StandaloneToolPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(projectApi.list).mockResolvedValue([makeProject()]);
    vi.mocked(researchWritingApi.listTemplates).mockResolvedValue([]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('渲染页签与项目选择器，并可用页签切换工具', async () => {
    renderPage();
    expect(screen.getByText('单环节工具')).toBeTruthy();
    expect(screen.getByRole('heading', { name: '模拟审稿' })).toBeTruthy();
    await waitFor(() => expect(screen.getByRole('option', { name: '论文项目' })).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '完整性检查' }));
    expect(screen.getByRole('heading', { name: '完整性检查' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '引用检查' }));
    expect(screen.getByRole('heading', { name: '引用检查' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '生成大纲' }));
    expect(screen.getByRole('heading', { name: '生成大纲' })).toBeTruthy();
  });

  it('审稿：空输入禁用，运行后传入所选项目并展示报告', async () => {
    vi.mocked(peerReviewApi.run).mockResolvedValue(REVIEW_REPORT);
    renderPage('/research?tool=review&project=p-1');

    const runButton = screen.getByRole('button', { name: '运行审稿' });
    expect((runButton as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '稿件正文 [cite:p1]' },
    });
    expect((runButton as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(runButton);

    await waitFor(() => expect(screen.getByText('编辑决策')).toBeTruthy());
    expect(peerReviewApi.run).toHaveBeenCalledWith('p-1', '稿件正文 [cite:p1]');
    expect(screen.getByText('小修')).toBeTruthy();
    expect(screen.getByText('改进路线图')).toBeTruthy();
    expect(screen.getByText('补充对照组')).toBeTruthy();
    expect(screen.getByText('方法论审稿人')).toBeTruthy();
    expect(screen.getByText('缺少对照设置')).toBeTruthy();
    expect(screen.getByText(/对照文献池 2 篇/)).toBeTruthy();
  });

  it('审稿：未选项目时以空 project_id 调用', async () => {
    vi.mocked(peerReviewApi.run).mockResolvedValue(REVIEW_REPORT);
    renderPage('/research?tool=review');
    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '运行审稿' }));
    await waitFor(() => expect(peerReviewApi.run).toHaveBeenCalledWith('', '正文'));
  });

  it('审稿：填写目标期刊/会议时透传 venue', async () => {
    vi.mocked(peerReviewApi.run).mockResolvedValue(REVIEW_REPORT);
    renderPage('/research?tool=review');
    fireEvent.change(screen.getByLabelText('目标期刊/会议'), {
      target: { value: 'NeurIPS' },
    });
    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '运行审稿' }));
    await waitFor(() =>
      expect(peerReviewApi.run).toHaveBeenCalledWith('', '正文', '', undefined, 'NeurIPS'),
    );
  });

  it('审稿：失败时展示错误信息', async () => {
    vi.mocked(peerReviewApi.run).mockRejectedValue(new Error('LLM 不可用'));
    renderPage('/research?tool=review');
    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '运行审稿' }));
    await waitFor(() => expect(screen.getByText('LLM 不可用')).toBeTruthy());
  });

  it('完整性检查：运行并展示 7 模式结果与引用接地', async () => {
    vi.mocked(researchPipelineApi.standaloneIntegrityCheck).mockResolvedValue({
      passed: true,
      has_suspected: false,
      failure_count: 0,
      suspected_count: 0,
      results: [
        { mode: 'M1', verdict: 'PASS', reasoning: 'ok', checked_at: '2026-12-15T00:00:00Z' },
      ],
      grounding: { checked: true, paper_count: 2, unknown_keys: [] },
    });
    renderPage('/research?tool=integrity&project=p-1');

    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '正文 [cite:p1]' },
    });
    fireEvent.click(screen.getByRole('button', { name: '运行检查' }));

    await waitFor(() => expect(screen.getByText('检查通过')).toBeTruthy());
    expect(researchPipelineApi.standaloneIntegrityCheck).toHaveBeenCalledWith('正文 [cite:p1]', {
      projectId: 'p-1',
    });
    expect(screen.getByText('实现 bug 通过自审')).toBeTruthy();
    expect(screen.getByText(/对照文献池 2 篇/)).toBeTruthy();
  });

  it('引用检查：展示统计、未知/未被引与参考文献预览', async () => {
    vi.mocked(researchPipelineApi.citationCheck).mockResolvedValue({
      checked: true,
      style: 'apa',
      paper_count: 2,
      citation_count: 2,
      cited_keys: ['p1'],
      unknown_keys: ['ghost'],
      uncited_keys: ['p2'],
      references: ['Alice Zhang (2020). Paper 1. *Venue*.'],
    });
    renderPage('/research?tool=citation&project=p-1');

    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '正文 [cite:p1] [cite:ghost]' },
    });
    fireEvent.click(screen.getByRole('button', { name: '检查引用' }));

    await waitFor(() => expect(screen.getByText(/共 2 处引用/)).toBeTruthy());
    expect(researchPipelineApi.citationCheck).toHaveBeenCalledWith('正文 [cite:p1] [cite:ghost]', {
      projectId: 'p-1',
      style: 'apa',
    });
    expect(screen.getByText(/1 个未知引用/)).toBeTruthy();
    expect(screen.getByText(/未知引用：ghost/)).toBeTruthy();
    expect(screen.getByText(/文献池中未被引用（1）：p2/)).toBeTruthy();
    expect(screen.getByText('参考文献预览（APA）')).toBeTruthy();
    expect(screen.getByText('Alice Zhang (2020). Paper 1. *Venue*.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'IEEE' }));
    expect(screen.getByRole('button', { name: 'IEEE' }).className).toContain('text-primary');
  });

  it('引用检查：未关联项目时提示仅扫描引用标记', async () => {
    vi.mocked(researchPipelineApi.citationCheck).mockResolvedValue({
      checked: false,
      style: 'apa',
      paper_count: 0,
      citation_count: 1,
      cited_keys: ['a'],
      unknown_keys: [],
      uncited_keys: [],
      references: [],
    });
    renderPage('/research?tool=citation');
    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '[cite:a]' },
    });
    fireEvent.click(screen.getByRole('button', { name: '检查引用' }));
    await waitFor(() => expect(screen.getByText('未关联项目文献池，仅扫描引用标记')).toBeTruthy());
  });

  it('引用检查：失败时展示错误信息', async () => {
    vi.mocked(researchPipelineApi.citationCheck).mockRejectedValue(new Error('draft 不能为空'));
    renderPage('/research?tool=citation');
    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '检查引用' }));
    await waitFor(() => expect(screen.getByText('draft 不能为空')).toBeTruthy());
  });

  it('事实核查：页签可切换，运行后展示判定、依据、修正建议与来源', async () => {
    vi.mocked(researchPipelineApi.standaloneFactCheck).mockResolvedValue({
      claims: [
        {
          claim: '大语言模型会产生幻觉现象。',
          verdict: 'supported',
          basis: '摘要明确支持',
          correction: '',
          sources: ['p1'],
        },
        {
          claim: '另一个足够长的核查论断内容。',
          verdict: 'unsupported',
          basis: '与证据矛盾',
          correction: '请改为……',
          sources: [],
        },
      ],
      summary: {
        total: 2,
        supported: 1,
        partially_supported: 0,
        unsupported: 1,
        unverifiable: 0,
      },
      paper_count: 2,
      generated_at: '2026-12-17T00:00:00+00:00',
    });
    renderPage('/research?tool=review&project=p-1');

    fireEvent.click(screen.getByRole('button', { name: '事实核查' }));
    expect(screen.getByRole('heading', { name: '事实核查' })).toBeTruthy();

    const draft = '大语言模型会产生幻觉现象。\n另一个足够长的核查论断内容。';
    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: draft },
    });
    fireEvent.click(screen.getByRole('button', { name: '运行核查' }));

    await waitFor(() => expect(screen.getByText(/共 2 条论断/)).toBeTruthy());
    expect(researchPipelineApi.standaloneFactCheck).toHaveBeenCalledWith(draft, {
      projectId: 'p-1',
    });
    expect(screen.getByText('大语言模型会产生幻觉现象。')).toBeTruthy();
    expect(screen.getByText(/依据：摘要明确支持/)).toBeTruthy();
    expect(screen.getByText(/来源：p1/)).toBeTruthy();
    expect(screen.getByText(/修正建议：请改为……/)).toBeTruthy();
  });

  it('生成大纲：加载模板、运行并展示章节与剔除警告', async () => {
    vi.mocked(researchWritingApi.listTemplates).mockResolvedValue([
      { id: 'imrad', name: 'IMRaD 论文', description: '', sections: [] },
    ]);
    vi.mocked(researchWritingApi.standaloneOutline).mockResolvedValue({
      title: '单环节大纲',
      template_id: 'imrad',
      paper_count: 2,
      sections: [
        {
          id: 'methodology',
          title: '方法',
          summary: '介绍方法',
          source_keys: ['p1'],
          order: 0,
        },
      ],
      rejected_keys: ['ghost'],
    });
    renderPage('/research?tool=outline&project=p-1');

    await waitFor(() => expect(screen.getByRole('option', { name: 'IMRaD 论文' })).toBeTruthy());
    fireEvent.change(screen.getByPlaceholderText(/一句话描述你的研究问题/), {
      target: { value: 'LLM 幻觉检测' },
    });
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));

    await waitFor(() => expect(screen.getByText('单环节大纲')).toBeTruthy());
    expect(researchWritingApi.standaloneOutline).toHaveBeenCalledWith({
      researchQuestion: 'LLM 幻觉检测',
      templateId: null,
      projectId: 'p-1',
    });
    expect(screen.getByText('模板 imrad')).toBeTruthy();
    expect(screen.getByText('参与文献 2 篇')).toBeTruthy();
    expect(screen.getByText('方法')).toBeTruthy();
    expect(screen.getByText(/文献池外引用键已剔除：ghost/)).toBeTruthy();
  });

  it('双语摘要：页签可切换，运行后展示中英文摘要与关键词', async () => {
    vi.mocked(researchWritingApi.standaloneBilingualAbstract).mockResolvedValue({
      language_pair: 'zh-en',
      zh: { abstract: '中文摘要正文。', keywords: ['检索增强', '幻觉检测'] },
      en: { abstract: 'English abstract text.', keywords: ['RAG'] },
    });
    renderPage('/research?tool=review');

    fireEvent.click(screen.getByRole('button', { name: '双语摘要' }));
    expect(screen.getByRole('heading', { name: '双语摘要' })).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '稿件正文。' },
    });
    fireEvent.click(screen.getByRole('button', { name: '生成摘要' }));

    await waitFor(() => expect(screen.getByText('中文摘要正文。')).toBeTruthy());
    expect(researchWritingApi.standaloneBilingualAbstract).toHaveBeenCalledWith({
      draft: '稿件正文。',
    });
    expect(screen.getByText('English abstract text.')).toBeTruthy();
    expect(screen.getByText(/关键词：检索增强；幻觉检测/)).toBeTruthy();
    expect(screen.getByText(/Keywords: RAG/)).toBeTruthy();
  });

  it('审稿校准：添加/删除金标案例、运行并展示 FNR/FPR 与逐例方向', async () => {
    vi.mocked(peerReviewApi.calibrate).mockResolvedValue({
      n: 2,
      venue: 'NeurIPS',
      generated_at: '2026-12-17T00:00:00+00:00',
      cases: [
        {
          index: 0,
          paper_title: '样例一',
          expected: 'minor',
          predicted: 'minor',
          direction: 'exact',
        },
        {
          index: 1,
          paper_title: '',
          expected: 'reject',
          predicted: 'accept',
          direction: 'lenient',
        },
      ],
      metrics: {
        n: 2,
        exact_agreement: 1,
        exact_agreement_rate: 0.5,
        acceptable_gold_n: 1,
        reject_gold_n: 1,
        sensitivity: 1,
        specificity: 0,
        fnr: 0,
        fpr: 1,
        balanced_accuracy: 0.5,
        minor_major_boundary: null,
        passed: false,
        missing_sides: [],
        thresholds: { fnr: 0.15, fpr: 0.1 },
      },
    });
    renderPage('/research?tool=review');

    fireEvent.click(screen.getByRole('button', { name: '审稿校准' }));
    expect(screen.getByRole('heading', { name: '审稿校准' })).toBeTruthy();
    const runButton = screen.getByRole('button', { name: '运行校准' });
    expect((runButton as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByPlaceholderText('论文标题（可选）'), {
      target: { value: '样例一' },
    });
    fireEvent.change(screen.getByPlaceholderText(/粘贴该案例的论文稿件/), {
      target: { value: '稿件一正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '添加案例' }));

    fireEvent.change(screen.getByLabelText('期望决策'), { target: { value: 'reject' } });
    fireEvent.change(screen.getByPlaceholderText(/粘贴该案例的论文稿件/), {
      target: { value: '稿件二正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '添加案例' }));
    expect(screen.getByText(/已添加 2 例/)).toBeTruthy();

    // 加一例再删除，验证删除逻辑
    fireEvent.change(screen.getByPlaceholderText(/粘贴该案例的论文稿件/), {
      target: { value: '稿件三正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '添加案例' }));
    expect(screen.getByText(/已添加 3 例/)).toBeTruthy();
    fireEvent.click(screen.getAllByRole('button', { name: '删除' })[2]);
    expect(screen.getByText(/已添加 2 例/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText('目标期刊/会议'), { target: { value: 'NeurIPS' } });
    fireEvent.click(screen.getByRole('button', { name: '运行校准' }));

    await waitFor(() => expect(screen.getByText(/共 2 例 · 四标签一致 1\/2/)).toBeTruthy());
    expect(peerReviewApi.calibrate).toHaveBeenCalledWith(
      [
        { paperTitle: '样例一', paperContent: '稿件一正文', expectedDecision: 'minor' },
        { paperTitle: '', paperContent: '稿件二正文', expectedDecision: 'reject' },
      ],
      'NeurIPS',
    );
    expect(screen.getByText(/阈值判定：未达标/)).toBeTruthy();
    expect(screen.getByText('#1 样例一')).toBeTruthy();
    expect(screen.getByText('#2 案例 2')).toBeTruthy();
    expect(screen.getByText('过宽')).toBeTruthy();
  });

  it('项目选择器：切换项目后写回 ?project= 并传给工具', async () => {
    vi.mocked(peerReviewApi.run).mockResolvedValue(REVIEW_REPORT);
    renderPage('/research?tool=review');
    await waitFor(() => expect(screen.getByRole('option', { name: '论文项目' })).toBeTruthy());

    fireEvent.change(screen.getByLabelText(/文献池项目/), { target: { value: 'p-1' } });
    fireEvent.change(screen.getByPlaceholderText(/粘贴论文稿件/), {
      target: { value: '正文' },
    });
    fireEvent.click(screen.getByRole('button', { name: '运行审稿' }));
    await waitFor(() => expect(peerReviewApi.run).toHaveBeenCalledWith('p-1', '正文'));
  });
});
