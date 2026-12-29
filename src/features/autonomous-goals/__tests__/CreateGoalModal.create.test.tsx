/**
 * CreateGoalModal 交互回归测试（v56 两步化：表单 → 预览确认 → 创建）。
 *
 * 背景：footer 按钮位于 <form> 之外（Modal footer 插槽），点击与回车必须
 * 共用同一入口；v56 起先调 previewGoalProposal 展示「实施计划/检查点/门禁」
 * 预览，用户点「确认创建」才真正创建目标（先确认后执行）。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { createMock, previewMock } = vi.hoisted(() => ({
  createMock: vi.fn(),
  previewMock: vi.fn(),
}));

vi.mock('../../../entities/autonomous-goals/goalStore', () => ({
  useGoalStore: (selector: (state: { create: typeof createMock }) => unknown) =>
    selector({ create: createMock }),
}));

vi.mock('../../../entities/autonomous-goals/goalApi', () => ({
  previewGoalProposal: previewMock,
}));

import type { Goal, ProposalPreviewResponse } from '../../../entities/autonomous-goals/types';
import { CreateGoalModal } from '../CreateGoalModal';

const SYNTHETIC_GOAL: Goal = {
  id: 'g1',
  name: '重构认证模块',
  description: '把旧的认证逻辑重构掉',
  status: 'pending',
  session_id: null,
  time_window: {
    off_peak_start: '22:00',
    off_peak_end: '06:00',
    weekends_off_peak: true,
    holidays: [],
    min_pricing_tier: 'tier-3',
    timezone: 'Asia/Shanghai',
  },
  budget: {
    max_rounds: 10,
    max_hours: 8,
    max_tokens: 100000,
    stop_on_failure: false,
  },
  checkpoints: [],
  current_round: 0,
  created_at: '2026-12-13T00:00:00+00:00',
  started_at: null,
  completed_at: null,
  total_tokens_used: 0,
  completion_percentage: 0,
  degradation_level: 'none',
  last_error: null,
  trigger_mode: 'immediate',
  execution_conditions: [],
  revision: 1,
  boot_id: 'boot-1',
  status_reason: null,
  wait_on: null,
  quality_gates: [],
};

const SYNTHETIC_PREVIEW: ProposalPreviewResponse = {
  warnings: [],
  checkpoints: [],
  quality_gates: [],
  plan: [],
  within_window_now: true,
  next_window_start: null,
  trigger_mode: 'immediate',
  require_acceptance: true,
};

const EXPECTED_INPUT = {
  name: '重构认证模块',
  description: '把旧的认证逻辑重构掉',
  time_window: { off_peak_start: '22:00', off_peak_end: '06:00' },
  budget: {
    max_rounds: 10,
    max_hours: 8,
    max_tokens: 1_000_000,
    stop_on_failure: false,
  },
  trigger_mode: 'immediate',
  execution_conditions: [],
  require_acceptance: true,
};

function renderModal() {
  const onClose = vi.fn();
  render(<CreateGoalModal isOpen onClose={onClose} />);
  // headlessui Dialog 走 Portal 渲染到 document.body，container 内拿不到 form
  return { onClose, form: document.querySelector('form') as HTMLFormElement };
}

function fillRequiredFields() {
  fireEvent.change(screen.getByPlaceholderText('例如：重构认证模块'), {
    target: { value: '重构认证模块' },
  });
  fireEvent.change(screen.getByPlaceholderText('详细描述要完成的目标...'), {
    target: { value: '把旧的认证逻辑重构掉' },
  });
}

/** 第一步 → 第二步：点击「下一步：预览确认」并等待预览完成。 */
async function goToPreview() {
  fireEvent.click(screen.getByRole('button', { name: '下一步：预览确认' }));
  await screen.findByRole('button', { name: '确认创建' });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

describe('CreateGoalModal 两步化创建交互', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    previewMock.mockResolvedValue(SYNTHETIC_PREVIEW);
  });

  it('表单 → 预览 → 确认创建：调用 create 并关闭弹窗', async () => {
    const pending = deferred<Goal>();
    createMock.mockReturnValue(pending.promise);
    const { onClose } = renderModal();
    fillRequiredFields();

    await goToPreview();
    expect(previewMock).toHaveBeenCalledTimes(1);
    expect(previewMock).toHaveBeenCalledWith({
      ...EXPECTED_INPUT,
      generate_plan: true,
      generate_checkpoints: false,
    });

    fireEvent.click(screen.getByRole('button', { name: '确认创建' }));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    expect(createMock).toHaveBeenCalledWith(EXPECTED_INPUT);
    // in-flight：按钮禁用并显示「创建中...」，防止重复提交
    expect(screen.getByRole('button', { name: '创建中...' })).toBeDisabled();

    pending.resolve(SYNTHETIC_GOAL);
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('预览返回的检查点随创建一并提交', async () => {
    previewMock.mockResolvedValue({
      ...SYNTHETIC_PREVIEW,
      checkpoints: [
        {
          id: 'cp_1',
          type: 'command',
          description: 'pytest 通过',
          file_path: null,
          verification_command: 'pytest -q',
          expected_pattern: null,
          verified: false,
          weight: 1,
        },
      ],
    });
    createMock.mockResolvedValue(SYNTHETIC_GOAL);
    renderModal();
    fillRequiredFields();

    await goToPreview();
    expect(screen.getByText(/pytest 通过/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '确认创建' }));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    expect(createMock).toHaveBeenCalledWith({
      ...EXPECTED_INPUT,
      checkpoints: [
        {
          id: 'cp_1',
          type: 'command',
          description: 'pytest 通过',
          verification_command: 'pytest -q',
          file_path: null,
          expected_pattern: null,
          weight: 1,
        },
      ],
    });
  });

  it('名称为空时回车提交展示内联校验错误且不调用预览', async () => {
    const { form } = renderModal();

    fireEvent.submit(form);

    expect(await screen.findByRole('alert')).toHaveTextContent('请填写目标名称和描述');
    expect(previewMock).not.toHaveBeenCalled();
    expect(createMock).not.toHaveBeenCalled();
  });

  it('表单回车提交与按钮点击共用同一路径（先进预览）', async () => {
    const { form } = renderModal();
    fillRequiredFields();

    fireEvent.submit(form);

    await waitFor(() => expect(previewMock).toHaveBeenCalledTimes(1));
    await screen.findByRole('button', { name: '确认创建' });
  });

  it('确认创建进行中重复点击不会创建多个目标', async () => {
    const pending = deferred<Goal>();
    createMock.mockReturnValue(pending.promise);
    renderModal();
    fillRequiredFields();
    await goToPreview();

    const confirmBtn = screen.getByRole('button', { name: '确认创建' });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    pending.resolve(SYNTHETIC_GOAL);
    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
  });

  it('选择闲时执行且未添加条件时提交默认空闲与时间窗口条件', async () => {
    createMock.mockResolvedValue({ ...SYNTHETIC_GOAL, trigger_mode: 'conditional' });
    const { onClose } = renderModal();
    fillRequiredFields();
    fireEvent.click(screen.getByRole('radio', { name: '闲时执行' }));
    await goToPreview();
    fireEvent.click(screen.getByRole('button', { name: '确认创建' }));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    expect(createMock).toHaveBeenCalledWith({
      ...EXPECTED_INPUT,
      trigger_mode: 'conditional',
      execution_conditions: [
        { type: 'idle', params: { min_idle_minutes: 15 } },
        {
          type: 'time_window',
          params: { start: '22:00', end: '06:00' },
        },
      ],
    });
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('手工添加条件后按原条件提交，不叠加默认条件', async () => {
    createMock.mockResolvedValue({ ...SYNTHETIC_GOAL, trigger_mode: 'conditional' });
    renderModal();
    fillRequiredFields();
    fireEvent.click(screen.getByRole('radio', { name: '闲时执行' }));
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'manual' } });
    await goToPreview();
    fireEvent.click(screen.getByRole('button', { name: '确认创建' }));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    expect(createMock).toHaveBeenCalledWith(
      expect.objectContaining({
        trigger_mode: 'conditional',
        execution_conditions: [{ type: 'manual', params: {} }],
      }),
    );
  });

  it('名称或描述为空时「下一步」按钮保持禁用', () => {
    renderModal();

    expect(screen.getByRole('button', { name: '下一步：预览确认' })).toBeDisabled();
  });

  it('创建失败时展示错误信息且不关闭弹窗', async () => {
    createMock.mockRejectedValue(new Error('后端不可用'));
    const { onClose } = renderModal();
    fillRequiredFields();

    await goToPreview();
    fireEvent.click(screen.getByRole('button', { name: '确认创建' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('后端不可用');
    expect(onClose).not.toHaveBeenCalled();
    // 按钮恢复可用，允许用户重试
    expect(screen.getByRole('button', { name: '确认创建' })).toBeEnabled();
  });
});
