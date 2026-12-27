/**
 * 向前跳转落点计算（与后端 checkpoints.jump_to_stage 同规则）。
 *
 * 当前阶段与目标之间（不含两端）若出现强制阶段（MANDATORY_STAGES），
 * 落点为最早的强制阶段（「mid-entry cannot skip」）；被跳过的非强制
 * 阶段由后端自动记为 skipped checkpoint。
 */

import { MANDATORY_STAGES } from './components/StageGateBar';
import { PIPELINE_STAGES, type PipelineStageValue } from './types';

export interface JumpPlan {
  landing: PipelineStageValue;
  skipped: PipelineStageValue[];
  clamped: boolean;
  /** 触发钳制的强制阶段（未钳制时为 null） */
  clampedBy: PipelineStageValue | null;
}

export function computeJumpLanding(
  current: PipelineStageValue,
  target: PipelineStageValue,
): JumpPlan {
  const curIdx = PIPELINE_STAGES.indexOf(current);
  const tgtIdx = PIPELINE_STAGES.indexOf(target);
  let landingIdx = tgtIdx;
  let clampedBy: PipelineStageValue | null = null;
  for (let i = curIdx + 1; i < tgtIdx; i++) {
    const stage = PIPELINE_STAGES[i];
    if (MANDATORY_STAGES.has(stage)) {
      landingIdx = i;
      clampedBy = stage;
      break;
    }
  }
  const skipped: PipelineStageValue[] = [];
  for (let i = curIdx + 1; i < landingIdx; i++) {
    skipped.push(PIPELINE_STAGES[i]);
  }
  return {
    landing: PIPELINE_STAGES[landingIdx],
    skipped,
    clamped: clampedBy !== null,
    clampedBy,
  };
}
