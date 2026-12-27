/**
 * LiteratureStage 组件测试。
 *
 * 覆盖：工作区解析 + 运行列表、选择运行后的 navigate-step 展示、
 * 范围确认、命令步执行、终态前 StageGateBar 门控。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  literatureApi,
  type LiteratureRunStatus,
  type LiteratureStep,
} from '../../../shared/api/literatureApi';
import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useStore } from '../../../shared/lib/store';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { LiteratureStage } from '../stages/LiteratureStage';

const { mockNavigate } = vi.hoisted(() => ({ mockNavigate: vi.fn() }));

vi.mock('react-router-dom', () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock('../../../shared/api/literatureApi', () => ({
  literatureApi: {
    listSites: vi.fn(),
    createRun: vi.fn(),
    listRuns: vi.fn(),
    getRun: vi.fn(),
    nextStep: vi.fn(),
    confirmScope: vi.fn(),
    prepare: vi.fn(),
    record: vi.fn(),
    runStage: vi.fn(),
    autoRun: vi.fn(),
    validate: vi.fn(),
    exportPassport: vi.fn(),
    getPrisma: vi.fn(),
    prismaScreen: vi.fn(),
    prismaDecide: vi.fn(),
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
    createSession: vi.fn(),
    listMaterials: vi.fn(),
    updateMaterial: vi.fn(),
    addMaterial: vi.fn(),
    removeMaterial: vi.fn(),
  },
}));

const mockLiterature = vi.mocked(literatureApi);
const mockProject = vi.mocked(projectApi);
const mockPipeline = vi.mocked(researchPipelineApi);

const RUN_ID = 'run-1';

function makeStatus(): LiteratureRunStatus {
  return {
    run_id: RUN_ID,
    topic: 'LLM 幻觉检测',
    site_id: 'xueshu789',
    status: 'active',
    queries: 2,
    papers: 5,
    evidence: 3,
    claims: 0,
    has_outline: false,
    has_draft: false,
    has_verification: false,
    has_claims: false,
    has_metadata_verification: false,
    has_ledger: false,
    has_verification_report: false,
    has_rubric_review: false,
    recovery: {},
  };
}

function makeStep(overrides: Partial<LiteratureStep> = {}): LiteratureStep {
  return {
    step_id: 'scope_confirm',
    kind: 'user_step',
    stage: 'scope_confirm',
    title: '确认调研范围',
    prompt_path: null,
    input_paths: [],
    output_path: null,
    routing_signal: null,
    question_spec: { type: 'confirm_scope' },
    answer_path: 'scope.json',
    command: null,
    terminal_state: null,
    needs_work: [],
    recovery_budget: 2,
    recovery_used: 0,
    ...overrides,
  };
}

async function openFirstRun() {
  render(<LiteratureStage />);
  await waitFor(() => expect(mockLiterature.listRuns).toHaveBeenCalledWith('/ws'));
  const select = screen.getByRole('combobox', {
    name: '选择调研运行',
  }) as HTMLSelectElement;
  fireEvent.change(select, { target: { value: RUN_ID } });
  await waitFor(() => expect(mockLiterature.getRun).toHaveBeenCalledWith('/ws', RUN_ID));
  await waitFor(() => expect(mockLiterature.nextStep).toHaveBeenCalledWith('/ws', RUN_ID));
}

/** StageGateBar 依赖流水线状态；门禁相关用例需先种子一个 literature 阶段 PENDING checkpoint。 */
function seedLiteratureCheckpoint() {
  useResearchWorkspaceStore.setState({
    pipelineState: {
      project_id: 'project-1',
      current_stage: 'literature',
      status: 'active',
      revision_round: 0,
      checkpoints: [
        {
          id: 'cp-lit-1',
          project_id: 'project-1',
          stage: 'literature',
          status: 'pending',
          created_at: '2026-12-05T08:00:00+00:00',
          confirmed_at: null,
          user_decision: null,
          revision_round: 0,
          note: null,
        },
      ],
      created_at: '2026-12-05T08:00:00+00:00',
      updated_at: '2026-12-05T08:00:00+00:00',
      next_stage_hint: 'planning',
    },
  });
}

describe('LiteratureStage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-1',
      pipelineState: null,
      loading: false,
      error: null,
    });
    mockProject.getLocation.mockResolvedValue('/ws');
    mockProject.createSession.mockResolvedValue({
      project: {} as never,
      session: { id: 'session-1' } as never,
    });
    useStore.setState({ currentSessionId: null });
    mockLiterature.listSites.mockResolvedValue({
      sites: [{ id: 'test-site', name: 'Test Site' }],
    });
    mockLiterature.listRuns.mockResolvedValue({
      runs: [
        {
          run_id: RUN_ID,
          topic: 'LLM 幻觉检测',
          status: 'active',
          created_at: '2026-12-05T08:00:00+00:00',
          updated_at: '2026-12-05T08:10:00+00:00',
        },
      ],
      skipped: 0,
    });
    mockLiterature.getRun.mockResolvedValue(makeStatus());
    mockLiterature.getPrisma.mockResolvedValue(null);
    mockPipeline.recordArtifact.mockResolvedValue({
      id: 'artifact-1',
      project_id: 'project-1',
      stage: 'ideation',
      kind: 'rq_brief',
      path: null,
      sha256: null,
      metadata: {},
      created_at: '2026-12-05T08:00:00+00:00',
    });
  });

  it('解析工作区并展示运行列表', async () => {
    mockLiterature.nextStep.mockResolvedValue(makeStep());
    render(<LiteratureStage />);

    await waitFor(() => expect(mockProject.getLocation).toHaveBeenCalledWith('project-1'));
    await waitFor(() => expect(mockLiterature.listRuns).toHaveBeenCalledWith('/ws'));

    expect(await screen.findByText('LLM 幻觉检测（进行中）')).toBeInTheDocument();
    expect(screen.getByText('新建调研')).toBeInTheDocument();
  });

  it('选择运行后展示范围确认并可确认', async () => {
    mockLiterature.nextStep.mockResolvedValue(makeStep());
    mockLiterature.confirmScope.mockResolvedValue({
      step: makeStep({
        step_id: 'search',
        kind: 'llm_step',
        stage: 'search',
        title: '检索文献',
        prompt_path: 'provenance/search/prompt.md',
        output_path: 'provenance/search/result.json',
      }),
    });

    await openFirstRun();

    const textarea = await screen.findByPlaceholderText(/确认调研范围/);
    expect(textarea).toHaveValue('LLM 幻觉检测');

    fireEvent.change(textarea, { target: { value: '范围：LLM 幻觉检测' } });
    fireEvent.click(screen.getByText('确认范围'));

    await waitFor(() =>
      expect(mockLiterature.confirmScope).toHaveBeenCalledWith('/ws', RUN_ID, '范围：LLM 幻觉检测'),
    );
    expect(await screen.findByText('检索文献')).toBeInTheDocument();
    expect(screen.getByText('复制执行指令')).toBeInTheDocument();
    expect(screen.getByText('在对话中执行')).toBeInTheDocument();
  });

  it('llm_step 可一键在对话中执行（创建会话并携带指令跳转）', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'llm_draft',
        kind: 'llm_step',
        stage: 'draft',
        title: '生成草稿',
        prompt_path: 'provenance/draft/prompt.md',
      }),
    );
    await openFirstRun();

    fireEvent.click(await screen.findByRole('button', { name: '在对话中执行' }));

    await waitFor(() => expect(mockProject.createSession).toHaveBeenCalledWith('project-1'));
    expect(mockNavigate).toHaveBeenCalledWith('/chat', {
      state: expect.objectContaining({
        pendingMessage: expect.stringContaining(`run_id: ${RUN_ID}`),
      }),
    });
    expect(useStore.getState().currentSessionId).toBe('session-1');
  });

  it('在对话中执行失败时展示错误且不跳转', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'llm_draft',
        kind: 'llm_step',
        stage: 'draft',
        title: '生成草稿',
      }),
    );
    mockProject.createSession.mockRejectedValue(new Error('会话创建失败'));
    await openFirstRun();

    fireEvent.click(await screen.findByRole('button', { name: '在对话中执行' }));

    expect(await screen.findByText('会话创建失败')).toBeInTheDocument();
    expect(mockNavigate).not.toHaveBeenCalled();
    expect(useStore.getState().currentSessionId).toBeNull();
  });

  it('快速双击「在对话中执行」只创建一个会话', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'llm_draft',
        kind: 'llm_step',
        stage: 'draft',
        title: '生成草稿',
      }),
    );
    let resolveSession: ((value: unknown) => void) | undefined;
    mockProject.createSession.mockReturnValue(
      new Promise((resolve) => {
        resolveSession = resolve;
      }) as never,
    );
    await openFirstRun();

    const button = await screen.findByRole('button', { name: '在对话中执行' });
    fireEvent.click(button);
    fireEvent.click(button);

    expect(mockProject.createSession).toHaveBeenCalledTimes(1);
    resolveSession?.({ project: {}, session: { id: 'session-1' } });
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledTimes(1));
  });

  it('未绑定项目时不展示「在对话中执行」', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'llm_draft',
        kind: 'llm_step',
        stage: 'draft',
        title: '生成草稿',
      }),
    );
    await openFirstRun();
    expect(screen.getByRole('button', { name: '在对话中执行' })).toBeInTheDocument();

    act(() => {
      useResearchWorkspaceStore.setState({ activeProjectId: null });
    });

    expect(screen.queryByRole('button', { name: '在对话中执行' })).not.toBeInTheDocument();
  });

  it('llm_step 可后端自动执行并刷新下一步', async () => {
    mockLiterature.nextStep
      .mockResolvedValueOnce(
        makeStep({
          step_id: 'search',
          kind: 'llm_step',
          stage: 'search',
          title: '检索文献',
          prompt_path: 'provenance/search/prompt.md',
        }),
      )
      .mockResolvedValueOnce(
        makeStep({
          step_id: 'evidence',
          kind: 'llm_step',
          stage: 'evidence',
          title: '抽取证据',
        }),
      );
    mockLiterature.autoRun.mockResolvedValue({
      steps: [{ stage: 'search', kind: 'llm', code: 'ok', ok: true }],
      stopped_reason: 'max_steps',
      next: makeStep({ stage: 'evidence', kind: 'llm_step', title: '抽取证据' }),
    });
    await openFirstRun();

    fireEvent.click(await screen.findByRole('button', { name: '自动执行' }));

    await waitFor(() => expect(mockLiterature.autoRun).toHaveBeenCalledWith('/ws', RUN_ID, 1));
    expect(await screen.findByText('抽取证据')).toBeInTheDocument();
  });

  it('自动执行失败时展示错误', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'search',
        kind: 'llm_step',
        stage: 'search',
        title: '检索文献',
      }),
    );
    mockLiterature.autoRun.mockResolvedValue({
      steps: [{ stage: 'search', kind: 'llm', code: 'parse_error', ok: false, error: 'bad' }],
      stopped_reason: 'parse_error',
      next: makeStep({ stage: 'search', kind: 'llm_step', title: '检索文献' }),
    });
    await openFirstRun();

    fireEvent.click(await screen.findByRole('button', { name: '自动执行' }));

    expect(await screen.findByText(/自动执行失败（search）：parse_error/)).toBeInTheDocument();
  });

  it('命令步可执行并展示结果', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'assemble',
        kind: 'command',
        stage: 'assemble',
        title: '组装全文',
        command: { action: 'run', stage: 'assemble' },
      }),
    );
    mockLiterature.runStage.mockResolvedValue({
      stage: 'assemble',
      ok: true,
      artifacts: ['draft.md'],
      errors: [],
      warnings: [],
      degraded: false,
    });

    await openFirstRun();
    fireEvent.click(await screen.findByText('运行本阶段'));

    await waitFor(() =>
      expect(mockLiterature.runStage).toHaveBeenCalledWith('/ws', RUN_ID, 'assemble'),
    );
    expect(await screen.findByText('执行成功')).toBeInTheDocument();
    expect(screen.getByText(/产物：draft.md/)).toBeInTheDocument();
  });

  it('非终态时门禁条禁用推进', async () => {
    seedLiteratureCheckpoint();
    mockLiterature.nextStep.mockResolvedValue(makeStep());
    await openFirstRun();

    const advance = screen.getByText('确认文献调研，进入规划阶段');
    expect(advance).toBeDisabled();
    expect(screen.getByText(/文献流水线尚未完成：确认调研范围/)).toBeInTheDocument();
  });

  it('终态（done）时门禁条可推进', async () => {
    seedLiteratureCheckpoint();
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'terminal',
        kind: 'terminal',
        stage: '__terminal__',
        title: '流水线完成',
        terminal_state: 'done',
      }),
    );
    await openFirstRun();

    expect((await screen.findAllByText('流水线完成')).length).toBeGreaterThan(0);
    expect(screen.getByText('确认文献调研，进入规划阶段')).toBeEnabled();
    expect(screen.getByText('生成护照')).toBeInTheDocument();
  });

  it('生成护照后登记产物链（literature_run + passport）', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'terminal',
        kind: 'terminal',
        stage: '__terminal__',
        title: '流水线完成',
        terminal_state: 'done',
      }),
    );
    mockLiterature.exportPassport.mockResolvedValue({
      schema_version: '2',
      run_id: RUN_ID,
      topic: 'LLM 幻觉检测',
      counts: { papers: 5, evidence: 3, claims: 1, queries: 2 },
      paths: { zip: '/ws/export/passport.zip' },
      files: [],
    });
    await openFirstRun();

    fireEvent.click(await screen.findByText('生成护照'));

    await waitFor(() => expect(mockPipeline.recordArtifact).toHaveBeenCalledTimes(2));
    expect(mockPipeline.recordArtifact).toHaveBeenCalledWith('project-1', {
      stage: 'literature',
      kind: 'literature_run',
      path: RUN_ID,
      metadata: { topic: 'LLM 幻觉检测' },
    });
    expect(mockPipeline.recordArtifact).toHaveBeenCalledWith('project-1', {
      stage: 'literature',
      kind: 'passport',
      path: '/ws/export/passport.zip',
      metadata: { papers: 5, evidence: 3, claims: 1, queries: 2 },
    });
  });
});

describe('LiteratureStage 自动推进步数（P2）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-1',
      pipelineState: null,
      loading: false,
      error: null,
    });
    mockProject.getLocation.mockResolvedValue('/ws');
    useStore.setState({ currentSessionId: null });
    mockLiterature.listSites.mockResolvedValue({
      sites: [{ id: 'test-site', name: 'Test Site' }],
    });
    mockLiterature.listRuns.mockResolvedValue({
      runs: [
        {
          run_id: RUN_ID,
          topic: 'LLM 幻觉检测',
          status: 'active',
          created_at: '2026-12-05T08:00:00+00:00',
          updated_at: '2026-12-05T08:10:00+00:00',
        },
      ],
      skipped: 0,
    });
    mockLiterature.getRun.mockResolvedValue(makeStatus());
    mockLiterature.getPrisma.mockResolvedValue(null);
    mockPipeline.recordArtifact.mockResolvedValue({
      id: 'artifact-1',
      project_id: 'project-1',
      stage: 'ideation',
      kind: 'rq_brief',
      path: null,
      sha256: null,
      metadata: {},
      created_at: '2026-12-05T08:00:00+00:00',
    });
  });

  it('选择自动推进步数后调用 autoRun 带所选步数', async () => {
    mockLiterature.nextStep.mockResolvedValue(
      makeStep({
        step_id: 'search',
        kind: 'llm_step',
        stage: 'search',
        title: '检索文献',
      }),
    );
    mockLiterature.autoRun.mockResolvedValue({
      steps: [{ stage: 'search', kind: 'llm', code: 'ok', ok: true }],
      stopped_reason: 'max_steps',
      next: makeStep({ stage: 'evidence', kind: 'llm_step', title: '抽取证据' }),
    });
    await openFirstRun();

    fireEvent.change(screen.getByLabelText('自动推进步数'), { target: { value: '4' } });
    fireEvent.click(await screen.findByRole('button', { name: '自动执行' }));

    await waitFor(() => expect(mockLiterature.autoRun).toHaveBeenCalledWith('/ws', RUN_ID, 4));
  });
});
