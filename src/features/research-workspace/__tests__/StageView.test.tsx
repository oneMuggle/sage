/**
 * StageView 测试：9 个阶段按枚举分发到对应组件；StagePlaceholder 文案。
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { StagePlaceholder } from '../StagePlaceholder';
import { StageView } from '../stages/StageView';
import { PIPELINE_STAGES } from '../types';

vi.mock('../stages/IdeationStage', () => ({
  IdeationStage: () => <div>stage:ideation</div>,
}));
vi.mock('../stages/LiteratureStage', () => ({
  LiteratureStage: () => <div>stage:literature</div>,
}));
vi.mock('../stages/PlanningStage', () => ({
  PlanningStage: () => <div>stage:planning</div>,
}));
vi.mock('../stages/WritingStage', () => ({
  WritingStage: () => <div>stage:writing</div>,
}));
vi.mock('../stages/PreIntegrityStage', () => ({
  PreIntegrityStage: () => <div>stage:pre_integrity</div>,
}));
vi.mock('../stages/ReviewStage', () => ({
  ReviewStage: () => <div>stage:review</div>,
}));
vi.mock('../stages/RevisionStage', () => ({
  RevisionStage: () => <div>stage:revision</div>,
}));
vi.mock('../stages/PostIntegrityStage', () => ({
  PostIntegrityStage: () => <div>stage:post_integrity</div>,
}));
vi.mock('../stages/FinalizeStage', () => ({
  FinalizeStage: () => <div>stage:finalize</div>,
}));

describe('StageView', () => {
  it.each(PIPELINE_STAGES)('阶段 %s 分发到对应组件', (stage) => {
    render(<StageView stage={stage} />);
    expect(screen.getByText(`stage:${stage}`)).toBeInTheDocument();
  });

  it('StagePlaceholder 展示阶段中文名与后续里程碑提示', () => {
    render(<StagePlaceholder stage="review" />);

    expect(screen.getByText('模拟审稿')).toBeInTheDocument();
    expect(screen.getByText('此阶段的交互界面将在后续里程碑中实现')).toBeInTheDocument();
  });
});
