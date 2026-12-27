/**
 * 9 阶段流水线进度条。
 *
 * 横排圆点 + 连接线。当前阶段高亮，已完成阶段打勾，
 * 点击已确认阶段可回看（setViewingStage）。
 */

import { memo } from 'react';

import { useResearchWorkspaceStore } from './researchWorkspaceStore';
import { PIPELINE_STAGES, type PipelineStageValue } from './types';

const STAGE_LABELS: Record<PipelineStageValue, string> = {
  ideation: '构思',
  literature: '文献',
  planning: '规划',
  writing: '写作',
  pre_integrity: '自检',
  review: '审稿',
  revision: '修订',
  post_integrity: '终检',
  finalize: '定稿',
};

function stageIndex(stage: PipelineStageValue): number {
  return PIPELINE_STAGES.indexOf(stage);
}

interface PipelineStepperProps {
  /** 未来阶段点击（向前跳转换入口）。仅 active 状态且提供回调时可点。 */
  onFutureStageClick?: (stage: PipelineStageValue) => void;
}

export const PipelineStepper = memo(function PipelineStepper({
  onFutureStageClick,
}: PipelineStepperProps) {
  const pipelineState = useResearchWorkspaceStore((s) => s.pipelineState);
  const viewingStage = useResearchWorkspaceStore((s) => s.viewingStage);
  const setViewingStage = useResearchWorkspaceStore((s) => s.setViewingStage);

  if (!pipelineState) {
    return (
      <div className="flex h-12 items-center justify-center border-b border-border bg-surface">
        <span className="text-sm text-text-muted">未初始化流水线</span>
      </div>
    );
  }

  const currentIdx = stageIndex(pipelineState.current_stage);
  const activeIdx = viewingStage ? stageIndex(viewingStage) : currentIdx;
  const canJumpForward = Boolean(onFutureStageClick) && pipelineState.status === 'active';

  return (
    <div className="flex h-12 items-center gap-1 border-b border-border bg-surface px-4">
      {PIPELINE_STAGES.map((stage, idx) => {
        const isCompleted = idx < currentIdx;
        const isCurrent = idx === currentIdx;
        const isActive = idx === activeIdx;
        const isFutureJump = idx > currentIdx && canJumpForward;
        const isClickable = idx <= currentIdx || isFutureJump;

        return (
          <div key={stage} className="flex items-center gap-1">
            <button
              className={`flex items-center gap-1 rounded px-2 py-1 text-xs transition-colors ${
                isActive
                  ? 'bg-primary/10 text-primary font-medium'
                  : isCompleted
                    ? 'text-success hover:bg-success/10'
                    : isCurrent
                      ? 'text-primary'
                      : 'text-text-muted'
              } ${isClickable ? 'cursor-pointer' : 'cursor-default'}`}
              disabled={!isClickable}
              onClick={() => {
                if (idx <= currentIdx) {
                  setViewingStage(stage);
                } else if (isFutureJump && onFutureStageClick) {
                  onFutureStageClick(stage);
                }
              }}
              title={isFutureJump ? `跳转到「${STAGE_LABELS[stage]}」` : STAGE_LABELS[stage]}
            >
              <span
                className={`flex h-5 w-5 items-center justify-center rounded-full text-ui-xs ${
                  isCompleted
                    ? 'bg-success text-white'
                    : isCurrent
                      ? 'bg-primary text-white'
                      : 'bg-border text-text-muted'
                }`}
              >
                {isCompleted ? '✓' : idx + 1}
              </span>
              <span className="hidden sm:inline">{STAGE_LABELS[stage]}</span>
            </button>
            {idx < PIPELINE_STAGES.length - 1 && (
              <div className={`h-px w-4 ${idx < currentIdx ? 'bg-success' : 'bg-border'}`} />
            )}
          </div>
        );
      })}
    </div>
  );
});
