/**
 * ResearchWorkspace 测试：ProjectPicker（项目列表选择 / 空态新建 / 手动输入降级）
 * 与 `/research?project=<id>` 深链自动打开；回归：不得使用 window.prompt。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi, type ProjectSummary } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { I18nProvider } from '../../../shared/lib/i18n';
import { ResearchWorkspace } from '../ResearchWorkspace';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { PipelineStateView } from '../types';

// jsdom 无 ResizeObserver；AddProjectDialog 的 Modal 依赖它
if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
}

vi.mock('../../../shared/api/projectApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/projectApi')>();
  return {
    ...actual,
    projectApi: {
      ...actual.projectApi,
      list: vi.fn(),
      register: vi.fn(),
      listTemplates: vi.fn(),
    },
  };
});

vi.mock('../../../shared/api/researchPipelineApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/researchPipelineApi')>();
  return {
    ...actual,
    researchPipelineApi: {
      ...actual.researchPipelineApi,
      get: vi.fn(),
      init: vi.fn(),
      jump: vi.fn(),
      complete: vi.fn(),
      entrySuggestion: vi.fn(),
    },
  };
});

vi.mock('../SourcePanel', () => ({ SourcePanel: () => <div data-testid="source-panel" /> }));
vi.mock('../components/PassportPanel', () => ({ PassportPanel: () => null }));
vi.mock('../components/PipelineProgress', () => ({ PipelineProgress: () => null }));
vi.mock('../stages/StageView', () => ({
  StageView: () => <div data-testid="stage-view" />,
}));

function makeState(overrides: Partial<PipelineStateView> = {}): PipelineStateView {
  return {
    project_id: 'p-1',
    current_stage: 'writing',
    status: 'active',
    revision_round: 0,
    checkpoints: [],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    next_stage_hint: null,
    ...overrides,
  };
}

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

describe('ResearchWorkspace ProjectPicker', () => {
  const originalOpenProject = useResearchWorkspaceStore.getState().openProject;
  const originalResetPipeline = useResearchWorkspaceStore.getState().resetPipeline;
  const originalReopenStage = useResearchWorkspaceStore.getState().reopenStage;
  let openProjectSpy: ReturnType<typeof vi.fn>;
  let resetPipelineSpy: ReturnType<typeof vi.fn>;
  let reopenStageSpy: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.clearAllMocks();
    openProjectSpy = vi.fn();
    resetPipelineSpy = vi.fn();
    reopenStageSpy = vi.fn();
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      viewingStage: null,
      loading: false,
      error: null,
      openProject: openProjectSpy as unknown as typeof originalOpenProject,
      resetPipeline: resetPipelineSpy as unknown as typeof originalResetPipeline,
      reopenStage: reopenStageSpy as unknown as typeof originalReopenStage,
    });
    vi.mocked(projectApi.listTemplates).mockResolvedValue([]);
  });

  afterEach(() => {
    useResearchWorkspaceStore.setState({
      openProject: originalOpenProject,
      resetPipeline: originalResetPipeline,
      reopenStage: originalReopenStage,
    });
    vi.restoreAllMocks();
    delete (window as unknown as { electronAPI?: unknown }).electronAPI;
  });

  function renderWorkspace(url = '/research') {
    return render(
      <I18nProvider>
        <MemoryRouter initialEntries={[url]}>
          <ResearchWorkspace />
        </MemoryRouter>
      </I18nProvider>,
    );
  }

  it('加载项目列表，点击已初始化项目行调用 openProject，并标记科研类型', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([
      makeProject(),
      makeProject({
        id: 'p-2',
        name: '科研课题',
        path: '/ws/research',
        projectType: 'research',
      }),
    ]);
    vi.mocked(researchPipelineApi.get).mockResolvedValue(makeState());
    const promptSpy = vi.spyOn(window, 'prompt');

    renderWorkspace();

    expect(await screen.findByText('论文项目')).toBeInTheDocument();
    expect(screen.getByText('/ws/paper')).toBeInTheDocument();
    expect(screen.getByText('科研')).toBeInTheDocument();

    fireEvent.click(screen.getByText('科研课题'));
    await waitFor(() => expect(openProjectSpy).toHaveBeenCalledWith('p-2'));
    expect(promptSpy).not.toHaveBeenCalled();
  });

  it('未初始化项目弹出起始阶段选择，并按所选阶段打开', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([
      makeProject({ id: 'p-2', name: '科研课题', path: '/ws/research' }),
    ]);
    vi.mocked(researchPipelineApi.get).mockRejectedValue(new Error('404'));

    renderWorkspace();
    fireEvent.click(await screen.findByText('科研课题'));

    expect(await screen.findByText('选择起始阶段')).toBeInTheDocument();
    expect(openProjectSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText('模拟审稿'));
    fireEvent.click(screen.getByText('开始'));

    expect(openProjectSpy).toHaveBeenCalledWith('p-2', 'review');
    expect(screen.queryByText('选择起始阶段')).toBeNull();
  });

  it('起始阶段选择可取消', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([
      makeProject({ id: 'p-2', name: '科研课题', path: '/ws/research' }),
    ]);
    vi.mocked(researchPipelineApi.get).mockRejectedValue(new Error('404'));

    renderWorkspace();
    fireEvent.click(await screen.findByText('科研课题'));
    await screen.findByText('选择起始阶段');
    fireEvent.click(screen.getByText('取消'));

    expect(screen.queryByText('选择起始阶段')).toBeNull();
    expect(openProjectSpy).not.toHaveBeenCalled();
  });

  it('搜索框按名称/路径过滤项目', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([
      makeProject(),
      makeProject({ id: 'p-2', name: '代码项目', path: '/ws/code' }),
    ]);
    renderWorkspace();

    await screen.findByText('论文项目');
    fireEvent.change(screen.getByPlaceholderText('搜索项目...'), {
      target: { value: 'code' },
    });

    expect(screen.queryByText('论文项目')).toBeNull();
    expect(screen.getByText('代码项目')).toBeInTheDocument();
  });

  it('空项目列表显示新建引导', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    renderWorkspace();

    expect(await screen.findByText(/还没有项目/)).toBeInTheDocument();
    expect(screen.getByText('新建项目')).toBeInTheDocument();
  });

  it('列表加载失败显示错误但仍可新建项目', async () => {
    vi.mocked(projectApi.list).mockRejectedValue(new Error('列表加载失败'));
    renderWorkspace();

    expect(await screen.findByText('列表加载失败')).toBeInTheDocument();
    expect(screen.getByText('新建项目')).toBeInTheDocument();
  });

  it('高级：手动输入项目 ID（去空白，空值禁用）', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    renderWorkspace();

    await screen.findByText(/还没有项目/);
    fireEvent.click(screen.getByText('高级：手动输入项目 ID'));

    const input = screen.getByPlaceholderText('输入项目 ID（UUID）');
    expect(screen.getByText('打开项目')).toBeDisabled();

    fireEvent.change(input, { target: { value: '  abc-123  ' } });
    expect(screen.getByText('打开项目')).not.toBeDisabled();
    fireEvent.click(screen.getByText('打开项目'));

    expect(openProjectSpy).toHaveBeenCalledWith('abc-123');
  });

  it('新建项目：选择目录 → 登记 → 打开新项目', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    vi.mocked(projectApi.register).mockResolvedValue(
      makeProject({ id: 'p-new', name: 'new-proj', path: '/tmp/new-proj' }),
    );
    const selectDirectory = vi.fn().mockResolvedValue('/tmp/new-proj');
    (window as unknown as { electronAPI: unknown }).electronAPI = { selectDirectory };

    renderWorkspace();
    await screen.findByText(/还没有项目/);
    fireEvent.click(screen.getByText('新建项目'));

    fireEvent.click(await screen.findByText('选择目录'));
    await waitFor(() => expect(screen.getByText('/tmp/new-proj')).toBeInTheDocument());

    fireEvent.click(screen.getByText('添加'));
    await waitFor(() =>
      expect(projectApi.register).toHaveBeenCalledWith('/tmp/new-proj', undefined),
    );
    await waitFor(() => expect(openProjectSpy).toHaveBeenCalledWith('p-new'));
  });

  it('深链 ?project=<id> 直接打开项目', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    renderWorkspace('/research?project=deep-1');

    await waitFor(() => expect(openProjectSpy).toHaveBeenCalledWith('deep-1', undefined));
    expect(openProjectSpy).toHaveBeenCalledTimes(1);
    // 等待项目列表加载导致的异步 setState 落定，避免 act 警告
    expect(await screen.findByText(/还没有项目/)).toBeInTheDocument();
  });

  it('深链 ?project=<id>&stage=<stage> 按指定阶段打开', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    renderWorkspace('/research?project=deep-2&stage=pre_integrity');

    await waitFor(() => expect(openProjectSpy).toHaveBeenCalledWith('deep-2', 'pre_integrity'));
    expect(openProjectSpy).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/还没有项目/)).toBeInTheDocument();
  });

  it('深链 stage 参数非法时回落默认', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    renderWorkspace('/research?project=deep-3&stage=nope');

    await waitFor(() => expect(openProjectSpy).toHaveBeenCalledWith('deep-3', undefined));
    expect(await screen.findByText(/还没有项目/)).toBeInTheDocument();
  });

  it('深链 ?tool=review 渲染单环节工具页且不自动打开项目', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    renderWorkspace('/research?tool=review&project=deep-4');

    expect(await screen.findByText('单环节工具')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '模拟审稿' })).toBeInTheDocument();
    expect(openProjectSpy).not.toHaveBeenCalled();
  });

  it('ProjectPicker 提供单环节工具入口按钮', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    renderWorkspace('/research');

    await screen.findByText(/还没有项目/);
    fireEvent.click(screen.getByRole('button', { name: '只审稿' }));
    expect(await screen.findByText('单环节工具')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '模拟审稿' })).toBeInTheDocument();
  });

  it('工作区工具栏「单环节工具」带当前项目进入单环节页', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([makeProject()]);
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p-1',
      pipelineState: makeState({ current_stage: 'review' }),
      viewingStage: null,
      loading: false,
      error: null,
    });
    renderWorkspace('/research');

    fireEvent.click(screen.getByRole('button', { name: '单环节工具' }));
    expect(await screen.findByText('无需初始化流水线，单独运行某一环节')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '模拟审稿' })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole('option', { name: '论文项目' })).toBeInTheDocument(),
    );
    expect(screen.getByLabelText(/文献池项目/)).toHaveValue('p-1');
  });

  it('返回对话 导航到 /chat', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    render(
      <I18nProvider>
        <MemoryRouter initialEntries={['/research']}>
          <Routes>
            <Route path="/research" element={<ResearchWorkspace />} />
            <Route path="/chat" element={<div>chat-page</div>} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );

    await screen.findByText(/还没有项目/);
    fireEvent.click(screen.getByText('返回对话'));
    expect(screen.getByText('chat-page')).toBeInTheDocument();
  });

  it('重新开始：选择起始阶段后调用 resetPipeline', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p-1',
      pipelineState: makeState({ current_stage: 'review' }),
      viewingStage: null,
      loading: false,
      error: null,
    });
    renderWorkspace();

    fireEvent.click(screen.getByText('重新开始'));
    expect(await screen.findByText('重新开始流水线')).toBeInTheDocument();
    fireEvent.click(screen.getByText('论文写作'));
    fireEvent.click(screen.getAllByText('重新开始').at(-1)!);

    expect(resetPipelineSpy).toHaveBeenCalledWith('writing');
  });

  it('回看历史阶段显示横幅，两步确认后调用 reopenStage', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p-1',
      pipelineState: makeState({ current_stage: 'review' }),
      viewingStage: 'writing',
      loading: false,
      error: null,
    });
    renderWorkspace();

    expect(await screen.findByText(/正在回看「论文写作」阶段/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('回到该阶段重做'));
    expect(reopenStageSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('确认重做该阶段'));
    expect(reopenStageSpy).toHaveBeenCalledWith('writing');
  });

  it('回看横幅可回到当前阶段', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([]);
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p-1',
      pipelineState: makeState({ current_stage: 'review' }),
      viewingStage: 'writing',
      loading: false,
      error: null,
    });
    renderWorkspace();

    await screen.findByText(/正在回看/);
    fireEvent.click(screen.getByText('回到当前阶段'));
    expect(useResearchWorkspaceStore.getState().viewingStage).toBeNull();
    expect(screen.queryByText(/正在回看/)).toBeNull();
  });
});

describe('ResearchWorkspace 向前跳转 / 阶段性收尾 / 入口建议', () => {
  const originalJumpStage = useResearchWorkspaceStore.getState().jumpStage;
  const originalCompletePipeline = useResearchWorkspaceStore.getState().completePipeline;
  const originalReopenStage = useResearchWorkspaceStore.getState().reopenStage;

  function renderWorkspace(url = '/research') {
    return render(
      <I18nProvider>
        <MemoryRouter initialEntries={[url]}>
          <ResearchWorkspace />
        </MemoryRouter>
      </I18nProvider>,
    );
  }

  afterEach(() => {
    useResearchWorkspaceStore.setState({
      jumpStage: originalJumpStage,
      completePipeline: originalCompletePipeline,
      reopenStage: originalReopenStage,
    });
  });

  it('点击未来阶段出现跳转确认横幅，确认后调用 jumpStage', async () => {
    const jumpSpy = vi.fn().mockResolvedValue(undefined);
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p1',
      pipelineState: makeState({ current_stage: 'ideation' }),
      viewingStage: null,
      loading: false,
      error: null,
      jumpStage: jumpSpy as unknown as typeof originalJumpStage,
    });
    renderWorkspace();

    fireEvent.click(screen.getByTitle('跳转到「写作」'));
    expect(screen.getByText(/跳转到「论文写作」/)).toBeInTheDocument();
    expect(screen.getByText(/将跳过 文献调研、研究规划/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('确认跳转'));
    await waitFor(() => expect(jumpSpy).toHaveBeenCalledWith('writing'));
  });

  it('跨强制阶段时提示钳制落点', () => {
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p1',
      pipelineState: makeState({ current_stage: 'ideation' }),
      viewingStage: null,
      loading: false,
      error: null,
      jumpStage: vi.fn() as unknown as typeof originalJumpStage,
    });
    renderWorkspace();

    fireEvent.click(screen.getByTitle('跳转到「修订」'));
    expect(screen.getByText(/强制阶段「完整性自检」不可跳过/)).toBeInTheDocument();
  });

  it('到此为止两步确认后调用 completePipeline', async () => {
    const completeSpy = vi.fn().mockResolvedValue(undefined);
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p1',
      pipelineState: makeState({ current_stage: 'planning' }),
      viewingStage: null,
      loading: false,
      error: null,
      completePipeline: completeSpy as unknown as typeof originalCompletePipeline,
    });
    renderWorkspace();

    fireEvent.click(screen.getByText('到此为止'));
    fireEvent.click(screen.getByText('确认到此为止'));
    await waitFor(() => expect(completeSpy).toHaveBeenCalled());
  });

  it('completed 状态展示已结束横幅，可重新打开当前阶段', async () => {
    const reopenSpy = vi.fn().mockResolvedValue(undefined);
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p1',
      pipelineState: makeState({ current_stage: 'planning', status: 'completed' }),
      viewingStage: null,
      loading: false,
      error: null,
      reopenStage: reopenSpy as unknown as typeof originalReopenStage,
    });
    renderWorkspace();

    expect(screen.getByText(/本次流程已结束/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('重新打开当前阶段'));
    await waitFor(() => expect(reopenSpy).toHaveBeenCalledWith('planning'));
  });

  it('未初始化项目打开选择弹层时展示入口建议（推荐阶段/素材/缺口）', async () => {
    vi.mocked(projectApi.list).mockResolvedValue([
      makeProject({ id: 'p-2', name: '科研课题', path: '/ws/research' }),
    ]);
    vi.mocked(researchPipelineApi.get).mockRejectedValue(new Error('404'));
    vi.mocked(researchPipelineApi.entrySuggestion).mockResolvedValue({
      project_id: 'p-2',
      initialized: false,
      recommended_stage: 'pre_integrity',
      materials: [{ kind: 'draft', label: '已有论文稿', detail: '写作会话已汇编或已登记稿件产物' }],
      gaps: [
        {
          code: 'missing_literature_pool',
          message: '未检测到文献池（护照）——写作引用接地可能缺失，可回填文献调研',
          backfill_stage: 'literature',
        },
      ],
    });
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      viewingStage: null,
      loading: false,
      error: null,
    });

    renderWorkspace();
    fireEvent.click(await screen.findByText('科研课题'));

    expect(
      await screen.findByText(/检测到 1 项素材，建议从「完整性自检」进入/),
    ).toBeInTheDocument();
    expect(screen.getByText(/已有论文稿——写作会话已汇编/)).toBeInTheDocument();
    expect(screen.getByText(/⚠ 未检测到文献池/)).toBeInTheDocument();
    expect(screen.getByText('建议')).toBeInTheDocument();
  });
});

describe('ResearchWorkspace 强制阶段待确认时禁用前跳', () => {
  it('当前强制阶段 PENDING 时未来阶段不可点击', () => {
    useResearchWorkspaceStore.setState({
      activeProjectId: 'p1',
      pipelineState: makeState({
        current_stage: 'pre_integrity',
        checkpoints: [
          {
            id: 'cp-1',
            project_id: 'p-1',
            stage: 'pre_integrity',
            status: 'pending',
            created_at: '2026-12-04T00:00:00Z',
            confirmed_at: null,
            user_decision: null,
            revision_round: 0,
            note: null,
          },
        ],
      }),
      viewingStage: null,
      loading: false,
      error: null,
    });
    render(
      <I18nProvider>
        <MemoryRouter initialEntries={['/research']}>
          <ResearchWorkspace />
        </MemoryRouter>
      </I18nProvider>,
    );
    // 无「跳转到…」标题 → 未来阶段不可跳转
    expect(screen.queryByTitle(/跳转到/)).not.toBeInTheDocument();
    expect(screen.getByTitle('终检')).toBeDisabled();
  });
});
