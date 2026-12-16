import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { describe, it, expect, vi, beforeEach } from 'vitest';

import type { ProjectSummary } from '../../../shared/api/projectApi';
import { I18nProvider } from '../../../shared/lib/i18n';
import { useStore } from '../../../shared/lib/store';

import {
  SidebarProjectList,
  formatSidebarProjectListAuditJson,
  formatSidebarProjectListAuditSnapshot,
} from './SidebarProjectList';

// jsdom 不实现 ResizeObserver，但 @headlessui Dialog 内部使用它
if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
}

const listMock = vi.fn();
const listTemplatesMock = vi.fn().mockResolvedValue([]);
const registerMock = vi.fn();
const removeMock = vi.fn();
const openMock = vi.fn();
const createSessionMock = vi.fn();
const listSessionsMock = vi.fn();
const deleteSessionMock = vi.fn();
const updateMock = vi.fn();
const listMaterialsMock = vi.fn();
const addMaterialMock = vi.fn();
const removeMaterialMock = vi.fn();
const saveAnswerAsMaterialMock = vi.fn();
const updateMaterialMock = vi.fn();

vi.mock('../../../shared/api/projectApi', () => ({
  projectApi: {
    list: (...args: unknown[]) => listMock(...args),
    listPage: async (...args: unknown[]) => {
      const projects = await listMock(...args);
      return { projects, total: projects.length, hasMore: false };
    },
    listTemplates: (...args: unknown[]) => listTemplatesMock(...args),
    register: (...args: unknown[]) => registerMock(...args),
    remove: (...args: unknown[]) => removeMock(...args),
    open: (...args: unknown[]) => openMock(...args),
    createSession: (...args: unknown[]) => createSessionMock(...args),
    listSessions: (...args: unknown[]) => listSessionsMock(...args),
    update: (...args: unknown[]) => updateMock(...args),
    listMaterials: (...args: unknown[]) => listMaterialsMock(...args),
    addMaterial: (...args: unknown[]) => addMaterialMock(...args),
    removeMaterial: (...args: unknown[]) => removeMaterialMock(...args),
    saveAnswerAsMaterial: (...args: unknown[]) => saveAnswerAsMaterialMock(...args),
    updateMaterial: (...args: unknown[]) => updateMaterialMock(...args),
    listConstraints: () => Promise.resolve([]),
    listMilestones: () => Promise.resolve([]),
  },
}));

vi.mock('../../../shared/api/sessionApi', () => ({
  sessionApi: {
    delete: (...args: unknown[]) => deleteSessionMock(...args),
  },
}));

const projects: ProjectSummary[] = [
  {
    id: 'p1',
    path: 'C:\\work\\demo',
    name: 'demo',
    createdAt: 1,
    lastOpenedAt: 10,
    allowedPaths: [],
    sessionCount: 2,
    lastSessionId: 's1',
    description: 'desc-p1',
    instructions: 'instr-p1',
  },
  {
    id: 'p2',
    path: 'C:\\work\\empty',
    name: 'empty',
    createdAt: 2,
    lastOpenedAt: 5,
    allowedPaths: [],
    sessionCount: 0,
    lastSessionId: null,
  },
];

const session = {
  id: 's-new',
  title: 'demo',
  created_at: 1,
  updated_at: 1,
  last_message_at: null,
  message_count: 0,
  is_pinned: false,
};

function LocationProbe() {
  const location = useLocation();
  return <span data-testid="location">{location.pathname}</span>;
}

const renderWithI18n = (ui: React.ReactNode) => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <I18nProvider>
          {ui}
          <LocationProbe />
        </I18nProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
};

const baseProps = {
  collapsed: false,
  onToggleCollapsed: () => {},
  onOpenSession: vi.fn(),
};

describe('SidebarProjectList', () => {
  beforeEach(() => {
    [
      listMock,
      registerMock,
      removeMock,
      openMock,
      createSessionMock,
      listSessionsMock,
      deleteSessionMock,
      updateMock,
      listMaterialsMock,
      addMaterialMock,
      removeMaterialMock,
      saveAnswerAsMaterialMock,
      updateMaterialMock,
    ].forEach((m) => m.mockReset());
    listMock.mockResolvedValue([]);
    listMaterialsMock.mockResolvedValue([]);
  });

  it('renders section label and empty state', async () => {
    renderWithI18n(<SidebarProjectList {...baseProps} />);
    expect(screen.getByText('项目')).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId('project-empty')).toBeInTheDocument();
    });
  });

  it('lists registered projects with name, path and session count', async () => {
    listMock.mockResolvedValue(projects);
    renderWithI18n(<SidebarProjectList {...baseProps} />);
    await waitFor(() => {
      expect(screen.getAllByTestId('project-row')).toHaveLength(2);
    });
    expect(screen.getByText('demo')).toBeInTheDocument();
    expect(screen.getByText('C:\\work\\demo')).toBeInTheDocument();
    // sessionCount=2 的项目显示计数徽标；0 不显示
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(screen.queryByText('0')).not.toBeInTheDocument();
  });

  it('clicking a project row opens its workbench', async () => {
    listMock.mockResolvedValue(projects);
    const onOpenSession = vi.fn();
    renderWithI18n(<SidebarProjectList {...baseProps} onOpenSession={onOpenSession} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    fireEvent.click(screen.getAllByTestId('project-row')[0]);

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/projects/governance/p1');
      expect(openMock).not.toHaveBeenCalled();
      expect(onOpenSession).not.toHaveBeenCalled();
    });
  });

  it('hover "+" creates a new bound session in the project', async () => {
    listMock.mockResolvedValue(projects);
    createSessionMock.mockResolvedValue({ project: projects[0], session });
    renderWithI18n(<SidebarProjectList {...baseProps} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    fireEvent.click(screen.getAllByTestId('project-new-chat')[0]);

    await waitFor(() => {
      expect(createSessionMock).toHaveBeenCalledWith('p1');
      expect(baseProps.onOpenSession).toHaveBeenCalledWith('s-new');
    });
  });

  it('TwoStepDelete: second click opens the delete confirmation dialog', async () => {
    listMock.mockResolvedValue(projects);
    removeMock.mockResolvedValue(true);
    renderWithI18n(<SidebarProjectList {...baseProps} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    const removeBtn = screen.getAllByTestId('project-remove')[0];
    fireEvent.click(removeBtn); // 进入 armed
    expect(removeMock).not.toHaveBeenCalled();
    fireEvent.click(removeBtn); // 确认移除
    fireEvent.click(await screen.findByTestId('delete-project-confirm'));
    await waitFor(() => {
      expect(removeMock).toHaveBeenCalledWith('p1');
    });
  });

  it('add button picks a directory via IPC then registers and opens it', async () => {
    const selectDirectory = vi.fn().mockResolvedValue('C:\\work\\picked');
    (window as unknown as { electronAPI: unknown }).electronAPI = { selectDirectory };
    try {
      registerMock.mockResolvedValue(projects[0]);
      openMock.mockResolvedValue({ project: projects[0], session, created: true });
      renderWithI18n(<SidebarProjectList {...baseProps} />);

      await waitFor(() => screen.getByTestId('project-add-button'));
      fireEvent.click(screen.getByTestId('project-add-button'));

      // Modal opens — click "选择目录" button inside the dialog
      await waitFor(() => screen.getByText('选择目录'));
      fireEvent.click(screen.getByText('选择目录'));

      await waitFor(() => {
        expect(selectDirectory).toHaveBeenCalledWith({ intent: 'open' });
      });

      // After path is set, the footer "添加" button becomes enabled — click it
      const confirmButton = await waitFor<HTMLButtonElement>(() => {
        const btn = screen.getByText('添加') as HTMLButtonElement;
        expect(btn).not.toBeDisabled();
        return btn;
      });
      fireEvent.click(confirmButton);

      await waitFor(() => {
        expect(registerMock).toHaveBeenCalledWith('C:\\work\\picked', undefined);
        expect(openMock).toHaveBeenCalledWith('p1');
        expect(baseProps.onOpenSession).toHaveBeenCalledWith('s-new');
      });
    } finally {
      delete (window as unknown as { electronAPI?: unknown }).electronAPI;
    }
  });

  it('marks a project as missing when open returns 410', async () => {
    listMock.mockResolvedValue(projects);
    createSessionMock.mockRejectedValue(Object.assign(new Error('gone'), { status_code: 410 }));
    renderWithI18n(<SidebarProjectList {...baseProps} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    fireEvent.click(screen.getAllByTestId('project-new-chat')[0]);

    await waitFor(() => {
      expect(screen.getByTestId('project-missing-badge')).toBeInTheDocument();
    });
  });

  // ===== P2: 行展开会话子列表 =====

  it('P2: 展开 chevron 懒加载会话子列表，子行点击切换会话', async () => {
    listMock.mockResolvedValue(projects);
    listSessionsMock.mockResolvedValue([
      { ...session, id: 's1', title: 'first session', updated_at: Date.now() },
      { ...session, id: 's2', title: 'second session', updated_at: Date.now() },
    ]);
    const onOpenSession = vi.fn();
    renderWithI18n(<SidebarProjectList {...baseProps} onOpenSession={onOpenSession} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    expect(screen.queryByTestId('project-session-row')).not.toBeInTheDocument();

    // 展开第一个项目
    fireEvent.click(screen.getAllByTestId('project-expand')[0]);
    await waitFor(() => {
      expect(listSessionsMock).toHaveBeenCalledWith('p1');
      expect(screen.getAllByTestId('project-session-row')).toHaveLength(2);
    });
    expect(screen.getByText('first session')).toBeInTheDocument();

    // 子行点击 → onOpenSession（不触发行点击的 open）
    fireEvent.click(screen.getAllByTestId('project-session-row')[0]);
    await waitFor(() => {
      expect(onOpenSession).toHaveBeenCalledWith('s1');
    });
    expect(openMock).not.toHaveBeenCalled();
  });

  it('P2: 展开无会话的项目显示空态提示', async () => {
    listMock.mockResolvedValue(projects);
    listSessionsMock.mockResolvedValue([]);
    renderWithI18n(<SidebarProjectList {...baseProps} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    fireEvent.click(screen.getAllByTestId('project-expand')[1]); // empty 项目

    await waitFor(() => {
      expect(screen.getByTestId('project-sessions-empty')).toBeInTheDocument();
    });
  });

  it('P2: 再次点击 chevron 收起子列表', async () => {
    listMock.mockResolvedValue(projects);
    listSessionsMock.mockResolvedValue([{ ...session, id: 's1', title: 'first session' }]);
    renderWithI18n(<SidebarProjectList {...baseProps} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    fireEvent.click(screen.getAllByTestId('project-expand')[0]);
    await waitFor(() => {
      expect(screen.getAllByTestId('project-session-row').length).toBe(1);
    });

    fireEvent.click(screen.getAllByTestId('project-expand')[0]);
    await waitFor(() => {
      expect(screen.queryByTestId('project-session-row')).not.toBeInTheDocument();
    });
    // 收起再展开不重复拉取（缓存命中）
    fireEvent.click(screen.getAllByTestId('project-expand')[0]);
    await waitFor(() => {
      expect(screen.getAllByTestId('project-session-row').length).toBe(1);
    });
    expect(listSessionsMock).toHaveBeenCalledTimes(1);
  });

  // ===== P4: 子行会话删除 + 会话数量联动刷新 =====

  it('P4: 子行删除两步确认后调用 sessionApi.delete 并刷新清单/子列表', async () => {
    listMock.mockResolvedValue(projects);
    listSessionsMock.mockResolvedValue([{ ...session, id: 's1', title: 'first session' }]);
    deleteSessionMock.mockResolvedValue(undefined);
    renderWithI18n(<SidebarProjectList {...baseProps} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    fireEvent.click(screen.getAllByTestId('project-expand')[0]);
    await waitFor(() => screen.getAllByTestId('project-session-row'));

    const callsBefore = listMock.mock.calls.length;
    const delBtn = screen.getAllByTestId('project-session-delete')[0];
    fireEvent.click(delBtn); // armed
    expect(deleteSessionMock).not.toHaveBeenCalled();
    fireEvent.click(delBtn); // 确认
    await waitFor(() => {
      expect(deleteSessionMock).toHaveBeenCalledWith('s1');
      // 删除联动刷新项目清单（计数）与子列表
      expect(listMock.mock.calls.length).toBeGreaterThan(callsBefore);
      expect(listSessionsMock).toHaveBeenCalledTimes(2);
    });
  });

  it('P4: 子行删除失败时保留子列表并提示', async () => {
    listMock.mockResolvedValue(projects);
    listSessionsMock.mockResolvedValue([{ ...session, id: 's1', title: 'first session' }]);
    deleteSessionMock.mockRejectedValue(new Error('backend offline'));
    renderWithI18n(<SidebarProjectList {...baseProps} />);

    await waitFor(() => screen.getAllByTestId('project-row'));
    fireEvent.click(screen.getAllByTestId('project-expand')[0]);
    await waitFor(() => screen.getAllByTestId('project-session-row'));

    const delBtn = screen.getAllByTestId('project-session-delete')[0];
    fireEvent.click(delBtn);
    fireEvent.click(delBtn);
    await waitFor(() => {
      expect(deleteSessionMock).toHaveBeenCalledWith('s1');
    });
    // 失败不收起子列表
    expect(screen.getAllByTestId('project-session-row').length).toBe(1);
  });

  it('P4: store 会话数量变化触发项目清单防抖刷新', async () => {
    vi.useFakeTimers();
    try {
      listMock.mockResolvedValue([]);
      renderWithI18n(<SidebarProjectList {...baseProps} />);
      await vi.advanceTimersByTimeAsync(0);
      const initialCalls = listMock.mock.calls.length;
      expect(initialCalls).toBeGreaterThan(0);

      useStore.setState({ sessions: [{ ...session, id: 'sx', title: 'x' }] });
      await vi.advanceTimersByTimeAsync(500);

      expect(listMock.mock.calls.length).toBeGreaterThan(initialCalls);
    } finally {
      vi.useRealTimers();
    }
  });

  // ===== P5: 区块局部拖拽登记 =====

  it('P5: 拖入带 path 的文件 → 批量登记并刷新清单', async () => {
    listMock.mockResolvedValue([]);
    renderWithI18n(<SidebarProjectList {...baseProps} />);
    await waitFor(() => screen.getByTestId('project-drop-zone'));

    const callsBefore = listMock.mock.calls.length;
    fireEvent.drop(screen.getByTestId('project-drop-zone'), {
      dataTransfer: {
        files: [{ path: 'C:\\work\\a' }, { path: 'C:\\work\\b' }],
      } as unknown as DataTransfer,
    });

    await waitFor(() => {
      expect(registerMock).toHaveBeenCalledTimes(2);
      expect(registerMock).toHaveBeenCalledWith('C:\\work\\a');
      expect(listMock.mock.calls.length).toBeGreaterThan(callsBefore);
    });
  });

  it('P5: 拖入无 path 的文件（浏览器语义）静默忽略', async () => {
    listMock.mockResolvedValue([]);
    renderWithI18n(<SidebarProjectList {...baseProps} />);
    await waitFor(() => screen.getByTestId('project-drop-zone'));

    const callsBefore = registerMock.mock.calls.length;
    fireEvent.drop(screen.getByTestId('project-drop-zone'), {
      dataTransfer: { files: [{ name: 'x.txt' }] } as unknown as DataTransfer,
    });

    // 异步 handler 有机会执行后仍不应调用 register
    await new Promise((r) => setTimeout(r, 50));
    expect(registerMock.mock.calls.length).toBe(callsBefore);
  });

  it('P5: dragOver 显示提示、dragLeave 复位', async () => {
    listMock.mockResolvedValue([]);
    renderWithI18n(<SidebarProjectList {...baseProps} />);
    const zone = screen.getByTestId('project-drop-zone');

    expect(screen.queryByTestId('project-drop-hint')).not.toBeInTheDocument();
    fireEvent.dragOver(zone, { dataTransfer: { files: [] } });
    expect(screen.getByTestId('project-drop-hint')).toBeInTheDocument();

    fireEvent.dragLeave(zone, { dataTransfer: { files: [] } });
    expect(screen.queryByTestId('project-drop-hint')).not.toBeInTheDocument();
  });

  it('P5: register 失败（非目录）时逐条提示且不刷新清单', async () => {
    listMock.mockResolvedValue([]);
    registerMock.mockRejectedValue(
      new Error('Backend POST /api/v1/projects → 400: invalid_workspace_path'),
    );
    renderWithI18n(<SidebarProjectList {...baseProps} />);
    await waitFor(() => screen.getByTestId('project-drop-zone'));

    const callsBefore = listMock.mock.calls.length;
    fireEvent.drop(screen.getByTestId('project-drop-zone'), {
      dataTransfer: { files: [{ path: 'C:\\not-a-dir' }] } as unknown as DataTransfer,
    });

    await waitFor(() => {
      expect(registerMock).toHaveBeenCalledWith('C:\\not-a-dir');
    });
    // 全部失败：清单不刷新
    await new Promise((r) => setTimeout(r, 50));
    expect(listMock.mock.calls.length).toBe(callsBefore);
  });

  it('renders localized project stage pill on project row when projectStage is set', async () => {
    listMock.mockResolvedValue([
      {
        ...projects[0],
        projectType: 'business',
        projectStage: 'initiation',
      },
    ]);
    renderWithI18n(<SidebarProjectList {...baseProps} />);
    const stageBadge = await screen.findByTestId('project-row-stage-badge');
    expect(stageBadge).toHaveTextContent('立卷归集');
  });

  it('formats audit snapshot and JSON and supports copy controls (Phase P101)', async () => {
    expect(
      formatSidebarProjectListAuditSnapshot({
        projectsCount: 3,
        expandedCount: 1,
        missingCount: 0,
        collapsed: false,
        dropActive: true,
      }),
    ).toBe('sidebarProjectList|projects=3|expanded=1|missing=0|collapsed=0|drop=1');
    expect(formatSidebarProjectListAuditSnapshot({})).toBe(
      'sidebarProjectList|projects=0|expanded=0|missing=0|collapsed=0|drop=0',
    );
    expect(
      JSON.parse(
        formatSidebarProjectListAuditJson({
          projectsCount: 2,
          expandedCount: 1,
          missingCount: 1,
          collapsed: true,
          dropActive: false,
        }),
      ),
    ).toEqual({
      projectsCount: 2,
      expandedCount: 1,
      missingCount: 1,
      collapsed: true,
      dropActive: false,
    });

    renderWithI18n(<SidebarProjectList {...baseProps} />);
    await waitFor(() => expect(screen.getByTestId('project-empty')).toBeInTheDocument());
    const snapBtn = screen.getByTestId('sidebar-project-list-copy-snapshot');
    const jsonBtn = screen.getByTestId('sidebar-project-list-copy-json');
    fireEvent.click(snapBtn);
    expect(snapBtn).toHaveTextContent('已复制快照');
    fireEvent.click(jsonBtn);
    expect(jsonBtn).toHaveTextContent('已复制JSON');
  });
});
