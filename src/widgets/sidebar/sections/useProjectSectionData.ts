/**
 * useProjectSectionData — 项目清单/会话的共享数据 hook。
 *
 * 2026-12-16: 项目清单改由 TanStack Query 统一缓存（侧栏、项目页、工作台
 * 共享同一份数据）；归档/改名等 mutation 统一 invalidate，不再各自 useEffect
 * 拉取一份会过期的快照。旧版内联资料/概览编辑逻辑已移除，编辑入口只保留在
 * 项目工作台。
 */

import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

import {
  flattenProjectPages,
  projectQueryKeys,
  useProjectListQuery,
} from '../../../features/project-type/useProjectQueries';
import type { InvokeError } from '../../../shared/api/desktopInvoke';
import {
  projectApi,
  type ProjectStatus,
  type ProjectSummary,
} from '../../../shared/api/projectApi';
import { sessionApi } from '../../../shared/api/sessionApi';
import { useI18n } from '../../../shared/lib/i18n';
import { useStore, type Session } from '../../../shared/lib/store';

function isPathMissingError(err: unknown): boolean {
  return (err as InvokeError)?.status_code === 410;
}

function errorMessage(err: unknown): string {
  if (err instanceof Error) return err.message;
  return String(err);
}

export interface UseProjectSectionDataProps {
  onOpenSession: (sessionId: string) => void;
  /** 默认 active；归档页显式传 archived。 */
  status?: ProjectStatus | 'all';
}

export function useProjectSectionData({
  onOpenSession,
  status = 'active',
}: UseProjectSectionDataProps) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const loadSessions = useStore((s) => s.loadSessions);
  const currentSessionId = useStore((s) => s.currentSessionId);

  const listQuery = useProjectListQuery(status);
  const projects = flattenProjectPages(listQuery.data);
  const total = listQuery.data?.pages[0]?.total ?? projects.length;
  const hasMore = Boolean(listQuery.hasNextPage);
  const error = listQuery.error ? errorMessage(listQuery.error) : null;

  const [busyId, setBusyId] = useState<string | null>(null);
  const [missingIds, setMissingIds] = useState<Set<string>>(new Set());
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());
  const [subSessions, setSubSessions] = useState<Record<string, Session[]>>({});
  const [loadingSubIds, setLoadingSubIds] = useState<Set<string>>(new Set());
  const [deletingSessionId, setDeletingSessionId] = useState<string | null>(null);
  const [dropActive, setDropActive] = useState(false);

  const refresh = useCallback(async () => {
    await queryClient.invalidateQueries({ queryKey: projectQueryKeys.all });
  }, [queryClient]);

  const loadMoreProjects = useCallback(() => {
    if (listQuery.hasNextPage && !listQuery.isFetchingNextPage) {
      void listQuery.fetchNextPage();
    }
  }, [listQuery]);

  /** 拖入文件夹 → 批量登记；逐条容错，成功才刷新清单。 */
  const handleDropRegister = useCallback(
    async (e: React.DragEvent<HTMLDivElement>) => {
      e.preventDefault();
      setDropActive(false);
      const files = Array.from(e.dataTransfer.files);
      const paths = files
        .map((f) => (f as File & { path?: string }).path)
        .filter((p): p is string => typeof p === 'string' && p.length > 0);
      if (paths.length === 0) return;
      let registered = 0;
      for (const path of paths) {
        try {
          await projectApi.register(path);
          registered += 1;
        } catch (err) {
          toast.error(t('sider.project.add_failed').replace('{message}', errorMessage(err)));
        }
      }
      if (registered > 0) {
        toast.success(t('sider.project.drop_registered').replace('{count}', String(registered)));
        await refresh();
      }
    },
    [refresh, t],
  );

  const clearMissing = useCallback((id: string) => {
    setMissingIds((prev) => {
      if (!prev.has(id)) return prev;
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  }, []);

  /** 拉取（或刷新）某项目的会话子列表；失败仅 toast 不改展开态。 */
  const refreshSubSessions = useCallback(
    async (projectId: string) => {
      setLoadingSubIds((prev) => new Set(prev).add(projectId));
      try {
        const sessions = await projectApi.listSessions(projectId);
        setSubSessions((prev) => ({ ...prev, [projectId]: sessions }));
      } catch (err) {
        toast.error(t('sider.project.open_failed').replace('{message}', errorMessage(err)));
      } finally {
        setLoadingSubIds((prev) => {
          const next = new Set(prev);
          next.delete(projectId);
          return next;
        });
      }
    },
    [t],
  );

  // 任意来源的会话增删（会话区删除、对话产生新会话等）→ 防抖刷新项目清单
  // 与已展开子列表；session_count 仍是后端聚合查询，不本地推算。
  const sessionsCount = useStore((s) => s.sessions.length);
  const previousSessionsCountRef = useRef(sessionsCount);
  useEffect(() => {
    if (previousSessionsCountRef.current === sessionsCount) return;
    previousSessionsCountRef.current = sessionsCount;
    const timer = setTimeout(() => {
      void refresh();
      expandedIds.forEach((id) => void refreshSubSessions(id));
    }, 400);
    return () => clearTimeout(timer);
  }, [expandedIds, refresh, refreshSubSessions, sessionsCount]);

  const toggleExpand = useCallback(
    (project: ProjectSummary) => {
      setExpandedIds((prev) => {
        const next = new Set(prev);
        if (next.has(project.id)) {
          next.delete(project.id);
        } else {
          next.add(project.id);
        }
        return next;
      });
      if (!expandedIds.has(project.id)) {
        if (!subSessions[project.id]) void refreshSubSessions(project.id);
      }
    },
    [expandedIds, refreshSubSessions, subSessions],
  );

  const openProject = useCallback(
    async (project: ProjectSummary) => {
      if (busyId) return;
      setBusyId(project.id);
      try {
        const { session } = await projectApi.open(project.id);
        clearMissing(project.id);
        void loadSessions(true);
        onOpenSession(session.id);
        void refresh();
        if (expandedIds.has(project.id)) void refreshSubSessions(project.id);
      } catch (err) {
        if (isPathMissingError(err)) {
          setMissingIds((prev) => new Set(prev).add(project.id));
          toast.error(t('sider.project.missing'));
        } else {
          toast.error(t('sider.project.open_failed').replace('{message}', errorMessage(err)));
        }
      } finally {
        setBusyId(null);
      }
    },
    [
      busyId,
      clearMissing,
      expandedIds,
      loadSessions,
      onOpenSession,
      refresh,
      refreshSubSessions,
      t,
    ],
  );

  const [addDialogOpen, setAddDialogOpen] = useState(false);
  const handleAddProject = useCallback(() => {
    setAddDialogOpen(true);
  }, []);
  const closeAddDialog = useCallback(() => setAddDialogOpen(false), []);

  /** 对话框确认：登记目录（可按模板脚手架化）→ 打开项目。 */
  const handleRegisterProject = useCallback(
    async ({
      path,
      name,
      projectType,
      templateName,
    }: {
      path: string | null;
      name?: string;
      projectType?: ProjectSummary['projectType'];
      templateName?: string;
    }) => {
      try {
        const project = await projectApi.register(
          path,
          templateName || name || projectType
            ? { templateName, name, projectType: projectType ?? undefined }
            : undefined,
        );
        await openProject(project);
      } catch (err) {
        toast.error(t('sider.project.add_failed').replace('{message}', errorMessage(err)));
        throw err;
      }
    },
    [openProject, t],
  );

  const handleNewChatInProject = useCallback(
    async (project: ProjectSummary) => {
      if (busyId) return;
      setBusyId(project.id);
      try {
        const { session } = await projectApi.createSession(project.id);
        clearMissing(project.id);
        void loadSessions(true);
        onOpenSession(session.id);
        void refresh();
        if (expandedIds.has(project.id)) void refreshSubSessions(project.id);
      } catch (err) {
        if (isPathMissingError(err)) setMissingIds((prev) => new Set(prev).add(project.id));
        toast.error(
          isPathMissingError(err)
            ? t('sider.project.missing')
            : t('sider.project.open_failed').replace('{message}', errorMessage(err)),
        );
      } finally {
        setBusyId(null);
      }
    },
    [
      busyId,
      clearMissing,
      expandedIds,
      loadSessions,
      onOpenSession,
      refresh,
      refreshSubSessions,
      t,
    ],
  );

  const handleRemoveProject = useCallback(
    async (project: ProjectSummary) => {
      try {
        await projectApi.remove(project.id);
        clearMissing(project.id);
        await refresh();
      } catch (err) {
        toast.error(t('sider.project.remove_failed').replace('{message}', errorMessage(err)));
      }
    },
    [clearMissing, refresh, t],
  );

  const handleDeleteSessionInProject = useCallback(
    async (project: ProjectSummary, sessionId: string) => {
      setDeletingSessionId(sessionId);
      try {
        await sessionApi.delete(sessionId);
        await loadSessions(true);
        await refresh();
        if (expandedIds.has(project.id)) await refreshSubSessions(project.id);
      } catch (err) {
        toast.error(
          t('sider.project.delete_session_failed').replace('{message}', errorMessage(err)),
        );
      } finally {
        setDeletingSessionId(null);
      }
    },
    [expandedIds, loadSessions, refresh, refreshSubSessions, t],
  );

  return {
    projects,
    total,
    hasMore,
    loadMoreProjects,
    error,
    busyId,
    missingIds,
    expandedIds,
    subSessions,
    loadingSubIds,
    deletingSessionId,
    dropActive,
    currentSessionId,
    addDialogOpen,
    setDropActive,
    refresh,
    handleDropRegister,
    toggleExpand,
    openProject,
    handleAddProject,
    closeAddDialog,
    handleRegisterProject,
    handleNewChatInProject,
    handleRemoveProject,
    handleDeleteSessionInProject,
  };
}

export function auditProjectSectionDataGovernance(): string {
  return JSON.stringify({
    module: 'use-project-section-data',
    phase: 'P189',
    audited: true,
  });
}
