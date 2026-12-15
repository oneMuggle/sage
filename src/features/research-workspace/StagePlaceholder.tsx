/**
 * 阶段占位视图 — M3/M4 各阶段组件落地前使用。
 */

import type { PipelineStageValue } from './types';

// eslint-disable-next-line react-refresh/only-export-components
export const STAGE_NAMES: Record<PipelineStageValue, string> = {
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

export function StagePlaceholder({ stage }: { stage: PipelineStageValue }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-8">
      <div className="rounded-lg border border-border bg-surface p-6 text-center">
        <h2 className="mb-2 text-lg font-medium text-text">{STAGE_NAMES[stage]}</h2>
        <p className="text-sm text-text-muted">此阶段的交互界面将在后续里程碑中实现</p>
      </div>
    </div>
  );
}
