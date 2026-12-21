/**
 * IntegrityCheckPanel 测试：空稿件提示、运行 7 模式检查、
 * 通过/失败结果与引用接地展示、API 错误回显、推进门禁。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { IntegrityCheckPanel } from '../components/IntegrityCheckPanel';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { CheckpointView, IntegrityCheckResult, PipelineStateView } from '../types';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    get: vi.fn(),
    init: vi.fn(),
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    integrityCheck: vi.fn(),
    overrideIntegrityCheck: vi.fn(),
  },
}));

const mockPipeline = vi.mocked(researchPipelineApi);

function makeCheckpoint(status: CheckpointView['status'] = 'pending'): CheckpointView {
  return {
    id: 'cp-pre-integrity',
    project_id: 'project-1',
    stage: 'pre_integrity',
    status,
    created_at: '2026-12-04T00:00:00Z',
    confirmed_at: null,
    user_decision: null,
    revision_round: 0,
    note: null,
  };
}

function makePipelineState(): PipelineStateView {
  return {
    project_id: 'project-1',
    current_stage: 'pre_integrity',
    status: 'active',
    revision_round: 0,
    checkpoints: [makeCheckpoint()],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    next_stage_hint: null,
  };
}

function makeResult(overrides: Partial<IntegrityCheckResult> = {}): IntegrityCheckResult {
  return {
    passed: true,
    has_suspected: false,
    failure_count: 0,
    suspected_count: 0,
    results: [
      {
        mode: 'M1',
        verdict: 'PASS',
        reasoning: '未发现实现 bug 通过自审的迹象',
        checked_at: '2026-12-04T00:00:00Z',
      },
    ],
    grounding: { checked: true, paper_count: 2, unknown_keys: [] },
    ...overrides,
  };
}

function seedStore(draft: string) {
  useResearchWorkspaceStore.setState({
    activeProjectId: 'project-1',
    pipelineState: makePipelineState(),
    loading: false,
    error: null,
    draft,
  });
}

const PANEL_PROPS = {
  stage: 'pre_integrity' as const,
  title: '完整性自检',
  description: '投稿前检查 7 种 AI 科研失败模式。',
  nextLabel: '进入模拟审稿',
};

describe('IntegrityCheckPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      loading: false,
      error: null,
      draft: '',
    });
  });

  it('稿件为空时提示且运行按钮禁用', () => {
    seedStore('');
    render(<IntegrityCheckPanel {...PANEL_PROPS} />);

    expect(screen.getByText(/稿件为空。请先在「论文写作」阶段撰写内容/)).toBeInTheDocument();
    expect(screen.getByText('运行检查').closest('button')).toBeDisabled();
    expect(screen.getByText('进入模拟审稿')).toBeDisabled();
  });

  it('空稿提示中可打开导入已有稿件对话框', () => {
    seedStore('');
    render(<IntegrityCheckPanel {...PANEL_PROPS} />);

    fireEvent.click(screen.getByText('导入已有稿件'));
    expect(screen.getByRole('heading', { name: '导入已有稿件' })).toBeInTheDocument();
  });

  it('运行检查调用 API 并展示通过与引用接地', async () => {
    seedStore('草稿正文 [cite:p1]。');
    mockPipeline.integrityCheck.mockResolvedValue(makeResult());

    render(<IntegrityCheckPanel {...PANEL_PROPS} />);
    fireEvent.click(screen.getByText('运行检查'));

    await waitFor(() =>
      expect(mockPipeline.integrityCheck).toHaveBeenCalledWith(
        'project-1',
        '草稿正文 [cite:p1]。',
        'pre_integrity',
      ),
    );
    expect(await screen.findByText('检查通过')).toBeInTheDocument();
    expect(screen.getByText('引用接地：对照文献池 2 篇，全部引用可解析')).toBeInTheDocument();
    expect(screen.getByText('重新检查')).toBeInTheDocument();
    expect(screen.getByText('进入模拟审稿')).not.toBeDisabled();
  });

  it('失败结果展示失败数与未知引用，仍允许推进', async () => {
    seedStore('草稿正文 [cite:ghost]。');
    mockPipeline.integrityCheck.mockResolvedValue(
      makeResult({
        passed: false,
        failure_count: 1,
        results: [
          {
            mode: 'M2',
            verdict: 'FAIL',
            reasoning: '引用了文献池中不存在的 key',
            checked_at: '2026-12-04T00:00:00Z',
          },
        ],
        grounding: { checked: true, paper_count: 2, unknown_keys: ['ghost'] },
      }),
    );

    render(<IntegrityCheckPanel {...PANEL_PROPS} />);
    fireEvent.click(screen.getByText('运行检查'));

    expect(await screen.findByText('发现 1 项失败')).toBeInTheDocument();
    expect(screen.getByText('引用接地：对照文献池 2 篇，未知引用：ghost')).toBeInTheDocument();
    expect(screen.getByText(/未通过时可继续推进/)).toBeInTheDocument();
    expect(screen.getByText('进入模拟审稿')).not.toBeDisabled();
  });

  it('API 失败时回显错误并保持推进禁用', async () => {
    seedStore('草稿正文。');
    mockPipeline.integrityCheck.mockRejectedValue(new Error('LLM 不可用'));

    render(<IntegrityCheckPanel {...PANEL_PROPS} />);
    fireEvent.click(screen.getByText('运行检查'));

    expect(await screen.findByText('LLM 不可用')).toBeInTheDocument();
    expect(screen.getByText('进入模拟审稿')).toBeDisabled();
  });

  it('待裁定 SUSPECTED 项可填写理由记录裁定并刷新通过', async () => {
    seedStore('草稿正文。');
    mockPipeline.integrityCheck.mockResolvedValue(
      makeResult({
        passed: false,
        has_suspected: true,
        suspected_count: 1,
        pending_count: 1,
        report_id: 'r1',
        results: [
          {
            mode: 'M2',
            verdict: 'SUSPECTED',
            reasoning: '引用存疑',
            checked_at: '2026-12-04T00:00:00Z',
          },
        ],
      }),
    );
    mockPipeline.overrideIntegrityCheck.mockResolvedValue(
      makeResult({
        passed: true,
        report_id: 'r1',
        results: [
          {
            mode: 'M2',
            verdict: 'SUSPECTED',
            reasoning: '引用存疑',
            checked_at: '2026-12-04T00:00:00Z',
          },
        ],
        overrides: [
          {
            mode: 'M2',
            action: 'override_with_reason',
            reason: '已核对原文',
            decided_at: '2026-12-04T00:01:00Z',
          },
        ],
      }),
    );

    render(<IntegrityCheckPanel {...PANEL_PROPS} />);
    fireEvent.click(screen.getByText('运行检查'));

    expect(await screen.findByText('有 1 项待人工裁定')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('填写裁定理由（必填）'), {
      target: { value: '已核对原文' },
    });
    fireEvent.click(screen.getByText('记录裁定'));

    await waitFor(() =>
      expect(mockPipeline.overrideIntegrityCheck).toHaveBeenCalledWith(
        'project-1',
        'r1',
        'M2',
        'override_with_reason',
        '已核对原文',
      ),
    );
    expect(await screen.findByText('检查通过')).toBeInTheDocument();
    expect(screen.getByText(/已裁定（已复核接受）：已核对原文/)).toBeInTheDocument();
    expect(screen.getByText('进入模拟审稿')).not.toBeDisabled();
  });
});
