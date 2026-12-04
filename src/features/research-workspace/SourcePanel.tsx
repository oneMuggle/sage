/**
 * 工作区左侧导航栏（SourcePanel）。
 *
 * 三块内容：
 * - 阶段导航：点击回看已完成/当前阶段
 * - 按阶段切换的资源列表（文献库 / 章节大纲 / 提示）
 */

import { memo, useEffect } from 'react';

import { useResearchWorkspaceStore } from './researchWorkspaceStore';
import { PIPELINE_STAGES, type PipelineStageValue } from './types';

const STAGE_LABELS: Record<PipelineStageValue, string> = {
  ideation: '构思',
  literature: '文献调研',
  planning: '研究规划',
  writing: '论文写作',
  pre_integrity: '完整性自检',
  review: '模拟审稿',
  revision: '修订教练',
  post_integrity: '终检',
  finalize: '定稿导出',
};

function materialTitle(content: string): string {
  const firstLine = content
    .split('\n')
    .map((line) => line.replace(/^[#>\-*\s]+/, '').trim())
    .find((line) => line.length > 0);
  return (firstLine ?? '未命名资料').slice(0, 40);
}

export const SourcePanel = memo(function SourcePanel() {
  const pipelineState = useResearchWorkspaceStore((s) => s.pipelineState);
  const viewingStage = useResearchWorkspaceStore((s) => s.viewingStage);
  const setViewingStage = useResearchWorkspaceStore((s) => s.setViewingStage);
  const materials = useResearchWorkspaceStore((s) => s.materials);
  const materialsLoading = useResearchWorkspaceStore((s) => s.materialsLoading);
  const loadMaterials = useResearchWorkspaceStore((s) => s.loadMaterials);
  const outline = useResearchWorkspaceStore((s) => s.outline);

  const currentStage: PipelineStageValue = pipelineState?.current_stage ?? 'ideation';
  const activeStage = viewingStage ?? currentStage;
  const currentIdx = PIPELINE_STAGES.indexOf(currentStage);

  useEffect(() => {
    if (activeStage === 'literature' && materials.length === 0 && !materialsLoading) {
      void loadMaterials();
    }
  }, [activeStage, materials.length, materialsLoading, loadMaterials]);

  return (
    <aside className="flex w-[280px] shrink-0 flex-col border-r border-border bg-surface">
      <div className="border-b border-border p-3">
        <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-text-muted">
          阶段导航
        </h3>
        <ul className="space-y-0.5">
          {PIPELINE_STAGES.map((stage, idx) => {
            const clickable = idx <= currentIdx;
            const isActive = stage === activeStage;
            return (
              <li key={stage}>
                <button
                  className={`flex w-full items-center gap-2 rounded px-2 py-1 text-left text-xs ${
                    isActive
                      ? 'bg-primary/10 text-primary'
                      : clickable
                        ? 'text-text hover:bg-bg-hover'
                        : 'cursor-default text-text-muted'
                  }`}
                  disabled={!clickable}
                  onClick={() => setViewingStage(stage)}
                >
                  <span className="w-4 text-right text-text-muted">{idx + 1}</span>
                  {STAGE_LABELS[stage]}
                </button>
              </li>
            );
          })}
        </ul>
      </div>

      <div className="flex-1 overflow-y-auto p-3">
        {activeStage === 'literature' ? (
          <ResourceList
            title="文献库"
            empty="尚无文献资料"
            loading={materialsLoading && materials.length === 0}
            items={materials.map((m) => ({
              id: m.id,
              label: materialTitle(m.content),
              dimmed: !(m.enabled ?? true),
            }))}
          />
        ) : activeStage === 'planning' || activeStage === 'writing' ? (
          <ResourceList
            title="章节大纲"
            empty="尚未编排章节"
            items={outline.map((item) => ({
              id: item.id,
              label: `${'　'.repeat(item.level - 1)}${item.title}`,
            }))}
          />
        ) : (
          <p className="text-xs text-text-muted">{STAGE_LABELS[activeStage]}阶段暂无侧栏资源。</p>
        )}
      </div>
    </aside>
  );
});

function ResourceList({
  title,
  empty,
  loading,
  items,
}: {
  title: string;
  empty: string;
  loading?: boolean;
  items: Array<{ id: string; label: string; dimmed?: boolean }>;
}) {
  return (
    <div>
      <h3 className="mb-2 flex items-center justify-between text-xs font-medium uppercase tracking-wide text-text-muted">
        {title}
        <span className="font-normal normal-case">{items.length}</span>
      </h3>
      {loading ? (
        <p className="text-xs text-text-muted">加载中...</p>
      ) : items.length === 0 ? (
        <p className="text-xs text-text-muted">{empty}</p>
      ) : (
        <ul className="space-y-0.5">
          {items.map((item) => (
            <li
              key={item.id}
              className={`truncate rounded px-1 py-0.5 text-xs ${
                item.dimmed ? 'text-text-muted line-through' : 'text-text'
              }`}
              title={item.label}
            >
              {item.label}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
