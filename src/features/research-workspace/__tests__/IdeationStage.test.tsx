/**
 * IdeationStage 测试：种子文献核验徽标（P2-1）+ 选题质量门禁（P2-3）。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useIdeationStore } from '../../research-ideation/ideationStore';
import type { GateIssue, RQBrief } from '../../research-ideation/types';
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

// ── P2-3：选题质量门禁 ────────────────────────────────────────────────────

function makeQualityBrief(overrides: Partial<RQBrief> = {}): RQBrief {
  return {
    ...makeBrief(),
    falsification_predictions: [
      {
        minimal_experiment: '在 200 条标注样本上对比有无检索增强',
        metric: '幻觉率',
        expected_direction: 'decrease',
        load_bearing_variable: '检索增强上下文',
        negative_control: '改用 BM25 召回替代',
        executed: false,
        observed_direction: '',
        observed_note: '',
      },
    ],
    naive_baseline: {
      naive_approach: '直接用 FAQ 检索',
      why_insufficient: '覆盖率不足 30%',
    },
    idea_quality: {
      axes: [
        { axis: 'A', score: 4, evidence: ['如何检测 LLM 幻觉？'], rationale: '问题重要' },
        { axis: 'B', score: 4, evidence: ['对照实验'], rationale: '' },
        { axis: 'C', score: 4, evidence: ['如何检测 LLM 幻觉？'], rationale: '' },
      ],
      pairwise_wins: 3,
      pairwise_losses: 1,
    },
    quality_report: {
      verdict: 'pass',
      blocking: false,
      issues: [],
      scores: [
        { axis: 'A', score: 4 },
        { axis: 'B', score: 4 },
        { axis: 'C', score: 4 },
      ],
    },
    ...overrides,
  };
}

function seedPipeline() {
  useResearchWorkspaceStore.setState({
    activeProjectId: 'p1',
    pipelineState: {
      project_id: 'p1',
      current_stage: 'ideation',
      status: 'active',
      revision_round: 0,
      checkpoints: [
        {
          id: 'cp-1',
          project_id: 'p1',
          stage: 'ideation',
          status: 'pending',
          created_at: '2026-12-04T00:00:00Z',
          confirmed_at: null,
          user_decision: null,
          revision_round: 0,
          note: null,
        },
      ],
      created_at: '2026-12-04T00:00:00Z',
      updated_at: '2026-12-04T00:00:00Z',
      next_stage_hint: null,
    },
    loading: false,
    error: null,
  });
}

function setupWithBrief(brief: RQBrief) {
  useIdeationStore.setState({
    sessionId: 's1',
    status: 'brief_ready',
    turns: [],
    brief,
    isLoading: false,
    error: null,
    maxTurns: 10,
  });
  return render(<IdeationStage />);
}

describe('IdeationStage 选题质量门禁', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      loading: false,
      error: null,
    });
  });

  it('渲染门禁结论徽标与三块内容', () => {
    setupWithBrief(makeQualityBrief());

    expect(screen.getByText('选题质量门禁')).toBeInTheDocument();
    expect(screen.getByText('通过')).toBeInTheDocument();
    expect(screen.getByText('可证伪性预测')).toBeInTheDocument();
    expect(screen.getByText(/幻觉率/)).toBeInTheDocument();
    expect(screen.getByText(/检索增强上下文/)).toBeInTheDocument();
    expect(screen.getByText('Naive Baseline')).toBeInTheDocument();
    expect(screen.getByText(/直接用 FAQ 检索/)).toBeInTheDocument();
    expect(screen.getByText('选题质量评分')).toBeInTheDocument();
    expect(screen.getByText(/轴 A：4 分/)).toBeInTheDocument();
    expect(screen.getByText(/成对盲评：3 胜 \/ 1 负/)).toBeInTheDocument();
  });

  it('阻塞级问题：显示原因并禁用阶段推进', () => {
    const issues: GateIssue[] = [
      {
        code: 'falsified',
        message: '预测已被证伪：预期 decrease，实测 increase',
        blocking: true,
        subject: 'prediction[0]',
      },
    ];
    seedPipeline();
    setupWithBrief(
      makeQualityBrief({
        quality_report: {
          verdict: 'blocked',
          blocking: true,
          issues,
          scores: [],
        },
      }),
    );

    expect(screen.getByText('未通过')).toBeInTheDocument();
    expect(screen.getByText('阻塞问题')).toBeInTheDocument();
    expect(screen.getAllByText(/预测已被证伪/).length).toBeGreaterThan(0);
    expect(screen.getByText(/选题质量门禁未通过：预测已被证伪/)).toBeInTheDocument();
    expect(screen.getByText('确认构思，进入文献阶段')).toBeDisabled();
  });

  it('仅建议级问题：不阻塞阶段推进', () => {
    seedPipeline();
    setupWithBrief(
      makeQualityBrief({
        quality_report: {
          verdict: 'advisory',
          blocking: false,
          issues: [
            {
              code: 'missing_naive_baseline',
              message: '缺少 naive baseline：未回答最朴素的版本是什么',
              blocking: false,
              subject: '',
            },
          ],
          scores: [],
        },
      }),
    );

    expect(screen.getByText('有改进建议')).toBeInTheDocument();
    expect(screen.getByText('改进建议')).toBeInTheDocument();
    expect(screen.getByText('确认构思，进入文献阶段')).not.toBeDisabled();
  });
});

// ── 轮次上限软着陆（max_turns 可选 + 达顶协商扩展）────────────────────────

describe('IdeationStage 轮次上限软着陆', () => {
  function setupConversation(overrides: Record<string, unknown> = {}) {
    useIdeationStore.setState({
      sessionId: 's1',
      status: 'exploring',
      turns: Array.from({ length: 10 }, (_, i) => ({
        role: i % 2 === 0 ? 'agent' : 'user',
        content: `turn ${i}`,
        turn_number: i + 1,
        detected_intent: null,
      })),
      brief: null,
      isLoading: false,
      error: null,
      maxTurns: 10,
      ...overrides,
    });
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
    return render(<IdeationStage />);
  }

  it('到顶时禁用输入并展示扩展/生成入口', () => {
    setupConversation();
    expect(screen.getByText(/已达轮次上限（10 轮）/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '再聊 5 轮' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '生成 RQ Brief' })).toBeInTheDocument();
    expect(screen.getByPlaceholderText('输入你的想法...')).toBeDisabled();
  });

  it('未到顶时不显示扩展入口', () => {
    setupConversation({ turns: [] });
    expect(screen.queryByRole('button', { name: '再聊 5 轮' })).not.toBeInTheDocument();
  });

  it('IdleView 选择轮数后以所选值启动', async () => {
    const originalStart = useIdeationStore.getState().start;
    const startSpy = vi.fn().mockResolvedValue(undefined);
    useIdeationStore.setState({
      sessionId: null,
      status: 'idle',
      turns: [],
      brief: null,
      isLoading: false,
      error: null,
      maxTurns: 10,
      maxTurnsCeiling: 40,
      start: startSpy,
    });
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
    render(<IdeationStage />);

    fireEvent.change(screen.getByPlaceholderText(/例如：我想研究/), {
      target: { value: '方向A' },
    });
    fireEvent.change(screen.getByRole('combobox', { name: '构思轮数' }), {
      target: { value: '20' },
    });
    fireEvent.click(screen.getByRole('button', { name: '开始构思' }));
    await waitFor(() => expect(startSpy).toHaveBeenCalledWith('方向A', 'p1', 20));
    useIdeationStore.setState({ start: originalStart });
  });
});

describe('IdeationStage 轮次上限细节', () => {
  function setupConversation(overrides: Record<string, unknown> = {}) {
    useIdeationStore.setState({
      sessionId: 's1',
      status: 'exploring',
      turns: Array.from({ length: 10 }, (_, i) => ({
        role: i % 2 === 0 ? 'agent' : 'user',
        content: `turn ${i}`,
        turn_number: i + 1,
        detected_intent: null,
      })),
      brief: null,
      isLoading: false,
      error: null,
      maxTurns: 10,
      maxTurnsCeiling: 40,
      ...overrides,
    });
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
    return render(<IdeationStage />);
  }

  it('达全局上限（40）时隐藏扩展按钮并提示生成 Brief', () => {
    setupConversation({
      maxTurns: 40,
      turns: Array.from({ length: 40 }, (_, i) => ({
        role: i % 2 === 0 ? 'agent' : 'user',
        content: `turn ${i}`,
        turn_number: i + 1,
        detected_intent: null,
      })),
    });
    expect(screen.getByText(/已达全局上限（40 轮）/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /再聊/ })).not.toBeInTheDocument();
  });

  it('点击再聊 5 轮调用 extend 并在上限提高后恢复输入', async () => {
    const originalExtend = useIdeationStore.getState().extend;
    const extendSpy = vi.fn(async () => {
      useIdeationStore.setState({ maxTurns: 15 });
    });
    setupConversation({ extend: extendSpy });
    fireEvent.click(screen.getByRole('button', { name: '再聊 5 轮' }));
    await waitFor(() => expect(extendSpy).toHaveBeenCalledWith(5));
    await waitFor(() => expect(screen.getByPlaceholderText('输入你的想法...')).not.toBeDisabled());
    useIdeationStore.setState({ extend: originalExtend });
  });

  it('超限时标题栏轮数钳制显示（不出现 11/10）', () => {
    setupConversation({
      turns: Array.from({ length: 11 }, (_, i) => ({
        role: i % 2 === 0 ? 'agent' : 'user',
        content: `turn ${i}`,
        turn_number: i + 1,
        detected_intent: null,
      })),
    });
    expect(screen.getByText('10/10 轮')).toBeInTheDocument();
  });
});

describe('IdeationStage 收敛提示', () => {
  const baseTurns = [
    { role: 'agent', content: 'a', turn_number: 1, detected_intent: null },
    { role: 'user', content: 'b', turn_number: 2, detected_intent: null },
    { role: 'agent', content: 'c', turn_number: 3, detected_intent: 'converging' },
  ];

  it('converging 状态展示收敛提示条', () => {
    useIdeationStore.setState({
      sessionId: 's1',
      status: 'converging',
      turns: baseTurns,
      brief: null,
      isLoading: false,
      error: null,
      maxTurns: 10,
      maxTurnsCeiling: 40,
    });
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
    render(<IdeationStage />);
    expect(screen.getByText(/对话已进入收敛（判据达标）/)).toBeInTheDocument();
  });

  it('exploring 状态不展示收敛提示条', () => {
    useIdeationStore.setState({
      sessionId: 's1',
      status: 'exploring',
      turns: baseTurns,
      brief: null,
      isLoading: false,
      error: null,
      maxTurns: 10,
      maxTurnsCeiling: 40,
    });
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
    render(<IdeationStage />);
    expect(screen.queryByText(/对话已进入收敛/)).not.toBeInTheDocument();
  });
});
