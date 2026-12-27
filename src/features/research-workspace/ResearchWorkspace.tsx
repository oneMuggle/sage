/**
 * 科研流水线工作区容器。
 *
 * 全屏布局：
 * - 顶部 PipelineStepper（9 阶段进度条）
 * - 左侧 SourcePanel（可收起，文献/大纲导航）
 * - 右侧 Stage View（当前阶段交互界面）
 */

import { ArrowLeft, FolderOpen, PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';

import { projectApi, type ProjectSummary } from '../../shared/api';
import { researchPipelineApi } from '../../shared/api/researchPipelineApi';
import {
  AddProjectDialog,
  type AddProjectSubmission,
} from '../../widgets/sidebar/sections/AddProjectDialog';

import { PipelineStepper } from './PipelineStepper';
import { SourcePanel } from './SourcePanel';
import { STAGE_NAMES } from './StagePlaceholder';
import { PassportPanel } from './components/PassportPanel';
import { PipelineProgress } from './components/PipelineProgress';
import { MANDATORY_STAGES } from './components/StageGateBar';
import { StageSelectModal } from './components/StageSelectModal';
import { computeJumpLanding } from './jumpPlan';
import { findPendingCheckpoint, useResearchWorkspaceStore } from './researchWorkspaceStore';
import { StageView } from './stages/StageView';
import { StandaloneToolPage, isStandaloneToolId } from './standalone/StandaloneToolPage';
import { PIPELINE_STAGES, type EntrySuggestionView, type PipelineStageValue } from './types';

export const ResearchWorkspace = memo(function ResearchWorkspace() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const rawTool = searchParams.get('tool')?.trim() ?? '';
  const standaloneTool = isStandaloneToolId(rawTool) ? rawTool : null;
  const pipelineState = useResearchWorkspaceStore((s) => s.pipelineState);
  const viewingStage = useResearchWorkspaceStore((s) => s.viewingStage);
  const sourcePanelOpen = useResearchWorkspaceStore((s) => s.sourcePanelOpen);
  const toggleSourcePanel = useResearchWorkspaceStore((s) => s.toggleSourcePanel);
  const loading = useResearchWorkspaceStore((s) => s.loading);
  const error = useResearchWorkspaceStore((s) => s.error);
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const openProject = useResearchWorkspaceStore((s) => s.openProject);
  const setViewingStage = useResearchWorkspaceStore((s) => s.setViewingStage);
  const resetPipeline = useResearchWorkspaceStore((s) => s.resetPipeline);
  const reopenStage = useResearchWorkspaceStore((s) => s.reopenStage);
  const jumpStage = useResearchWorkspaceStore((s) => s.jumpStage);
  const completePipeline = useResearchWorkspaceStore((s) => s.completePipeline);
  const [resetOpen, setResetOpen] = useState(false);
  const [confirmingReopen, setConfirmingReopen] = useState(false);
  const [jumpTarget, setJumpTarget] = useState<PipelineStageValue | null>(null);
  const [confirmingComplete, setConfirmingComplete] = useState(false);
  const autoOpenedRef = useRef<string | null>(null);

  useEffect(() => {
    setConfirmingReopen(false);
  }, [viewingStage]);

  // 深链：/research?project=<id>[&stage=<stage>] 直接打开项目（可指定起始阶段）。
  // 单环节工具页（?tool=）不触发自动打开（?project= 仅作为文献池预选）。
  useEffect(() => {
    if (standaloneTool) return;
    const projectId = searchParams.get('project')?.trim();
    if (!projectId || pipelineState || loading || activeProjectId) return;
    if (autoOpenedRef.current === projectId) return;
    autoOpenedRef.current = projectId;
    const stageParam = searchParams.get('stage')?.trim();
    const startStage =
      stageParam && (PIPELINE_STAGES as readonly string[]).includes(stageParam)
        ? (stageParam as PipelineStageValue)
        : undefined;
    void openProject(projectId, startStage);
  }, [searchParams, pipelineState, loading, activeProjectId, openProject, standaloneTool]);

  const activeStage: PipelineStageValue =
    viewingStage ?? pipelineState?.current_stage ?? 'ideation';

  const currentStageValue = pipelineState?.current_stage ?? null;
  const viewedPastStage =
    viewingStage &&
    currentStageValue &&
    PIPELINE_STAGES.indexOf(viewingStage) < PIPELINE_STAGES.indexOf(currentStageValue)
      ? viewingStage
      : null;
  const jumpPlan =
    jumpTarget && currentStageValue ? computeJumpLanding(currentStageValue, jumpTarget) : null;
  // 当前强制阶段仍有待确认 checkpoint 时不可前跳（后端 409；前端直接禁用入口）
  const jumpBlockedByPendingMandatory =
    pipelineState !== null &&
    MANDATORY_STAGES.has(pipelineState.current_stage) &&
    findPendingCheckpoint(pipelineState) !== null;

  if (standaloneTool) {
    return <StandaloneToolPage tool={standaloneTool} />;
  }

  if (!pipelineState && !loading && !error) {
    return <ProjectPicker />;
  }

  return (
    <div className="relative flex h-full flex-col bg-bg">
      {loading && pipelineState && <PipelineProgress />}
      {/* 顶部工具栏 */}
      <div className="flex h-10 items-center gap-2 border-b border-border bg-surface px-3">
        <button
          className="rounded p-1 text-text-muted hover:bg-bg-hover hover:text-text"
          onClick={() => navigate('/chat')}
          title="返回对话"
        >
          <ArrowLeft size={16} />
        </button>
        <span className="text-sm font-medium text-text">科研工作区</span>
        {pipelineState && (
          <span className="text-xs text-text-muted">
            项目 {pipelineState.project_id.slice(0, 8)}
          </span>
        )}
        <div className="flex-1" />
        {pipelineState ? (
          <>
            <button
              className="rounded border border-border px-2 py-1 text-xs text-text-muted hover:bg-bg-hover hover:text-text"
              onClick={() =>
                navigate(
                  `/research?tool=review&project=${encodeURIComponent(pipelineState.project_id)}`,
                )
              }
              title="不经过流水线，单独运行审稿 / 完整性检查 / 引用检查 / 大纲"
            >
              单环节工具
            </button>
            {pipelineState.status === 'active' ? (
              confirmingComplete ? (
                <>
                  <button
                    className="rounded border border-warning/50 px-2 py-1 text-xs text-warning hover:bg-warning/10"
                    onClick={() => {
                      setConfirmingComplete(false);
                      void completePipeline();
                    }}
                    title="确认结束本次流程（之后可重新打开当前阶段）"
                  >
                    确认到此为止
                  </button>
                  <button
                    className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover"
                    onClick={() => setConfirmingComplete(false)}
                  >
                    取消
                  </button>
                </>
              ) : (
                <button
                  className="rounded border border-border px-2 py-1 text-xs text-text-muted hover:bg-bg-hover hover:text-text"
                  onClick={() => setConfirmingComplete(true)}
                  title="结束本次流水线（任意阶段可收尾；之后可重新打开）"
                >
                  到此为止
                </button>
              )
            ) : null}
            <button
              className="rounded border border-border px-2 py-1 text-xs text-text-muted hover:bg-bg-hover hover:text-text"
              onClick={() => setResetOpen(true)}
              title="重置流水线状态（保留产物与护照历史）"
            >
              重新开始
            </button>
          </>
        ) : null}
        <button
          className="rounded p-1 text-text-muted hover:bg-bg-hover hover:text-text"
          onClick={toggleSourcePanel}
          title={sourcePanelOpen ? '收起侧栏' : '展开侧栏'}
        >
          {sourcePanelOpen ? <PanelLeftClose size={16} /> : <PanelLeftOpen size={16} />}
        </button>
      </div>

      {/* Pipeline Stepper（active 且无待确认强制阶段时，未来阶段可点击 → 向前跳转确认） */}
      <PipelineStepper
        onFutureStageClick={jumpBlockedByPendingMandatory ? undefined : setJumpTarget}
      />

      {/* 向前跳转确认横幅 */}
      {jumpPlan && jumpTarget ? (
        <div className="flex flex-wrap items-center gap-2 border-b border-primary/30 bg-primary/10 px-3 py-1.5 text-xs text-primary">
          {jumpPlan.clamped ? (
            <span>
              强制阶段「{STAGE_NAMES[jumpPlan.clampedBy ?? jumpPlan.landing]}」不可跳过，将停在「
              {STAGE_NAMES[jumpPlan.landing]}」
              {jumpPlan.skipped.length > 0
                ? `（跳过 ${jumpPlan.skipped.map((s) => STAGE_NAMES[s]).join('、')}）`
                : ''}
              。
            </span>
          ) : (
            <span>
              跳转到「{STAGE_NAMES[jumpPlan.landing]}」
              {jumpPlan.skipped.length > 0
                ? `：将跳过 ${jumpPlan.skipped.map((s) => STAGE_NAMES[s]).join('、')}（自动记为已跳过）`
                : ''}
              。
            </span>
          )}
          <button
            className="rounded border border-primary/50 px-2 py-0.5 hover:bg-primary/20"
            onClick={() => {
              const landing = jumpPlan.landing;
              setJumpTarget(null);
              void jumpStage(landing);
            }}
          >
            确认跳转
          </button>
          <button
            className="rounded border border-border px-2 py-0.5 text-text hover:bg-bg-hover"
            onClick={() => setJumpTarget(null)}
          >
            取消
          </button>
        </div>
      ) : null}

      {/* 阶段性收尾横幅（completed 状态；reopen 当前阶段可重新激活） */}
      {pipelineState?.status === 'completed' && !jumpPlan ? (
        <div className="flex flex-wrap items-center gap-2 border-b border-success/30 bg-success/10 px-3 py-1.5 text-xs text-success">
          <span>本次流程已结束（当前阶段：「{STAGE_NAMES[pipelineState.current_stage]}」）。</span>
          <button
            className="rounded border border-success/50 px-2 py-0.5 hover:bg-success/20"
            onClick={() => void reopenStage(pipelineState.current_stage)}
          >
            重新打开当前阶段
          </button>
        </div>
      ) : null}

      {/* 错误提示 */}
      {error && (
        <div className="border-b border-error/30 bg-error/5 px-4 py-2 text-sm text-error">
          {error}
        </div>
      )}

      {/* 主体：SourcePanel + StageView */}
      <div className="flex flex-1 overflow-hidden">
        {sourcePanelOpen && <SourcePanel />}
        <main className="flex flex-1 flex-col overflow-hidden">
          <PassportPanel />
          {viewedPastStage && currentStageValue ? (
            <div className="flex flex-wrap items-center gap-2 border-b border-warning/30 bg-warning/10 px-3 py-1.5 text-xs text-warning">
              <span>
                正在回看「{STAGE_NAMES[viewedPastStage]}」阶段（当前进行到「
                {STAGE_NAMES[currentStageValue]}」）。
              </span>
              {confirmingReopen ? (
                <>
                  <button
                    className="rounded border border-warning/50 px-2 py-0.5 hover:bg-warning/20"
                    onClick={() => {
                      setConfirmingReopen(false);
                      void reopenStage(viewedPastStage);
                    }}
                  >
                    确认重做该阶段
                  </button>
                  <button
                    className="rounded border border-border px-2 py-0.5 text-text hover:bg-bg-hover"
                    onClick={() => setConfirmingReopen(false)}
                  >
                    取消
                  </button>
                </>
              ) : (
                <button
                  className="rounded border border-warning/50 px-2 py-0.5 hover:bg-warning/20"
                  onClick={() => setConfirmingReopen(true)}
                >
                  回到该阶段重做
                </button>
              )}
              <button
                className="rounded border border-border px-2 py-0.5 text-text hover:bg-bg-hover"
                onClick={() => setViewingStage(null)}
              >
                回到当前阶段
              </button>
            </div>
          ) : null}
          <div className="flex-1 overflow-y-auto">
            <StageView stage={activeStage} />
          </div>
        </main>
      </div>
      {resetOpen ? (
        <StageSelectModal
          title="重新开始流水线"
          description="重置后当前流水线状态机从所选阶段重新开始（checkpoint 历史清空）。产物链、护照账本与写作会话保留。"
          confirmLabel="重新开始"
          onConfirm={(stage) => {
            setResetOpen(false);
            void resetPipeline(stage);
          }}
          onClose={() => setResetOpen(false)}
        />
      ) : null}
    </div>
  );
});

function ProjectPicker() {
  const navigate = useNavigate();
  const openProject = useResearchWorkspaceStore((s) => s.openProject);
  const loading = useResearchWorkspaceStore((s) => s.loading);
  const error = useResearchWorkspaceStore((s) => s.error);
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [projectsError, setProjectsError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [addOpen, setAddOpen] = useState(false);
  const [manualOpen, setManualOpen] = useState(false);
  const [projectId, setProjectId] = useState('');
  const [startStageFor, setStartStageFor] = useState<{
    project: ProjectSummary;
    suggestion: EntrySuggestionView | null;
  } | null>(null);

  const loadProjects = useCallback(async () => {
    setProjectsError(null);
    try {
      setProjects(await projectApi.list());
    } catch (err) {
      setProjects([]);
      setProjectsError(err instanceof Error ? err.message : '项目列表加载失败');
    }
  }, []);

  useEffect(() => {
    void loadProjects();
  }, [loadProjects]);

  const handleOpen = () => {
    const trimmed = projectId.trim();
    if (!trimmed) return;
    void openProject(trimmed);
  };

  const handleSelectProject = async (project: ProjectSummary) => {
    if (loading) return;
    try {
      await researchPipelineApi.get(project.id);
      void openProject(project.id);
    } catch {
      // 未初始化：先探测项目素材生成入口建议（fail-open，失败按无建议处理）
      let suggestion: EntrySuggestionView | null = null;
      try {
        suggestion = await researchPipelineApi.entrySuggestion(project.id);
      } catch {
        suggestion = null;
      }
      setStartStageFor({ project, suggestion });
    }
  };

  const handleRegister = async ({ path, templateName }: AddProjectSubmission) => {
    try {
      const project = await projectApi.register(path, templateName ? { templateName } : undefined);
      void openProject(project.id);
    } catch (err) {
      setProjectsError(err instanceof Error ? err.message : '新建项目失败');
      throw err;
    }
  };

  const normalizedQuery = query.trim().toLowerCase();
  const filteredProjects = (projects ?? []).filter(
    (project) =>
      !normalizedQuery ||
      project.name.toLowerCase().includes(normalizedQuery) ||
      (project.path ?? '').toLowerCase().includes(normalizedQuery),
  );

  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 bg-bg p-8">
      <div className="w-full max-w-lg text-center">
        <h1 className="mb-2 text-xl font-semibold text-text">科研流水线</h1>
        <p className="mb-6 text-sm text-text-muted">
          从选题构思到论文定稿，9 阶段流水线引导你的科研全过程。
        </p>
        {error && <p className="mb-4 rounded bg-error/5 p-2 text-sm text-error">{error}</p>}
        {projectsError && (
          <p className="mb-4 rounded bg-error/5 p-2 text-sm text-error">{projectsError}</p>
        )}
        <div className="mb-4 rounded-lg border border-border bg-surface p-4 text-left">
          {projects === null ? (
            <p className="py-6 text-center text-sm text-text-muted">正在加载项目列表...</p>
          ) : projects.length === 0 ? (
            <p className="py-6 text-center text-sm text-text-muted">
              还没有项目。点击「新建项目」选择一个本地目录后，即可开始科研流水线。
            </p>
          ) : (
            <>
              <input
                className="mb-2 w-full rounded border border-border bg-bg px-2 py-1.5 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
                placeholder="搜索项目..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <ul className="max-h-64 space-y-1 overflow-y-auto">
                {filteredProjects.map((project) => (
                  <li key={project.id}>
                    <button
                      type="button"
                      className="flex w-full items-center gap-2 rounded border border-border bg-bg px-3 py-2 text-left hover:bg-bg-hover disabled:opacity-50"
                      onClick={() => void handleSelectProject(project)}
                      disabled={loading}
                    >
                      <FolderOpen
                        size={16}
                        className="shrink-0 text-text-muted"
                        aria-hidden="true"
                      />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm text-text">{project.name}</span>
                        <span className="block truncate text-xs text-text-muted">
                          {project.path}
                        </span>
                      </span>
                      {(project.projectType === 'research' ||
                        project.detectedType === 'research') && (
                        <span className="shrink-0 rounded bg-primary/10 px-1.5 py-0.5 text-xs text-primary">
                          科研
                        </span>
                      )}
                    </button>
                  </li>
                ))}
                {filteredProjects.length === 0 && (
                  <li className="py-3 text-center text-sm text-text-muted">未找到匹配的项目</li>
                )}
              </ul>
            </>
          )}
        </div>
        <div className="flex flex-wrap justify-center gap-3">
          <button
            className="rounded bg-primary px-4 py-2 text-sm text-white disabled:opacity-50"
            onClick={() => setAddOpen(true)}
            disabled={loading}
          >
            新建项目
          </button>
          <button
            className="rounded border border-border px-4 py-2 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
            onClick={() => void loadProjects()}
            disabled={loading}
          >
            刷新
          </button>
          <button
            className="rounded border border-border px-4 py-2 text-sm text-text hover:bg-bg-hover"
            onClick={() => navigate('/chat')}
          >
            返回对话
          </button>
        </div>
        <button
          type="button"
          className="mt-3 text-xs text-text-muted underline hover:text-text"
          onClick={() => setManualOpen((open) => !open)}
        >
          高级：手动输入项目 ID
        </button>
        <div className="mt-4 rounded-lg border border-border bg-surface p-4 text-left">
          <p className="mb-2 text-xs font-medium text-text-muted">单环节工具（无需初始化流水线）</p>
          <div className="flex flex-wrap gap-2">
            {(
              [
                { tool: 'review', label: '只审稿' },
                { tool: 'integrity', label: '只完整性检查' },
                { tool: 'citation', label: '只查引用' },
                { tool: 'outline', label: '只要大纲' },
              ] as const
            ).map(({ tool, label }) => (
              <button
                key={tool}
                type="button"
                className="rounded border border-border px-3 py-1.5 text-xs text-text hover:bg-bg-hover"
                onClick={() => navigate(`/research?tool=${tool}`)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        {manualOpen && (
          <div className="mt-2 flex items-center justify-center gap-2">
            <input
              className="min-w-0 flex-1 rounded border border-border bg-surface px-3 py-1.5 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
              placeholder="输入项目 ID（UUID）"
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  handleOpen();
                }
              }}
              disabled={loading}
            />
            <button
              className="shrink-0 rounded border border-border px-3 py-1.5 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
              onClick={handleOpen}
              disabled={loading || !projectId.trim()}
            >
              打开项目
            </button>
          </div>
        )}
      </div>
      <AddProjectDialog
        isOpen={addOpen}
        onClose={() => setAddOpen(false)}
        onSubmit={handleRegister}
      />
      {startStageFor ? (
        <StageSelectModal
          title="选择起始阶段"
          description={`项目「${startStageFor.project.name}」尚未初始化流水线。已有稿件或只想跑部分环节时，可选择更靠后的阶段；选定后可通过跳转/重开调整。`}
          hint="提示：已有论文稿可从「完整性自检」或「模拟审稿」起步，并在阶段内使用「导入已有稿件」。"
          confirmLabel="开始"
          recommendedStage={startStageFor.suggestion?.recommended_stage}
          materials={startStageFor.suggestion?.materials}
          gaps={startStageFor.suggestion?.gaps}
          defaultStage={startStageFor.suggestion?.recommended_stage ?? 'ideation'}
          onConfirm={(stage) => {
            const target = startStageFor.project;
            setStartStageFor(null);
            void openProject(target.id, stage);
          }}
          onClose={() => setStartStageFor(null)}
        />
      ) : null}
    </div>
  );
}

export default ResearchWorkspace;
