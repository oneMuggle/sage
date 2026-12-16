/**
 * CreateGoalModal 交互回归测试 —— 覆盖「点击创建按钮无响应」缺陷。
 *
 * 背景：footer 的「创建」按钮 onClick 曾写成 `() => void handleSubmit`
 * （只引用不调用），且按钮位于 <form> 之外、无原生提交兜底，点击完全无响应。
 * 此前的测试只覆盖审计辅助函数，无法发现该类交互失效。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { createMock } = vi.hoisted(() => ({ createMock: vi.fn() }));

vi.mock('../../../entities/autonomous-goals/goalStore', () => ({
  useGoalStore: (selector: (state: { create: typeof createMock }) => unknown) =>
    selector({ create: createMock }),
}));

import type { Goal } from '../../../entities/autonomous-goals/types';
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

const EXPECTED_INPUT = {
  name: '重构认证模块',
  description: '把旧的认证逻辑重构掉',
  time_window: { off_peak_start: '22:00', off_peak_end: '06:00' },
  budget: { max_rounds: 10, max_hours: 8 },
  trigger_mode: 'immediate',
  execution_conditions: [],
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

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

describe('CreateGoalModal 创建按钮交互', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('点击「创建」按钮提交表单、调用 create 并关闭弹窗', async () => {
    const pending = deferred<Goal>();
    createMock.mockReturnValue(pending.promise);
    const { onClose } = renderModal();
    fillRequiredFields();

    fireEvent.click(screen.getByRole('button', { name: '创建' }));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    expect(createMock).toHaveBeenCalledWith(EXPECTED_INPUT);
    // in-flight：按钮禁用并显示「创建中...」，防止重复提交
    expect(screen.getByRole('button', { name: '创建中...' })).toBeDisabled();

    pending.resolve(SYNTHETIC_GOAL);
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('名称为空时回车提交展示内联校验错误且不调用 create', async () => {
    const { form } = renderModal();

    fireEvent.submit(form);

    expect(await screen.findByRole('alert')).toHaveTextContent('请填写目标名称和描述');
    expect(createMock).not.toHaveBeenCalled();
  });

  it('表单回车提交与按钮点击共用同一路径', async () => {
    createMock.mockResolvedValue(SYNTHETIC_GOAL);
    const { onClose, form } = renderModal();
    fillRequiredFields();

    fireEvent.submit(form);

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    expect(createMock).toHaveBeenCalledWith(EXPECTED_INPUT);
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('提交进行中重复提交不会创建多个目标', async () => {
    const pending = deferred<Goal>();
    createMock.mockReturnValue(pending.promise);
    const { form } = renderModal();
    fillRequiredFields();

    fireEvent.click(screen.getByRole('button', { name: '创建' }));
    fireEvent.submit(form);
    fireEvent.submit(form);

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    pending.resolve(SYNTHETIC_GOAL);
    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
  });

  it('选择闲时执行且未添加条件时提交默认空闲与时间窗口条件', async () => {
    createMock.mockResolvedValue({ ...SYNTHETIC_GOAL, trigger_mode: 'conditional' });
    const { onClose } = renderModal();
    fillRequiredFields();
    fireEvent.click(screen.getByRole('radio', { name: '闲时执行' }));
    fireEvent.click(screen.getByRole('button', { name: '创建' }));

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
    fireEvent.click(screen.getByRole('button', { name: '创建' }));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    expect(createMock).toHaveBeenCalledWith(
      expect.objectContaining({
        trigger_mode: 'conditional',
        execution_conditions: [{ type: 'manual', params: {} }],
      }),
    );
  });

  it('名称或描述为空时「创建」按钮保持禁用', () => {
    renderModal();

    expect(screen.getByRole('button', { name: '创建' })).toBeDisabled();
  });

  it('创建失败时展示错误信息且不关闭弹窗', async () => {
    createMock.mockRejectedValue(new Error('后端不可用'));
    const { onClose } = renderModal();
    fillRequiredFields();

    fireEvent.click(screen.getByRole('button', { name: '创建' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('后端不可用');
    expect(onClose).not.toHaveBeenCalled();
    // 按钮恢复可用，允许用户重试
    expect(screen.getByRole('button', { name: '创建' })).toBeEnabled();
  });
});
