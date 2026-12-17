/**
 * 单环节工具页：不初始化/不推进 9 阶段流水线，单独运行
 * 模拟审稿 / 完整性检查 / 引用检查 / 生成大纲 / 事实核查 / 双语摘要 / 审稿校准。
 *
 * 路由：/research?tool=review|integrity|citation|outline|fact-check|bilingual-abstract|review-calibration[&project=<id>]
 */

import { ArrowLeft } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';

import { projectApi, type ProjectSummary } from '../../../shared/api';

import { BilingualAbstractTool } from './BilingualAbstractTool';
import { CitationTool } from './CitationTool';
import { FactCheckTool } from './FactCheckTool';
import { IntegrityTool } from './IntegrityTool';
import { OutlineTool } from './OutlineTool';
import { ReviewCalibrationTool } from './ReviewCalibrationTool';
import { ReviewTool } from './ReviewTool';

export const STANDALONE_TOOLS = [
  'review',
  'integrity',
  'citation',
  'outline',
  'fact-check',
  'bilingual-abstract',
  'review-calibration',
] as const;
export type StandaloneToolId = (typeof STANDALONE_TOOLS)[number];

// eslint-disable-next-line react-refresh/only-export-components
export function isStandaloneToolId(value: string | null): value is StandaloneToolId {
  return value != null && (STANDALONE_TOOLS as readonly string[]).includes(value);
}

const TOOL_TABS: Array<{ id: StandaloneToolId; label: string }> = [
  { id: 'review', label: '模拟审稿' },
  { id: 'integrity', label: '完整性检查' },
  { id: 'citation', label: '引用检查' },
  { id: 'outline', label: '生成大纲' },
  { id: 'fact-check', label: '事实核查' },
  { id: 'bilingual-abstract', label: '双语摘要' },
  { id: 'review-calibration', label: '审稿校准' },
];

export function StandaloneToolPage({ tool }: { tool: StandaloneToolId }) {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState(() => searchParams.get('project')?.trim() ?? '');

  useEffect(() => {
    let cancelled = false;
    projectApi
      .list()
      .then((list) => {
        if (!cancelled) setProjects(list);
      })
      .catch(() => {
        /* 项目列表仅用于文献池选择，失败时静默降级 */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const selectTool = useCallback(
    (next: StandaloneToolId) => {
      const params = new URLSearchParams(searchParams);
      params.set('tool', next);
      setSearchParams(params);
    },
    [searchParams, setSearchParams],
  );

  const selectProject = useCallback(
    (next: string) => {
      setProjectId(next);
      const params = new URLSearchParams(searchParams);
      params.set('tool', tool);
      if (next) params.set('project', next);
      else params.delete('project');
      setSearchParams(params);
    },
    [searchParams, setSearchParams, tool],
  );

  const poolProjectId = projectId || null;

  return (
    <div className="flex h-full flex-col bg-bg">
      <div className="flex h-10 items-center gap-2 border-b border-border bg-surface px-3">
        <button
          className="rounded p-1 text-text-muted hover:bg-bg-hover hover:text-text"
          onClick={() => navigate('/research')}
          title="返回科研工作区"
        >
          <ArrowLeft size={16} />
        </button>
        <span className="text-sm font-medium text-text">单环节工具</span>
        <span className="text-xs text-text-muted">无需初始化流水线，单独运行某一环节</span>
      </div>
      <div className="flex flex-wrap items-center gap-1 border-b border-border bg-surface px-3 py-1.5">
        {TOOL_TABS.map((tab) => (
          <button
            key={tab.id}
            type="button"
            className={`rounded px-2.5 py-1 text-xs ${
              tool === tab.id
                ? 'bg-primary/15 font-medium text-primary'
                : 'text-text-muted hover:bg-bg-hover hover:text-text'
            }`}
            onClick={() => selectTool(tab.id)}
          >
            {tab.label}
          </button>
        ))}
        <div className="flex-1" />
        <label className="flex items-center gap-1.5 text-xs text-text-muted">
          文献池项目
          <select
            className="max-w-56 rounded border border-border bg-bg-subtle px-2 py-1 text-xs text-text focus:outline-none focus:ring-1 focus:ring-primary"
            value={projectId}
            onChange={(event) => selectProject(event.target.value)}
          >
            <option value="">不关联项目（不校验文献池）</option>
            {projects.map((project) => (
              <option key={project.id} value={project.id}>
                {project.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="flex-1 overflow-y-auto">
        {tool === 'review' && <ReviewTool projectId={poolProjectId} />}
        {tool === 'integrity' && <IntegrityTool projectId={poolProjectId} />}
        {tool === 'citation' && <CitationTool projectId={poolProjectId} />}
        {tool === 'outline' && <OutlineTool projectId={poolProjectId} />}
        {tool === 'fact-check' && <FactCheckTool projectId={poolProjectId} />}
        {tool === 'bilingual-abstract' && <BilingualAbstractTool />}
        {tool === 'review-calibration' && <ReviewCalibrationTool />}
      </div>
    </div>
  );
}
