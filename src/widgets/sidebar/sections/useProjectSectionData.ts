/**
 * useProjectSectionData — 共享数据 hook for ProjectSection split.
 *
 * Extracted from ProjectSection.tsx (2026-10-18 Scheme 3).
 * Manages all project list state, CRUD handlers, sub-sessions,
 * materials, overview drafts, and drag-drop registration.
 *
 * Used by both SidebarProjectList and WorkbenchProjectList.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

import type { InvokeError } from '../../../shared/api/desktopInvoke';
import {
  projectApi,
  type ProjectMaterial,
  type ProjectSummary,
} from '../../../shared/api/projectApi';
import { sessionApi } from '../../../shared/api/sessionApi';
import { useI18n } from '../../../shared/lib/i18n';
import { useStore, type Session } from '../../../shared/lib/store';

/** P4: 会话数量变化触发的项目清单刷新防抖（ms）——吞掉连续增删的抖动 */
const PROJECT_REFRESH_DEBOUNCE_MS = 400;
/** P3: 资料文本上限(对齐后端 MAX_MATERIAL_CONTENT_CHARS=1 MiB); UI 提前拦截。 */
const MATERIAL_TEXT_MAX = 1_000_000;

/** 后端"目录已消失"的稳定信号（open → 410 project_path_missing） */
function isPathMissingError(err: unknown): boolean {
  return (err as InvokeError)?.status_code === 410;
}

function errorMessage(err: unknown): string {
  if (err instanceof Error) return err.message;
  return String(err);
}

export interface UseProjectSectionDataProps {
  onOpenSession: (sessionId: string) => void;
}

export function useProjectSectionData({ onOpenSession }: UseProjectSectionDataProps) {
  const { t } = useI18n();
  const loadSessions = useStore((s) => s.loadSessions);
  const currentSessionId = useStore((s) => s.currentSessionId);
  const messages = useStore((s) => s.messages);
  const mountedRef = useRef(true);
  useEffect(() => {
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  /** 项目清单加载失败的错误信息；供页面显示「加载失败 + 重试」横幅。 */
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  /** open 命中 410 的项目 id：行内显示"目录不存在"标记 */
  const [missingIds, setMissingIds] = useState<Set<string>>(new Set());
  // ===== P2: 行展开会话子列表 =====
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());
  const [subSessions, setSubSessions] = useState<Record<string, Session[]>>({});
  const [loadingSubIds, setLoadingSubIds] = useState<Set<string>>(new Set());
  // ===== P4: 子行会话删除 =====
  const [deletingSessionId, setDeletingSessionId] = useState<string | null>(null);
  // ===== P5: 区块局部拖拽登记 =====
  const [dropActive, setDropActive] = useState(false);
  // ===== P3: 资料 CRUD 状态 =====
  const [materials, setMaterials] = useState<Record<string, ProjectMaterial[]>>({});
  const [loadingMaterials, setLoadingMaterials] = useState<Set<string>>(new Set());
  const [addingMaterial, setAddingMaterial] = useState<Set<string>>(new Set());
  const [materialDraft, setMaterialDraft] = useState<Record<string, string>>({});
  const [removingMaterialId, setRemovingMaterialId] = useState<string | null>(null);
  const [savingAnswerProjectId, setSavingAnswerProjectId] = useState<string | null>(null);
  // ===== P3: 概览编辑 =====
  const [overviewDraft, setOverviewDraft] = useState<
    Record<string, { description: string; instructions: string; dirty: boolean }>
  >({});
  const [overviewSavingId, setOverviewSavingId] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const result = await projectApi.list();
      if (!mountedRef.current) return;
      setProjects(result);
      setError(null);
    } catch (err) {
      if (!mountedRef.current) return;
      const message = errorMessage(err);
      setError(message);
      toast.error(t('sider.project.open_failed').replace('{message}', message));
    }
  }, [t]);

  /** P5: 拖入文件夹 → 批量登记；逐条容错，成功才刷新清单。 */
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

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 仅首启加载一次
  }, []);

  // 启动竞态：后端未就绪时首次 refresh 会失败且不会自动重试，
  // 侧栏/工作台项目区会永久显示空态。后端就绪事件到达后补一次刷新。
  useEffect(() => {
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    const api = window.electronAPI;
    if (!api?.listen) return;
    void api
      .listen('backend:ready', () => {
        if (!cancelled) void refresh();
      })
      .then((off) => {
        if (cancelled) off();
        else unlisten = off;
      });
    return () => {
      cancelled = true;
      unlisten?.();
    };
  }, [refresh]);

  const clearMissing = useCallback((id: string) => {
    setMissingIds((prev) => {
      if (!prev.has(id)) return prev;
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  }, []);

  /** P2: 拉取（或刷新）某项目的会话子列表；失败仅 toast 不改展开态。 */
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

  // P4: 任意来源的会话增删（会话区删除、对话产生新会话等）→ 防抖刷新
  // 项目清单与已展开子列表。session_count 是后端聚合查询，单一事实源
  // 不本地推算；以 store sessions 长度变化为触发信号。
  const sessionsCount = useStore((s) => s.sessions.length);
  const prevSessionsCountRef = useRef(sessionsCount);
  useEffect(() => {
    if (prevSessionsCountRef.current === sessionsCount) return;
    prevSessionsCountRef.current = sessionsCount;
    const timer = setTimeout(() => {
      void refresh();
      expandedIds.forEach((id) => void refreshSubSessions(id));
    }, PROJECT_REFRESH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [sessionsCount, expandedIds, refresh, refreshSubSessions]);

  /** P3: 拉取项目资料。失败仅 toast。 */
  const refreshMaterials = useCallback(
    async (projectId: string) => {
      setLoadingMaterials((prev) => new Set(prev).add(projectId));
      try {
        const list = await projectApi.listMaterials(projectId);
        setMaterials((prev) => ({ ...prev, [projectId]: list }));
      } catch (err) {
        toast.error(
          t('sider.project.materials_load_failed').replace('{message}', errorMessage(err)),
        );
      } finally {
        setLoadingMaterials((prev) => {
          const next = new Set(prev);
          next.delete(projectId);
          return next;
        });
      }
    },
    [t],
  );

  /** P3: 初次展开时一次性拉资料 + 初始化概览草稿。 */
  const ensureM3Loaded = useCallback(
    async (project: ProjectSummary) => {
      const tasks: Promise<unknown>[] = [];
      if (!materials[project.id]) tasks.push(refreshMaterials(project.id));
      setOverviewDraft((prev) => {
        if (prev[project.id]) return prev;
        return {
          ...prev,
          [project.id]: {
            description: project.description ?? '',
            instructions: project.instructions ?? '',
            dirty: false,
          },
        };
      });
      await Promise.all(tasks);
    },
    [materials, refreshMaterials],
  );

  /** P2: 展开/收起；首次展开时懒加载。 */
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
        void ensureM3Loaded(project);
      }
    },
    [expandedIds, ensureM3Loaded, refreshSubSessions, subSessions],
  );

  const openProject = useCallback(
    async (project: ProjectSummary) => {
      if (busyId) return;
      setBusyId(project.id);
      try {
        const { session } = await projectApi.open(project.id);
        clearMissing(project.id);
        await loadSessions(true);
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

  // ===== P3 (2026-11-05): 添加项目对话框（目录 + 可选模板） =====
  const [addDialogOpen, setAddDialogOpen] = useState(false);

  const handleAddProject = useCallback(() => {
    setAddDialogOpen(true);
  }, []);

  const closeAddDialog = useCallback(() => setAddDialogOpen(false), []);

  /** 对话框确认：登记目录（可按模板脚手架化）→ 打开项目。失败 toast 并抛出，由对话框保持打开。 */
  const handleRegisterProject = useCallback(
    async ({ path, templateName }: { path: string; templateName?: string }) => {
      try {
        const project = await projectApi.register(
          path,
          templateName ? { templateName } : undefined,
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
        await loadSessions(true);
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

  // P4: 子行会话删除 —— 两步确认后删除会话，联动刷新子列表/清单/会话区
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

  // ===== P3: 概览/资料 handlers =====

  const handleOverviewDraftChange = useCallback(
    (projectId: string, field: 'description' | 'instructions', value: string) => {
      setOverviewDraft((prev) => {
        const cur = prev[projectId] ?? { description: '', instructions: '', dirty: false };
        const original = projects.find((p) => p.id === projectId);
        const originalValue =
          field === 'description' ? (original?.description ?? '') : (original?.instructions ?? '');
        const next = { ...cur, [field]: value };
        return {
          ...prev,
          [projectId]: {
            ...next,
            dirty: next.description !== originalValue || next.instructions !== originalValue,
          },
        };
      });
    },
    [projects],
  );

  const handleOverviewSave = useCallback(
    async (project: ProjectSummary) => {
      const draft = overviewDraft[project.id];
      if (!draft || !draft.dirty || overviewSavingId) return;
      setOverviewSavingId(project.id);
      try {
        const updated = await projectApi.update(project.id, {
          description: draft.description,
          instructions: draft.instructions,
        });
        setProjects((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
        setOverviewDraft((prev) => ({
          ...prev,
          [project.id]: {
            description: updated.description ?? '',
            instructions: updated.instructions ?? '',
            dirty: false,
          },
        }));
        toast.success(t('sider.project.overview_saved'));
      } catch (err) {
        toast.error(
          t('sider.project.overview_save_failed').replace('{message}', errorMessage(err)),
        );
      } finally {
        setOverviewSavingId(null);
      }
    },
    [overviewDraft, overviewSavingId, t],
  );

  const handleAddMaterial = useCallback(
    async (project: ProjectSummary) => {
      if (addingMaterial.has(project.id)) return;
      const text = (materialDraft[project.id] ?? '').trim();
      if (!text) return;
      if (text.length > MATERIAL_TEXT_MAX) {
        toast.error(t('sider.project.material_too_large'));
        return;
      }
      setAddingMaterial((prev) => new Set(prev).add(project.id));
      try {
        await projectApi.addMaterial(project.id, { content: text });
        setMaterialDraft((prev) => ({ ...prev, [project.id]: '' }));
        await refreshMaterials(project.id);
      } catch (err) {
        toast.error(t('sider.project.material_add_failed').replace('{message}', errorMessage(err)));
      } finally {
        setAddingMaterial((prev) => {
          const next = new Set(prev);
          next.delete(project.id);
          return next;
        });
      }
    },
    [addingMaterial, materialDraft, refreshMaterials, t],
  );

  const handleRemoveMaterial = useCallback(
    async (project: ProjectSummary, materialId: string) => {
      if (removingMaterialId) return;
      setRemovingMaterialId(materialId);
      try {
        await projectApi.removeMaterial(project.id, materialId);
        setMaterials((prev) => ({
          ...prev,
          [project.id]: (prev[project.id] ?? []).filter((m) => m.id !== materialId),
        }));
      } catch (err) {
        toast.error(
          t('sider.project.material_remove_failed').replace('{message}', errorMessage(err)),
        );
      } finally {
        setRemovingMaterialId(null);
      }
    },
    [removingMaterialId, t],
  );

  /**
   * P3: 把当前 active 会话中"最近一条 assistant 消息"保存为项目资料。
   * 前提: 当前会话 id 与项目的"绑定会话"一致 —— 后端按 session→workspace
   * 绑定反向校验; 不一致时返回 403, UI 给"消息不属于该项目"提示。
   */
  const handleSaveAnswerAsMaterial = useCallback(
    async (project: ProjectSummary) => {
      if (savingAnswerProjectId) return;
      if (!currentSessionId) {
        toast.error(t('sider.project.save_answer_no_session'));
        return;
      }
      const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant');
      if (!lastAssistant) {
        toast.error(t('sider.project.save_answer_no_assistant'));
        return;
      }
      setSavingAnswerProjectId(project.id);
      try {
        await projectApi.saveAnswerAsMaterial(project.id, lastAssistant.id);
        await refreshMaterials(project.id);
        toast.success(t('sider.project.save_answer_ok'));
      } catch (err) {
        const code = (err as InvokeError)?.status_code;
        if (code === 403) {
          toast.error(t('sider.project.save_answer_mismatch'));
        } else if (code === 404) {
          toast.error(t('sider.project.save_answer_not_found'));
        } else {
          toast.error(
            t('sider.project.save_answer_failed').replace('{message}', errorMessage(err)),
          );
        }
      } finally {
        setSavingAnswerProjectId(null);
      }
    },
    [currentSessionId, messages, refreshMaterials, savingAnswerProjectId, t],
  );

  return {
    // State
    projects,
    error,
    busyId,
    missingIds,
    expandedIds,
    subSessions,
    loadingSubIds,
    deletingSessionId,
    dropActive,
    materials,
    loadingMaterials,
    addingMaterial,
    materialDraft,
    removingMaterialId,
    savingAnswerProjectId,
    overviewDraft,
    overviewSavingId,
    currentSessionId,
    addDialogOpen,
    // Setters
    setDropActive,
    setMaterialDraft,
    // Handlers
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
    handleOverviewDraftChange,
    handleOverviewSave,
    handleAddMaterial,
    handleRemoveMaterial,
    handleSaveAnswerAsMaterial,
  };
}
export function auditProjectSectionDataGovernance(): string {
  return JSON.stringify({
    module: 'use-project-section-data',
    phase: 'P189',
    audited: true,
  });
}
