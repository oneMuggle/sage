/**
 * PlanApprovalBar.mode-recommendation.test.tsx — 计划模式执行模式推荐 UI 测试。
 *
 * 2026-12-31 UI 去杂乱 P1 批次 B：ask_user 不再弹出 ExecutionModePicker 模态
 * 对话框（连同「任务复杂度 ambiguous」混排文案一起删除），改为在批准栏内
 * 联直接二选一（plan-mode-chooser）。
 *
 * 覆盖：
 * - recommendedMode=single/multi → 显示"推荐：X" + 下拉覆盖
 * - recommendedMode=null → 不显示推荐
 * - recommendedMode=ask_user → 内联 chooser 直接出现（无 dialog 弹窗）
 * - ask_user + 未选 → 批准按钮 disabled
 * - 点内联「单 agent（串行）」→ modeOverride 生效，批准按钮启用
 * - executionModeReasoning → 内联 plan-mode-reasoning 显示
 * - 新推荐到达 → modeOverride 重置（useEffect）
 */

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PlanApprovalBar, type PlanApprovalBarProps } from '../PlanApprovalBar';

afterEach(cleanup);

function makeProps(overrides: Partial<PlanApprovalBarProps> = {}): PlanApprovalBarProps {
  return {
    planApprovalFor: 'sess-1',
    currentSessionId: 'sess-1',
    clearPlanApproval: vi.fn(),
    messages: [],
    sendMessage: vi.fn().mockResolvedValue(undefined),
    preflightPhase: null,
    taskBoard: null,
    onCancelRun: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
}

function renderBar(overrides: Partial<PlanApprovalBarProps> = {}) {
  return render(<PlanApprovalBar {...makeProps(overrides)} />);
}

describe('PlanApprovalBar — mode recommendation UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('recommendedMode=single → 显示"推荐：单 agent（串行）" + 下拉', () => {
    renderBar({ recommendedExecutionMode: 'single' });
    expect(screen.getByTestId('plan-recommended-mode')).toHaveTextContent('推荐：单 agent（串行）');
    expect(screen.getByTestId('plan-mode-select')).toBeInTheDocument();
  });

  it('recommendedMode=multi → 显示"推荐：编排模式（并行）"', () => {
    renderBar({ recommendedExecutionMode: 'multi' });
    expect(screen.getByTestId('plan-recommended-mode')).toHaveTextContent('推荐：编排模式（并行）');
  });

  it('recommendedMode=null → 不显示推荐徽标和下拉', () => {
    renderBar({ recommendedExecutionMode: null });
    expect(screen.queryByTestId('plan-recommended-mode')).toBeNull();
    expect(screen.queryByTestId('plan-mode-select')).toBeNull();
  });

  it('recommendedMode=ask_user → 内联选择器直接出现，无模态弹窗', () => {
    renderBar({
      recommendedExecutionMode: 'ask_user',
      executionModeReasoning: '步骤多但依赖链不明确',
    });
    expect(screen.getByTestId('plan-mode-chooser')).toBeInTheDocument();
    expect(screen.getByTestId('plan-mode-choose-single')).toHaveTextContent('单 agent（串行）');
    expect(screen.getByTestId('plan-mode-choose-multi')).toHaveTextContent('编排模式（并行）');
    // 不再弹模态对话框，也没有可关闭/重开态
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('取消（保留 plan 待审阅）')).toBeNull();
    expect(screen.queryByTestId('plan-mode-select-open')).toBeNull();
    expect(screen.queryByTestId('plan-mode-pending')).toBeNull();
    expect(screen.queryByText(/ambiguous/)).toBeNull();
  });

  it('executionModeReasoning → 内联显示在批准栏下方', () => {
    renderBar({
      recommendedExecutionMode: 'ask_user',
      executionModeReasoning: '步骤多但依赖链不明确',
    });
    const reasoning = screen.getByTestId('plan-mode-reasoning');
    expect(reasoning).toHaveTextContent('步骤多但依赖链不明确');
  });

  it('ask_user 无 reasoning → 不渲染 plan-mode-reasoning', () => {
    renderBar({ recommendedExecutionMode: 'ask_user' });
    expect(screen.queryByTestId('plan-mode-reasoning')).toBeNull();
  });

  it('ask_user + 未选 → 批准按钮 disabled', () => {
    renderBar({ recommendedExecutionMode: 'ask_user' });
    const approveBtn = screen.getByTestId('plan-approve');
    const orchBtn = screen.getByTestId('plan-approve-orch');
    expect(approveBtn).toBeDisabled();
    expect(orchBtn).toBeDisabled();
  });

  it('ask_user + 点内联「单 agent（串行）」→ 批准按钮启用', () => {
    renderBar({ recommendedExecutionMode: 'ask_user' });
    fireEvent.click(screen.getByTestId('plan-mode-choose-single'));
    expect(screen.getByTestId('plan-approve')).not.toBeDisabled();
    expect(screen.getByTestId('plan-approve-orch')).not.toBeDisabled();
  });

  it('ask_user + 点内联「编排模式（并行）」→ 批准按钮启用且模式生效', () => {
    renderBar({ recommendedExecutionMode: 'ask_user' });
    fireEvent.click(screen.getByTestId('plan-mode-choose-multi'));
    expect(screen.getByTestId('plan-approve')).not.toBeDisabled();
    expect(screen.getByTestId('plan-approve-orch')).not.toBeDisabled();
  });

  it('single/multi → 批准按钮始终启用（无需选择）', () => {
    renderBar({ recommendedExecutionMode: 'single' });
    expect(screen.getByTestId('plan-approve')).not.toBeDisabled();
    expect(screen.getByTestId('plan-approve-orch')).not.toBeDisabled();
    expect(screen.queryByTestId('plan-mode-chooser')).toBeNull();
  });

  it('推荐覆盖时，下拉可强制选 single/multi', () => {
    renderBar({ recommendedExecutionMode: 'multi' });
    const select = screen.getByTestId('plan-mode-select');
    fireEvent.change(select, { target: { value: 'single' } });
    expect(screen.getByTestId('plan-approve')).not.toBeDisabled();
  });

  it('新推荐到达 → modeOverride 重置（ask_user 重新要求选择）', () => {
    const { rerender } = renderBar({ recommendedExecutionMode: 'ask_user' });
    fireEvent.click(screen.getByTestId('plan-mode-choose-single'));
    expect(screen.getByTestId('plan-approve')).not.toBeDisabled();
    // 新一轮推荐到达（值变化触发 useEffect 重置 override）
    rerender(<PlanApprovalBar {...makeProps({ recommendedExecutionMode: 'multi' })} />);
    expect(screen.queryByTestId('plan-mode-chooser')).toBeNull();
    rerender(<PlanApprovalBar {...makeProps({ recommendedExecutionMode: 'ask_user' })} />);
    // override 已被重置 → chooser 出现、批准按钮回到 disabled
    expect(screen.getByTestId('plan-mode-chooser')).toBeInTheDocument();
    expect(screen.getByTestId('plan-approve')).toBeDisabled();
  });
});
