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
import { useResearchWorkspaceStore } from './researchWorkspaceStore';
import { StageView } from './stages/StageView';
import { PIPELINE_STAGES, type PipelineStageValue } from './types';

export const ResearchWorkspace = memo(function ResearchWorkspace() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const pipelineState = useResearchWorkspaceStore((s) => s.pipelineState);
  const viewingStage = useResearchWorkspaceStore((s) => s.viewingStage);
  const sourcePanelOpen = useResearchWorkspaceStore((s) => s.sourcePanelOpen);
  const toggleSourcePanel = useResearchWorkspaceStore((s) => s.toggleSourcePanel);
  const loading = useResearchWorkspaceStore((s) => s.loading);
  const error = useResearchWorkspaceStore((s) => s.error);
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const openProject = useResearchWorkspaceStore((s) => s.openProject);
  const autoOpenedRef = useRef<string | null>(null);

  // 深链：/research?project=<id>[&stage=<stage>] 直接打开项目（可指定起始阶段）。
  useEffect(() => {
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
  }, [searchParams, pipelineState, loading, activeProjectId, openProject]);

  const activeStage: PipelineStageValue =
    viewingStage ?? pipelineState?.current_stage ?? 'ideation';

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
        <button
          className="rounded p-1 text-text-muted hover:bg-bg-hover hover:text-text"
          onClick={toggleSourcePanel}
          title={sourcePanelOpen ? '收起侧栏' : '展开侧栏'}
        >
          {sourcePanelOpen ? <PanelLeftClose size={16} /> : <PanelLeftOpen size={16} />}
        </button>
      </div>

      {/* Pipeline Stepper */}
      <PipelineStepper />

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
          <div className="flex-1 overflow-y-auto">
            <StageView stage={activeStage} />
          </div>
        </main>
      </div>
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
  const [startStageFor, setStartStageFor] = useState<ProjectSummary | null>(null);
  const [startStage, setStartStage] = useState<PipelineStageValue>('ideation');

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
      setStartStage('ideation');
      setStartStageFor(project);
    }
  };

  const confirmStartStage = () => {
    if (!startStageFor) return;
    const target = startStageFor;
    setStartStageFor(null);
    void openProject(target.id, startStage);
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
      project.path.toLowerCase().includes(normalizedQuery),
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
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-overlay p-4">
          <div className="w-full max-w-md rounded-xl border border-line bg-bg p-5 shadow-xl">
            <h2 className="mb-1 text-sm font-medium text-text">选择起始阶段</h2>
            <p className="mb-3 text-xs text-text-muted">
              项目「{startStageFor.name}
              」尚未初始化流水线。已有稿件或只想跑部分环节时，可选择更靠后的阶段；选定后不可回退。
            </p>
            <div className="mb-4 grid grid-cols-1 gap-1">
              {PIPELINE_STAGES.map((stage) => (
                <button
                  key={stage}
                  type="button"
                  className={`flex items-center justify-between rounded border px-3 py-1.5 text-left text-sm ${
                    startStage === stage
                      ? 'border-primary bg-primary/10 text-primary'
                      : 'border-border text-text hover:bg-bg-hover'
                  }`}
                  onClick={() => setStartStage(stage)}
                >
                  <span>{STAGE_NAMES[stage]}</span>
                  {stage === 'ideation' ? (
                    <span className="text-xs text-text-muted">默认</span>
                  ) : null}
                </button>
              ))}
            </div>
            <p className="mb-4 text-xs text-text-muted">
              提示：已有论文稿可从「完整性自检」或「模拟审稿」起步，并在阶段内使用「导入已有稿件」。
            </p>
            <div className="flex justify-end gap-2">
              <button
                className="rounded border border-border px-3 py-1.5 text-sm text-text hover:bg-bg-hover"
                onClick={() => setStartStageFor(null)}
              >
                取消
              </button>
              <button
                className="rounded bg-primary px-3 py-1.5 text-sm text-white"
                onClick={confirmStartStage}
              >
                开始
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export default ResearchWorkspace;
