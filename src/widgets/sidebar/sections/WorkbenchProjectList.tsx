/**
 * WorkbenchProjectList — workbench-specific project list (Scheme 3 split).
 *
 * Used on the Projects page (/projects route). Differences from
 * SidebarProjectList:
 *  - No SiderSection wrapper, no maxHeight constraint
 *  - Click on project row → navigate to governance (not toggleExpand)
 *  - Expand button separate from row click
 *  - Expanded row shows sub-sessions + overview + materials panels
 *
 * Data & handlers come from useProjectSectionData hook.
 *
 * Created 2026-10-18 as part of Scheme 3 (ProjectSection split).
 * Updated 2026-11-07 (Task 4): Row click navigates to governance;
 * expand moved to dedicated button; ProjectContextMenu merged into dropdown.
 */

import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Copy,
  FlaskConical,
  Folder,
  FolderOpen,
  MoreHorizontal,
  Play,
  Plus,
} from 'lucide-react';
import type { ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { ProjectTypeBadge } from '../../../features/project-type/ProjectTypeBadge';
import { getArchetypeBlueprint } from '../../../features/project-type/archetypeBlueprints';
import {
  filterAndSortProjects,
  type OverviewFilters,
} from '../../../features/project-type/projectFilters';
import { projectApi, type ProjectSummary } from '../../../shared/api/projectApi';
import { useI18n } from '../../../shared/lib/i18n';
import { useStore } from '../../../shared/lib/store';
import { formatRelativeTime } from '../../../shared/lib/utils';
import { Button } from '../../../shared/ui/Button';
import { TwoStepDelete } from '../TwoStepDelete';

import { AddProjectDialog } from './AddProjectDialog';
import {
  FolderMinusIcon,
  MessageDot,
  ProjectMaterialsPanel,
  ProjectOverviewPanel,
} from './ProjectExpandedPanels';
import { useProjectSectionData } from './useProjectSectionData';

export interface WorkbenchProjectListProps {
  onOpenSession: (sessionId: string) => void;
  /** Page 形态：隐藏分区标题（页面自行提供标题与工具栏）。 */
  showHeader?: boolean;
  /** 可选筛选/排序；提供时只渲染匹配项。 */
  filters?: OverviewFilters;
  /** 批量选择模式。 */
  selectable?: boolean;
  selectedIds?: string[];
  onToggleSelect?: (projectId: string) => void;
  /** 外部批量操作（如批量归档）后自增，触发列表刷新。 */
  refreshKey?: number;
  /** 页面头部「新建项目」自增触发内部添加对话框。 */
  addSignal?: number;
}

export function WorkbenchProjectList({
  onOpenSession,
  showHeader = true,
  filters,
  selectable = false,
  selectedIds = [],
  onToggleSelect,
  refreshKey,
  addSignal,
}: WorkbenchProjectListProps) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const currentSessionId = useStore((s) => s.currentSessionId);
  const [copiedPathId, setCopiedPathId] = useState<string | null>(null);
  const [menuOpenId, setMenuOpenId] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const data = useProjectSectionData({ onOpenSession });

  const {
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
    setDropActive,
    setMaterialDraft,
    addDialogOpen,
    handleDropRegister,
    toggleExpand,
    refresh,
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
  } = data;

  const visibleProjects = filters ? filterAndSortProjects(projects, filters) : projects;

  // 外部批量操作后由页面自增 refreshKey，触发一次清单刷新。
  useEffect(() => {
    if (refreshKey !== undefined && refreshKey > 0) void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 仅由外部信号驱动
  }, [refreshKey]);

  // 页面头部「新建项目」按钮通过自增 addSignal 打开内部对话框。
  useEffect(() => {
    if (addSignal !== undefined && addSignal > 0) handleAddProject();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 仅由外部信号驱动
  }, [addSignal]);

  const renderSubSessions = (project: ProjectSummary) => {
    if (!expandedIds.has(project.id)) return null;
    const sessions = subSessions[project.id];
    if (loadingSubIds.has(project.id) && !sessions) {
      return (
        <div className="px-8 py-1.5 text-ui-2xs text-muted" data-testid="project-sessions-loading">
          {t('sider.project.sessions_loading')}
        </div>
      );
    }
    if (!sessions || sessions.length === 0) {
      return (
        <div className="px-8 py-1.5 text-ui-2xs text-muted" data-testid="project-sessions-empty">
          {t('sider.project.sessions_empty')}
        </div>
      );
    }
    return sessions.map((session) => (
      <div
        key={session.id}
        data-testid="project-session-row"
        aria-current={session.id === currentSessionId ? 'page' : undefined}
        role="button"
        tabIndex={0}
        onClick={() => onOpenSession(session.id)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onOpenSession(session.id);
          }
        }}
        className="group/sub flex items-center gap-2 ml-5 mr-1.5 px-2 py-1 rounded cursor-pointer hover:bg-bg-hover"
        title={session.title}
      >
        <MessageDot />
        <span className="flex-1 min-w-0 text-ui-sm text-text-secondary truncate">
          {session.title || t('sidebar.new_chat')}
        </span>
        <span className="shrink-0 text-ui-2xs text-muted tabular-nums group-hover/sub:hidden">
          {formatRelativeTime(session.updated_at)}
        </span>
        <div className="hidden group-hover/sub:flex items-center">
          <TwoStepDelete
            data-testid="project-session-delete"
            label={t('sider.project.delete_session')}
            disabled={deletingSessionId === session.id}
            onConfirm={() => void handleDeleteSessionInProject(project, session.id)}
            className="!h-5 !w-5 !px-1 [&>svg]:!h-3 [&>svg]:!w-3"
          />
        </div>
      </div>
    ));
  };

  return (
    <>
      <div
        className={`flex flex-col rounded-md border ${
          dropActive
            ? 'border-dashed border-primary bg-primary/5'
            : showHeader
              ? 'border-transparent'
              : 'border-border bg-card/30'
        }`}
        data-testid="project-drop-zone"
        onDragOver={(e) => {
          e.preventDefault();
          setDropActive(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          setDropActive(false);
        }}
        onDrop={(e) => void handleDropRegister(e)}
      >
        {/* Section header (no SiderSection wrapper in workbench) */}
        {showHeader && (
          <div className="flex items-center justify-between px-3 py-2">
            <button
              data-testid="sidebar-all-projects"
              className="flex flex-1 items-center justify-between rounded px-2 py-1 text-xs hover:bg-accent"
              onClick={() => navigate('/projects')}
            >
              <span className="flex items-center gap-1.5">
                <Folder className="w-3.5 h-3.5 text-muted" aria-hidden="true" />
                <span className="font-semibold uppercase tracking-wide text-muted">
                  {t('sider.section.project')}
                </span>
              </span>
              <span className="text-muted-foreground">{visibleProjects.length}</span>
            </button>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={handleAddProject}
                aria-label={t('sider.project.add')}
                title={t('sider.project.add')}
                data-testid="project-add-button"
                className="inline-flex items-center justify-center w-5 h-5 rounded text-muted hover:text-text hover:bg-bg-hover"
              >
                <Plus className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        )}

        {dropActive && (
          <div
            className="px-3 py-2 text-ui-sm text-primary text-center"
            data-testid="project-drop-hint"
          >
            {t('sider.project.drop_hint')}
          </div>
        )}

        {/* 清单拉取失败：给出可重试的横幅，而不是只 toast 后留下空列表。 */}
        {error && (
          <div
            data-testid="projects-overview-error"
            className="mx-3 my-2 flex items-center gap-2 rounded border border-error/30 bg-error/10 px-3 py-2 text-sm text-error"
          >
            <span>加载项目列表失败：{error}</span>
            <button
              type="button"
              onClick={() => void refresh()}
              className="ml-auto rounded border border-error/40 px-2 py-0.5 text-xs hover:bg-error/20"
            >
              重试
            </button>
          </div>
        )}

        {visibleProjects.length === 0 ? (
          <div
            className="flex flex-col items-center gap-2 px-3 py-8 text-ui-sm text-text-muted"
            data-testid="project-empty"
          >
            <Folder className="h-7 w-7 opacity-40" aria-hidden="true" />
            <p data-testid={filters ? 'projects-overview-empty' : undefined}>
              {projects.length === 0
                ? t('sider.project.empty')
                : '没有匹配的项目。调整搜索或筛选条件试试。'}
            </p>
            {projects.length === 0 && !showHeader && (
              <Button size="sm" onClick={handleAddProject} data-testid="project-empty-add">
                新建项目
              </Button>
            )}
          </div>
        ) : (
          visibleProjects.map((project) => {
            const missing = missingIds.has(project.id);
            const busy = busyId === project.id;
            const expanded = expandedIds.has(project.id);
            const Chevron = expanded ? ChevronDown : ChevronRight;
            return (
              <div key={project.id} className="flex flex-col">
                <div
                  data-testid={`project-row-${project.id}`}
                  role="button"
                  tabIndex={0}
                  onClick={() => navigate(`/projects/governance/${project.id}`)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      navigate(`/projects/governance/${project.id}`);
                    }
                  }}
                  className={`group flex items-center gap-1 rounded cursor-pointer hover:bg-bg-hover ${
                    showHeader
                      ? 'mx-1.5 px-1.5 py-1.5'
                      : 'border-b border-border/60 px-3 py-2.5 last:border-b-0'
                  }`}
                  title={`${project.name}\n${project.path}`}
                >
                  {selectable && (
                    <input
                      type="checkbox"
                      data-testid={`projects-overview-select-${project.id}`}
                      checked={selectedIds.includes(project.id)}
                      aria-label={`选择 ${project.name}`}
                      onClick={(e) => e.stopPropagation()}
                      onChange={() => onToggleSelect?.(project.id)}
                      className="shrink-0"
                    />
                  )}
                  <button
                    type="button"
                    data-testid="project-expand"
                    aria-label={expanded ? t('sider.collapse') : t('sider.expand')}
                    aria-expanded={expanded}
                    onClick={(e) => {
                      e.stopPropagation();
                      toggleExpand(project);
                    }}
                    className="inline-flex items-center justify-center w-4 h-4 shrink-0 rounded text-muted hover:text-text hover:bg-bg-hover"
                  >
                    <Chevron className="w-3 h-3" aria-hidden="true" />
                  </button>
                  <Folder className="w-3.5 h-3.5 shrink-0 text-muted" aria-hidden="true" />
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="text-ui-sm text-text truncate">{project.name}</span>
                      <ProjectTypeBadge
                        type={project.projectType ?? project.detectedType}
                        detected={!project.projectType && Boolean(project.detectedType)}
                      />
                      {project.projectStage && (
                        <span
                          data-testid="project-row-stage-badge"
                          className="shrink-0 rounded border border-border/60 bg-bg-muted px-1 py-0.5 text-ui-2xs text-text-secondary"
                        >
                          {getArchetypeBlueprint(
                            project.projectType ?? project.detectedType ?? 'coding',
                          ).stages.find((s) => s.id === project.projectStage)?.label ??
                            project.projectStage}
                        </span>
                      )}
                      {missing && (
                        <AlertTriangle
                          className="w-3 h-3 shrink-0 text-warning"
                          aria-label={t('sider.project.missing')}
                          data-testid="project-missing-badge"
                        />
                      )}
                    </div>
                    <div className="text-ui-2xs text-muted truncate">{project.path}</div>
                  </div>
                  {project.sessionCount > 0 && (
                    <span
                      className="shrink-0 text-ui-2xs text-muted tabular-nums"
                      title={t('sider.project.session_count').replace(
                        '{count}',
                        String(project.sessionCount),
                      )}
                    >
                      {project.sessionCount}
                    </span>
                  )}
                  <div className="hidden group-hover:flex items-center gap-1">
                    {/* Primary action: start or create session */}
                    <button
                      type="button"
                      data-testid="project-primary-action"
                      aria-label={
                        project.sessionCount > 0
                          ? t('sider.project.new_chat')
                          : t('sider.project.new_chat')
                      }
                      title={project.sessionCount > 0 ? '开始会话' : '新建会话'}
                      disabled={busy}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (project.sessionCount > 0) {
                          // Open most recent session
                          const sessions = subSessions[project.id];
                          if (sessions && sessions.length > 0) {
                            onOpenSession(sessions[0].id);
                          } else {
                            void handleNewChatInProject(project);
                          }
                        } else {
                          void handleNewChatInProject(project);
                        }
                      }}
                      className="inline-flex items-center gap-1 rounded bg-primary/10 border border-primary/30 px-1.5 py-0.5 text-ui-2xs font-medium text-primary hover:bg-primary/15 transition-colors disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Play className="w-3 h-3" />
                      {project.sessionCount > 0 ? '会话' : '新建'}
                    </button>

                    {/* ··· More actions menu */}
                    <div className="relative" ref={menuOpenId === project.id ? menuRef : null}>
                      <button
                        type="button"
                        data-testid={`workbench-row-menu-${project.id}`}
                        aria-label="更多操作"
                        aria-expanded={menuOpenId === project.id}
                        onClick={(e) => {
                          e.stopPropagation();
                          setMenuOpenId((prev) => (prev === project.id ? null : project.id));
                        }}
                        className="inline-flex items-center justify-center w-5 h-5 rounded text-muted hover:text-text hover:bg-bg-hover transition-colors"
                      >
                        <MoreHorizontal className="w-3.5 h-3.5" />
                      </button>
                      {menuOpenId === project.id && (
                        <>
                          {/* Backdrop to close menu on outside click */}
                          <div className="fixed inset-0 z-10" onClick={() => setMenuOpenId(null)} />
                          <div
                            className="absolute right-0 top-full mt-0.5 z-20 min-w-[160px] rounded-md border border-border bg-card shadow-lg py-1"
                            data-testid={`workbench-row-menu-dropdown-${project.id}`}
                          >
                            <MenuItem
                              icon={<FolderOpen className="w-3.5 h-3.5" />}
                              label="打开项目"
                              onClick={(e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                navigate(`/projects/governance/${project.id}`);
                              }}
                            />
                            <MenuItem
                              icon={<FlaskConical className="w-3.5 h-3.5" />}
                              label="打开科研工作台"
                              onClick={(e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                navigate(`/research?project=${project.id}`);
                              }}
                            />
                            <MenuItem
                              label="新建会话"
                              onClick={async (e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                await handleNewChatInProject(project);
                              }}
                            />
                            <MenuItem
                              label="在文件管理器中显示"
                              onClick={async (e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                try {
                                  await window.electronAPI?.project?.revealFolder?.(project.id);
                                } catch {
                                  // ignore in test/offline mode
                                }
                              }}
                            />
                            <MenuItem
                              icon={<Copy className="w-3.5 h-3.5" />}
                              label={copiedPathId === project.id ? '已复制' : '复制路径'}
                              onClick={async (e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                try {
                                  await navigator.clipboard?.writeText(project.path);
                                  setCopiedPathId(project.id);
                                  setTimeout(() => setCopiedPathId(null), 1500);
                                } catch {
                                  // ignore in test/offline mode
                                }
                              }}
                            />
                            <MenuItem
                              icon={<FolderOpen className="w-3.5 h-3.5" />}
                              label="项目设置"
                              onClick={(e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                navigate(`/projects/governance/${project.id}`);
                              }}
                            />
                            <MenuItem
                              label="检查项目完整性"
                              onClick={(e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                navigate(`/projects/governance/${project.id}?tab=rules`);
                              }}
                            />
                            <MenuItem
                              label="归档项目"
                              onClick={async (e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                await projectApi.setProjectStatus(project.id, 'archived');
                                await refresh();
                              }}
                            />
                            <div className="border-t border-border my-1" />
                            <MenuItem
                              icon={<FolderMinusIcon />}
                              label="移除项目"
                              destructive
                              onClick={async (e) => {
                                e.stopPropagation();
                                setMenuOpenId(null);
                                await handleRemoveProject(project);
                              }}
                            />
                          </div>
                        </>
                      )}
                    </div>
                  </div>
                </div>
                {renderSubSessions(project)}
                {expandedIds.has(project.id) && (
                  <>
                    <ProjectOverviewPanel
                      project={project}
                      draft={overviewDraft[project.id]}
                      saving={overviewSavingId === project.id}
                      onSave={(p) => void handleOverviewSave(p)}
                      onChange={handleOverviewDraftChange}
                    />
                    <ProjectMaterialsPanel
                      project={project}
                      list={materials[project.id]}
                      isLoading={loadingMaterials.has(project.id) && !materials[project.id]}
                      isAdding={addingMaterial.has(project.id)}
                      draftText={materialDraft[project.id] ?? ''}
                      currentSessionId={currentSessionId}
                      savingAnswer={savingAnswerProjectId === project.id}
                      removingMaterialId={removingMaterialId}
                      onSaveAnswer={(p) => void handleSaveAnswerAsMaterial(p)}
                      onRemoveMaterial={(p, mid) => void handleRemoveMaterial(p, mid)}
                      onDraftChange={(pid, text) =>
                        setMaterialDraft((prev) => ({ ...prev, [pid]: text }))
                      }
                      onAddMaterial={(p) => void handleAddMaterial(p)}
                    />
                  </>
                )}
              </div>
            );
          })
        )}
      </div>
      <AddProjectDialog
        isOpen={addDialogOpen}
        onClose={closeAddDialog}
        onSubmit={handleRegisterProject}
      />
    </>
  );
}

/* ── MenuItem helper ─────────────────────────────────────────────── */

interface MenuItemProps {
  label: string;
  icon?: ReactNode;
  destructive?: boolean;
  onClick: (event: React.MouseEvent<HTMLButtonElement>) => void;
}

function MenuItem({ label, icon, destructive, onClick }: MenuItemProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`flex w-full items-center gap-2 px-2.5 py-1.5 text-ui-2xs transition-colors ${
        destructive ? 'text-destructive hover:bg-destructive/10' : 'text-foreground hover:bg-muted'
      }`}
    >
      {icon && <span className="shrink-0">{icon}</span>}
      {label}
    </button>
  );
}
