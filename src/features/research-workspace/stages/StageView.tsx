/**
 * 阶段视图分发：按当前阶段渲染对应组件，尚未实现的阶段降级为占位视图。
 */

import { memo, type ComponentType } from 'react';

import { StagePlaceholder } from '../StagePlaceholder';
import type { PipelineStageValue } from '../types';

import { FinalizeStage } from './FinalizeStage';
import { IdeationStage } from './IdeationStage';
import { LiteratureStage } from './LiteratureStage';
import { PlanningStage } from './PlanningStage';
import { PostIntegrityStage } from './PostIntegrityStage';
import { PreIntegrityStage } from './PreIntegrityStage';
import { ReviewStage } from './ReviewStage';
import { RevisionStage } from './RevisionStage';
import { WritingStage } from './WritingStage';

const STAGE_COMPONENTS: Partial<Record<PipelineStageValue, ComponentType>> = {
  ideation: IdeationStage,
  literature: LiteratureStage,
  planning: PlanningStage,
  writing: WritingStage,
  pre_integrity: PreIntegrityStage,
  review: ReviewStage,
  revision: RevisionStage,
  post_integrity: PostIntegrityStage,
  finalize: FinalizeStage,
};

export const StageView = memo(function StageView({ stage }: { stage: PipelineStageValue }) {
  const StageComponent = STAGE_COMPONENTS[stage];
  if (!StageComponent) {
    return <StagePlaceholder stage={stage} />;
  }
  return <StageComponent />;
});
