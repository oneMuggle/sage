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
    },
  };
});

function makeState(): PipelineStateView {
  return {
    project_id: 'p-1',
    current_stage: 'writing',
    status: 'active',
    revision_round: 0,
    checkpoints: [],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    next_stage_hint: null,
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
  let openProjectSpy: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.clearAllMocks();
    openProjectSpy = vi.fn();
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      viewingStage: null,
      loading: false,
      error: null,
      openProject: openProjectSpy as unknown as typeof originalOpenProject,
    });
    vi.mocked(projectApi.listTemplates).mockResolvedValue([]);
  });

  afterEach(() => {
    useResearchWorkspaceStore.setState({ openProject: originalOpenProject });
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
});
