/**
 * 科研流水线工作区容器。
 *
 * 全屏布局：
 * - 顶部 PipelineStepper（9 阶段进度条）
 * - 左侧 SourcePanel（可收起，文献/大纲导航）
 * - 右侧 Stage View（当前阶段交互界面）
 */

import { ArrowLeft, PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { memo, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { PipelineStepper } from './PipelineStepper';
import { SourcePanel } from './SourcePanel';
import { PassportPanel } from './components/PassportPanel';
import { PipelineProgress } from './components/PipelineProgress';
import { useResearchWorkspaceStore } from './researchWorkspaceStore';
import { StageView } from './stages/StageView';
import type { PipelineStageValue } from './types';

export const ResearchWorkspace = memo(function ResearchWorkspace() {
  const navigate = useNavigate();
  const pipelineState = useResearchWorkspaceStore((s) => s.pipelineState);
  const viewingStage = useResearchWorkspaceStore((s) => s.viewingStage);
  const sourcePanelOpen = useResearchWorkspaceStore((s) => s.sourcePanelOpen);
  const toggleSourcePanel = useResearchWorkspaceStore((s) => s.toggleSourcePanel);
  const loading = useResearchWorkspaceStore((s) => s.loading);
  const error = useResearchWorkspaceStore((s) => s.error);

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
  const [projectId, setProjectId] = useState('');

  const handleOpen = () => {
    const trimmed = projectId.trim();
    if (!trimmed) return;
    void openProject(trimmed);
  };

  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 bg-bg p-8">
      <div className="max-w-md text-center">
        <h1 className="mb-2 text-xl font-semibold text-text">科研流水线</h1>
        <p className="mb-6 text-sm text-text-muted">
          从选题构思到论文定稿，9 阶段流水线引导你的科研全过程。
        </p>
        {error && <p className="mb-4 rounded bg-error/5 p-2 text-sm text-error">{error}</p>}
        <input
          className="mb-3 w-full rounded border border-border bg-surface px-3 py-2 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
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
        <div className="flex gap-3 justify-center">
          <button
            className="rounded bg-primary px-4 py-2 text-sm text-white disabled:opacity-50"
            onClick={handleOpen}
            disabled={loading || !projectId.trim()}
          >
            {loading ? '加载中...' : '打开项目'}
          </button>
          <button
            className="rounded border border-border px-4 py-2 text-sm text-text hover:bg-bg-hover"
            onClick={() => navigate('/chat')}
          >
            返回对话
          </button>
        </div>
      </div>
    </div>
  );
}

export default ResearchWorkspace;
