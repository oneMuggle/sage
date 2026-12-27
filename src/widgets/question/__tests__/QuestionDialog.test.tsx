/**
 * QuestionDialog — M2 part B: AskUserQuestion 提问模态框渲染 + 应答行为测试。
 *
 * 策略（与 ApprovalDialog.test.tsx 同约定）:
 *   - mock desktopInvoke.invoke，验证 questions_answer 的调用参数与 store 清理。
 *   - mock sonner.toast，验证 ok=false / 抛错时的错误暴露。
 *   - 用 useQuestionState.setState 直接灌入提问。
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useQuestionState } from '../../../entities/question/questionState';
import type { UserQuestion } from '../../../shared/api';
import { I18nProvider } from '../../../shared/lib/i18n';
import {
  formatQuestionDialogJson,
  formatQuestionDialogMarkdown,
  QuestionDialog,
} from '../QuestionDialog';

const invokeMock = vi.fn();
vi.mock('../../../shared/api/desktopInvoke', () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

const toastErrorMock = vi.fn();
const toastSuccessMock = vi.fn();
vi.mock('sonner', () => ({
  toast: {
    error: (...args: unknown[]) => toastErrorMock(...args),
    success: (...args: unknown[]) => toastSuccessMock(...args),
  },
}));

function makeQuestion(overrides: Partial<UserQuestion> = {}): UserQuestion {
  return {
    request_id: 'q-42',
    question: '选择输出格式?',
    header: '输出格式',
    options: [
      { label: 'Markdown', description: '纯文本报告' },
      { label: 'PDF', description: '排版文档' },
    ],
    multi_select: false,
    created_at: Date.now() / 1000 - 61, // 2026-12-27: 越过 60s 隐藏宽限（倒计时可见）
    ...overrides,
  };
}

function renderDialog(): ReturnType<typeof render> {
  return render(
    <I18nProvider>
      <QuestionDialog />
    </I18nProvider>,
  );
}

function seedQuestion(overrides: Partial<UserQuestion> = {}): UserQuestion {
  const q = makeQuestion(overrides);
  useQuestionState.getState().setFromEvent(q);
  return q;
}

function optionInput(index: number): HTMLInputElement {
  const label = screen.getByTestId(`question-option-${index}`);
  return label.querySelector('input') as HTMLInputElement;
}

beforeEach(() => {
  invokeMock.mockReset();
  toastErrorMock.mockReset();
  toastSuccessMock.mockReset();
  invokeMock.mockResolvedValue({ ok: true });
  useQuestionState.setState({
    currentQuestion: null,
    pendingBySession: {},
    batchBySession: {},
    snoozedIds: {},
  });
});

describe('QuestionDialog', () => {
  it('renders nothing when no question is pending', () => {
    renderDialog();
    expect(screen.queryByTestId('question-dialog')).toBeNull();
  });

  it('renders question text, header chip and option cards with descriptions', () => {
    seedQuestion();
    renderDialog();

    expect(screen.getByTestId('question-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('question-header')).toHaveTextContent('输出格式');
    expect(screen.getByTestId('question-text')).toHaveTextContent('选择输出格式?');
    expect(screen.getByTestId('question-option-0')).toHaveTextContent('Markdown');
    expect(screen.getByTestId('question-option-0')).toHaveTextContent('纯文本报告');
    expect(screen.getByTestId('question-option-1')).toHaveTextContent('PDF');
    // 单选 → radio 语义
    expect(optionInput(0).type).toBe('radio');
  });

  it('uses checkbox semantics and shows multi hint for multi_select', () => {
    seedQuestion({ multi_select: true });
    renderDialog();

    expect(optionInput(0).type).toBe('checkbox');
    expect(optionInput(1).type).toBe('checkbox');
    expect(screen.getByTestId('question-text')).toHaveTextContent('可多选');
  });

  it('submit is disabled until a selection or custom text exists', () => {
    seedQuestion();
    renderDialog();

    const submit = screen.getByTestId('question-submit') as HTMLButtonElement;
    expect(submit.disabled).toBe(true);

    fireEvent.click(optionInput(1));
    expect((screen.getByTestId('question-submit') as HTMLButtonElement).disabled).toBe(false);
  });

  it('single-select submit invokes questions_answer with the selected label', async () => {
    seedQuestion({ request_id: 'q-single' });
    renderDialog();

    fireEvent.click(optionInput(1)); // PDF
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-single',
        answers: ['PDF'],
        custom: null,
      });
    });
    await waitFor(() => {
      expect(useQuestionState.getState().currentQuestion).toBeNull();
    });
    expect(screen.queryByTestId('question-dialog')).toBeNull();
    expect(toastErrorMock).not.toHaveBeenCalled();
  });

  it('single-select switches selection (last click wins)', async () => {
    seedQuestion({ request_id: 'q-switch' });
    renderDialog();

    fireEvent.click(optionInput(0));
    fireEvent.click(optionInput(1));
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-switch',
        answers: ['PDF'],
        custom: null,
      });
    });
  });

  it('multi-select submits all selections in option order', async () => {
    seedQuestion({ request_id: 'q-multi', multi_select: true });
    renderDialog();

    // 逆序点击 → 输出仍按选项原始顺序
    fireEvent.click(optionInput(1));
    fireEvent.click(optionInput(0));
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-multi',
        answers: ['Markdown', 'PDF'],
        custom: null,
      });
    });
  });

  it('custom text alone enables submit and is forwarded', async () => {
    seedQuestion({ request_id: 'q-custom' });
    renderDialog();

    fireEvent.change(screen.getByTestId('question-custom'), {
      target: { value: '用 HTML' },
    });
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-custom',
        answers: [],
        custom: '用 HTML',
      });
    });
    await waitFor(() => {
      expect(useQuestionState.getState().currentQuestion).toBeNull();
    });
  });

  it('selection + custom text are submitted together', async () => {
    seedQuestion({ request_id: 'q-both' });
    renderDialog();

    fireEvent.click(optionInput(0));
    fireEvent.change(screen.getByTestId('question-custom'), {
      target: { value: '附带说明' },
    });
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-both',
        answers: ['Markdown'],
        custom: '附带说明',
      });
    });
  });

  it('Escape submits an empty answer (timeout semantics) and closes', async () => {
    seedQuestion({ request_id: 'q-escape' });
    renderDialog();

    fireEvent.keyDown(screen.getByTestId('question-dialog').parentElement!, {
      key: 'Escape',
    });

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-escape',
        answers: [],
        custom: null,
      });
    });
    await waitFor(() => {
      expect(useQuestionState.getState().currentQuestion).toBeNull();
    });
  });

  it('surfaces toast but still closes when backend answers ok=false', async () => {
    invokeMock.mockResolvedValueOnce({ ok: false, error: 'unknown_or_expired' });
    seedQuestion({ request_id: 'q-expired' });
    renderDialog();

    fireEvent.click(optionInput(0));
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(toastErrorMock).toHaveBeenCalled();
    });
    expect(String(toastErrorMock.mock.calls[0][0])).toContain('unknown_or_expired');
    await waitFor(() => {
      expect(useQuestionState.getState().currentQuestion).toBeNull();
    });
  });

  it('surfaces toast but still closes when invoke throws (IPC failure)', async () => {
    invokeMock.mockRejectedValueOnce(new Error('bridge down'));
    seedQuestion({ request_id: 'q-ipc-fail' });
    renderDialog();

    fireEvent.click(optionInput(0));
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(toastErrorMock).toHaveBeenCalled();
    });
    expect(String(toastErrorMock.mock.calls[0][0])).toContain('bridge down');
    await waitFor(() => {
      expect(useQuestionState.getState().currentQuestion).toBeNull();
    });
  });

  it('resets selection and custom text when a new question arrives', async () => {
    seedQuestion({ request_id: 'q-a' });
    const { rerender } = render(
      <I18nProvider>
        <QuestionDialog />
      </I18nProvider>,
    );

    fireEvent.click(optionInput(0));
    fireEvent.change(screen.getByTestId('question-custom'), { target: { value: 'abc' } });
    expect(optionInput(0).checked).toBe(true);

    // 新提问替换 — 组件不卸载，局部 state 必须重置
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-b' }));
    rerender(
      <I18nProvider>
        <QuestionDialog />
      </I18nProvider>,
    );

    await waitFor(() => {
      expect(optionInput(0).checked).toBe(false);
    });
    expect((screen.getByTestId('question-custom') as HTMLInputElement).value).toBe('');
    expect((screen.getByTestId('question-submit') as HTMLButtonElement).disabled).toBe(true);
  });

  it('does not close a newer question when an older submit is still in flight', async () => {
    // 审查加固回归: Q1 提交在途时 Q2 到达 → Q1 的 finally 不得清掉 Q2
    seedQuestion({ request_id: 'q-1' });
    renderDialog();

    let resolveInvoke: (value: unknown) => void = () => {};
    invokeMock.mockReturnValue(
      new Promise((resolve) => {
        resolveInvoke = resolve;
      }),
    );

    fireEvent.click(optionInput(0));
    fireEvent.click(screen.getByTestId('question-submit'));

    // invoke 在途期间 Q2 替换 store
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-2' }));

    // Q1 的 invoke 解析 → finally 必须跳过 resolve（store 里已是 q-2）
    resolveInvoke({ ok: true });

    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalled();
    });
    expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-2');
  });

  it('formats question dialog state as Markdown and JSON', () => {
    expect(formatQuestionDialogMarkdown(null)).toContain('_当前无待应答提问_');
    const q = makeQuestion({ request_id: 'q-export', multi_select: true });
    const md = formatQuestionDialogMarkdown(q, ['Markdown'], '补充说明');
    expect(md).toContain('# 交互提问 — 输出格式');
    expect(md).toContain('补充说明');
    const parsed = JSON.parse(formatQuestionDialogJson(q, ['Markdown'], ''));
    expect(parsed.question.request_id).toBe('q-export');
    expect(parsed.custom).toBeNull();
  });

  it('number keys toggle options and Enter submits', async () => {
    seedQuestion();
    renderDialog();
    const dialog = screen.getByTestId('question-dialog');
    fireEvent.keyDown(dialog, { key: '2' });
    expect(optionInput(1).checked).toBe(true);
    fireEvent.keyDown(dialog, { key: 'Enter' });
    await waitFor(() =>
      expect(invokeMock).toHaveBeenCalledWith(
        'questions_answer',
        expect.objectContaining({ requestId: 'q-42', answers: ['PDF'] }),
      ),
    );
  });

  it('ignores digit shortcuts while typing in the custom input', () => {
    seedQuestion();
    renderDialog();
    const custom = screen.getByTestId('question-custom');
    fireEvent.keyDown(custom, { key: '1' });
    expect(optionInput(0).checked).toBe(false);
  });

  it('renders numeric kbd badges on option cards', () => {
    seedQuestion();
    renderDialog();
    expect(screen.getByTestId('question-option-kbd-0')).toHaveTextContent('1');
    expect(screen.getByTestId('question-option-kbd-1')).toHaveTextContent('2');
  });

  it('Enter on an option checkbox does not submit (native control behavior wins)', () => {
    seedQuestion({ multi_select: true });
    renderDialog();
    const checkbox = optionInput(0);
    fireEvent.click(checkbox);
    fireEvent.keyDown(checkbox, { key: 'Enter' });
    // 2026-12-27：键事会发 snooze；关键是不得触发应答提交
    expect(invokeMock.mock.calls.filter((call) => call[0] === 'questions_answer')).toHaveLength(0);
  });

  it('ignores digit shortcuts with modifier keys', () => {
    seedQuestion();
    renderDialog();
    const dialog = screen.getByTestId('question-dialog');
    fireEvent.keyDown(dialog, { key: '1', ctrlKey: true });
    fireEvent.keyDown(dialog, { key: '1', metaKey: true });
    expect(optionInput(0).checked).toBe(false);
  });
});

// ============================================================================
// P2-X（2026-12-17）：非阻塞定时提问（倒计时 + 超时仍可提交）
// ============================================================================

describe('QuestionDialog — timed ask (P2-X)', () => {
  it('shows countdown for timed question and hides banner before expiry', async () => {
    const expiresAt = Date.now() / 1000 + 120;
    seedQuestion({ timed: true, timeout_secs: 120, expires_at: expiresAt });
    renderDialog();

    await waitFor(() => {
      expect(screen.getByTestId('question-countdown')).toHaveTextContent(/\d+:\d{2}/);
    });
    expect(screen.queryByTestId('question-timed-out-banner')).toBeNull();
  });

  it('shows timed-out banner once deadline passed and keeps submit available', async () => {
    seedQuestion({
      timed: true,
      timeout_secs: 30,
      expires_at: Date.now() / 1000 - 1,
    });
    renderDialog();

    await waitFor(() => {
      expect(screen.getByTestId('question-timed-out-banner')).toBeInTheDocument();
    });
    // 仍可提交（迟到回答 → 后端 late 分支）
    fireEvent.click(optionInput(0));
    fireEvent.click(screen.getByTestId('question-submit'));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-42',
        answers: ['Markdown'],
        custom: null,
      });
    });
  });

  it('Escape after expiry only closes dialog without submitting empty answer', async () => {
    seedQuestion({
      timed: true,
      timeout_secs: 30,
      expires_at: Date.now() / 1000 - 1,
    });
    renderDialog();
    await waitFor(() => {
      expect(screen.getByTestId('question-timed-out-banner')).toBeInTheDocument();
    });

    fireEvent.keyDown(screen.getByTestId('question-dialog'), { key: 'Escape' });

    // 2026-12-27：Esc 属有效操作会发 snooze；关键是不得空提交应答
    expect(invokeMock.mock.calls.filter((call) => call[0] === 'questions_answer')).toHaveLength(0);
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('legacy (non-timed) question shows the derived countdown (default 300s wait)', () => {
    seedQuestion();
    renderDialog();
    // 2026-12-26：非 timed 提问按 created_at + 300s 推导倒计时（后端默认等待）
    expect(screen.getByTestId('question-countdown')).toHaveTextContent('剩余');
    expect(screen.queryByTestId('question-timed-out-banner')).toBeNull();
  });

  it('legacy (non-timed) question shows expired banner once the default wait passed', async () => {
    seedQuestion({ created_at: Date.now() / 1000 - 301 });
    renderDialog();
    await waitFor(() => {
      expect(screen.getByTestId('question-timed-out-banner')).toBeInTheDocument();
    });
  });

  it('countdown ticks down, flips to banner at zero, and clears the timer on unmount', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-17T12:00:00Z'));
      const nowSecs = Date.now() / 1000;
      seedQuestion({
        timed: true,
        timeout_secs: 30,
        expires_at: nowSecs + 3,
        late_expires_at: nowSecs + 303,
      });
      const { unmount } = renderDialog();

      // 首帧即正确显示剩余时间（不出现虚假 0:00）
      expect(screen.getByTestId('question-countdown')).toHaveTextContent('0:03');
      expect(screen.queryByTestId('question-timed-out-banner')).toBeNull();

      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(screen.getByTestId('question-countdown')).toHaveTextContent('0:02');

      act(() => {
        vi.advanceTimersByTime(2100);
      });
      expect(screen.queryByTestId('question-countdown')).toBeNull();
      expect(screen.getByTestId('question-timed-out-banner')).toBeInTheDocument();

      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('successful submit after expiry shows the late-answer delivered toast', async () => {
    seedQuestion({
      timed: true,
      timeout_secs: 30,
      expires_at: Date.now() / 1000 - 1,
      late_expires_at: Date.now() / 1000 + 60,
    });
    renderDialog();
    await waitFor(() => {
      expect(screen.getByTestId('question-timed-out-banner')).toBeInTheDocument();
    });

    fireEvent.click(optionInput(0));
    fireEvent.click(screen.getByTestId('question-submit'));

    await waitFor(() => {
      expect(toastSuccessMock).toHaveBeenCalledWith('已作为补充消息送达');
    });
  });

  it('auto-closes the dialog once the late-answer window has expired', async () => {
    const nowSecs = Date.now() / 1000;
    seedQuestion({
      timed: true,
      timeout_secs: 30,
      expires_at: nowSecs - 400,
      late_expires_at: nowSecs - 100,
    });
    renderDialog();
    await waitFor(() => {
      expect(useQuestionState.getState().currentQuestion).toBeNull();
    });
  });

  it('keeps the timed dialog after stream end while inside the late window', () => {
    const nowSecs = Date.now() / 1000;
    useQuestionState.getState().setFromEvent(
      makeQuestion({
        timed: true,
        timeout_secs: 30,
        expires_at: nowSecs - 1,
        late_expires_at: nowSecs + 329,
      }),
      'sess-1',
    );
    renderDialog();
    act(() => {
      useQuestionState.getState().resolveOnStreamEnd('sess-1');
    });
    expect(screen.getByTestId('question-dialog')).toBeInTheDocument();
    expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-42');
  });

  it('closes the dialog on stream end when the timed wait has not expired yet', () => {
    const nowSecs = Date.now() / 1000;
    useQuestionState.getState().setFromEvent(
      makeQuestion({
        timed: true,
        timeout_secs: 30,
        expires_at: nowSecs + 30,
        late_expires_at: nowSecs + 330,
      }),
      'sess-1',
    );
    renderDialog();
    act(() => {
      useQuestionState.getState().resolveOnStreamEnd('sess-1');
    });
    expect(screen.queryByTestId('question-dialog')).toBeNull();
    expect(useQuestionState.getState().currentQuestion).toBeNull();
  });

  it('auto-close on late-window expiry keeps another session question intact', async () => {
    const nowSecs = Date.now() / 1000;
    useQuestionState.getState().setFromEvent(
      makeQuestion({
        request_id: 'q-expired',
        timed: true,
        timeout_secs: 30,
        expires_at: nowSecs - 400,
        late_expires_at: nowSecs - 100,
      }),
      'sess-A',
    );
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-other' }), 'sess-B');
    renderDialog();
    await waitFor(() => {
      expect(useQuestionState.getState().currentQuestion?.request_id).toBe('q-other');
    });
  });
});

// ============================================================================
// 2026-12-26：子代理来源标注 + 批量澄清进度 + Dock 让位
// ============================================================================

describe('QuestionDialog — subagent source, batch progress & dock yield', () => {
  it('renders the subagent source line when the question comes from a sub-task', () => {
    seedQuestion({
      request_id: 'q-subagent',
      subagent: { run_id: 'r-1', task_id: 'task-7', agent_id: 'agent-x', goal: '整理文献' },
    });
    renderDialog();
    const row = screen.getByTestId('question-subagent');
    expect(row).toHaveTextContent('来自子任务');
    expect(row).toHaveTextContent('task-7 · agent-x');
    expect(row).toHaveTextContent('整理文献');
  });

  it('does not render a subagent line for main-agent questions', () => {
    seedQuestion({ request_id: 'q-main' });
    renderDialog();
    expect(screen.queryByTestId('question-subagent')).toBeNull();
  });

  it('renders the batch progress chip when batch_total > 1', () => {
    seedQuestion({ request_id: 'q-b1', batch_index: 0, batch_total: 3 });
    renderDialog();
    expect(screen.getByTestId('question-batch-progress')).toHaveTextContent('第 1/3 题');
  });

  it('hides the batch chip for single-question batches', () => {
    seedQuestion({ request_id: 'q-b-only', batch_index: 0, batch_total: 1 });
    renderDialog();
    expect(screen.queryByTestId('question-batch-progress')).toBeNull();
  });

  it('yields to the chat QuestionDock when dockSessionId matches the question session', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-dock' }), 'sess-1');
    useQuestionState.setState({ dockSessionId: 'sess-1' });
    renderDialog();
    expect(screen.queryByTestId('question-dialog')).toBeNull();
  });

  it('still renders when the dock owns another session', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-dock2' }), 'sess-1');
    useQuestionState.setState({ dockSessionId: 'sess-other' });
    renderDialog();
    expect(screen.getByTestId('question-dialog')).toBeInTheDocument();
  });
});

// ============================================================================
// 2026-12-26：多题一次问卷（浮动宿主）
// ============================================================================

describe('QuestionDialog — questionnaire batch', () => {
  it('renders the questionnaire panel for a multi-question batch', () => {
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'qb-0', batch_index: 0, batch_total: 2 }), 'sess-1');
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'qb-1', batch_index: 1, batch_total: 2 }), 'sess-1');
    renderDialog();
    expect(screen.getByTestId('question-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('question-batch-progress')).toHaveTextContent('第 1/2 题');
    expect(screen.getByTestId('questionnaire-question-text')).toBeInTheDocument();
  });
});

// ============================================================================
// 2026-12-27：ZCode 式隐藏宽限（60s）+ snooze
// ============================================================================

describe('QuestionDialog — hidden grace & snooze', () => {
  it('hides the countdown during the 60s hidden grace', () => {
    seedQuestion({
      request_id: 'q-grace',
      timed: true,
      timeout_secs: 120,
      expires_at: Date.now() / 1000 + 120,
      created_at: Date.now() / 1000,
    });
    renderDialog();
    expect(screen.queryByTestId('question-countdown')).toBeNull();
    expect(screen.queryByTestId('question-timed-out-banner')).toBeNull();
  });

  it('first interaction snoozes the auto-continue timer (questions_snooze, once)', async () => {
    seedQuestion({
      request_id: 'q-snooze',
      timed: true,
      timeout_secs: 30,
      expires_at: Date.now() / 1000 - 1,
      created_at: Date.now() / 1000 - 61,
    });
    renderDialog();
    // 过期 → banner 可见（正常路径）
    await waitFor(() => {
      expect(screen.getByTestId('question-timed-out-banner')).toBeInTheDocument();
    });

    // 首次有效操作（面板内 mousedown）→ snooze：过期 banner 消失 + 仅发一次
    fireEvent.mouseDown(screen.getByTestId('question-dialog'));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_snooze', { requestId: 'q-snooze' });
    });
    await waitFor(() => {
      expect(screen.queryByTestId('question-timed-out-banner')).toBeNull();
    });
    fireEvent.mouseDown(screen.getByTestId('question-dialog'));
    expect(invokeMock.mock.calls.filter((call) => call[0] === 'questions_snooze')).toHaveLength(1);
  });
});
