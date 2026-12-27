/**
 * StageSelectModal 测试：入口建议（推荐阶段徽标 + 素材/缺口列表 + 默认选中）。
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { StageSelectModal } from '../components/StageSelectModal';

describe('StageSelectModal 入口建议', () => {
  it('展示推荐素材与缺口，默认选中推荐阶段', () => {
    const onConfirm = vi.fn();
    render(
      <StageSelectModal
        title="选择起始阶段"
        description="d"
        onConfirm={onConfirm}
        onClose={vi.fn()}
        recommendedStage="writing"
        materials={[{ kind: 'planning_outline', label: '已有规划大纲（5 条）', detail: '' }]}
        gaps={[
          {
            code: 'missing_literature_pool',
            message: '未检测到文献池',
            backfill_stage: 'literature',
          },
        ]}
        defaultStage="writing"
      />,
    );

    expect(screen.getByText(/检测到 1 项素材，建议从「论文写作」进入/)).toBeInTheDocument();
    expect(screen.getByText(/已有规划大纲（5 条）/)).toBeInTheDocument();
    expect(screen.getByText(/⚠ 未检测到文献池/)).toBeInTheDocument();
    expect(screen.getByText('建议')).toBeInTheDocument();
    fireEvent.click(screen.getByText('开始'));
    expect(onConfirm).toHaveBeenCalledWith('writing');
  });

  it('无建议时默认选中 ideation', () => {
    const onConfirm = vi.fn();
    render(
      <StageSelectModal
        title="选择起始阶段"
        description="d"
        onConfirm={onConfirm}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText('默认')).toBeInTheDocument();
    fireEvent.click(screen.getByText('开始'));
    expect(onConfirm).toHaveBeenCalledWith('ideation');
  });
});
