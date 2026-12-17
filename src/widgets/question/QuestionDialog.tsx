/**
 * QuestionDialog — M2 part B: AskUserQuestion 全局提问模态框。
 *
 * 当 `useQuestionState.currentQuestion` 非空时渲染（由 useChat 消费
 * `state: 'ask_user_question'` 流事件写入 store）。用户选择选项 / 填写
 * "其他"文本后点「提交」→ `invoke('questions_answer', {requestId,
 * answers, custom})` → 无论成败都 resolve() 关闭对话框：
 *
 *   - ok=false（unknown_or_expired / question_gate_not_initialized）
 *     说明后端 gate 已自行超时，agent 已带着"用户未回答"软结果继续跑。
 *   - invoke 抛错（IPC/HTTP 故障）同理：后端 300s 后按空应答处理，
 *     对话框一直挂着只会误导用户。
 *
 * Escape = 空提交（answers=[], custom=null），等价于超时语义 —— agent
 * 收到"用户未回答，请自行决定合理默认值"后继续，不卡住。
 *
 * 错误通过 sonner toast 暴露（与 ApprovalDialog 一致）。
 */
import { HelpCircle } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

import { useQuestionState } from '../../entities/question/questionState';
import { invoke } from '../../shared/api/desktopInvoke';
import { useI18n } from '../../shared/lib/i18n';
import { isTextEntryTarget } from '../../shared/lib/isTextEntryTarget';

/** questions_answer 应答体（HTTP 恒 200，ok 字段区分成败） */
interface AnswerResponse {
  ok: boolean;
  error?: string;
}

export interface QuestionDialogSnapshot {
  request_id: string;
  question: string;
  header?: string | null;
  multi_select?: boolean;
  options: ReadonlyArray<{ label: string; description?: string | null }>;
}

export function formatQuestionDialogMarkdown(
  question: QuestionDialogSnapshot | null | undefined,
  selected: readonly string[] = [],
  custom = '',
): string {
  if (!question) {
    return '# 交互提问对话框 (Question Dialog)\n\n_当前无待应答提问_';
  }
  const lines = [
    `# 交互提问 — ${question.header || question.request_id}`,
    '',
    `- **请求 ID**: ${question.request_id}`,
    `- **提问内容**: ${question.question}`,
    `- **选择模式**: ${question.multi_select ? '多选 (multi_select)' : '单选 (single_select)'}`,
    `- **已选答案**: ${selected.length > 0 ? selected.join(', ') : '无'}`,
    `- **自定义输入**: ${custom.trim() || '无'}`,
    '',
    '## 候选选项',
    ...question.options.map((o) => `- **${o.label}**${o.description ? `: ${o.description}` : ''}`),
  ];
  return lines.join('\n');
}

export function formatQuestionDialogJson(
  question: QuestionDialogSnapshot | null | undefined,
  selected: readonly string[] = [],
  custom = '',
): string {
  return JSON.stringify(
    {
      exportedAt: new Date().toISOString(),
      question: question ?? null,
      selected,
      custom: custom.trim() || null,
    },
    null,
    2,
  );
}

/** 倒计时显示（mm:ss） */
function formatRemaining(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const m = Math.floor(safe / 60);
  const s = safe % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

export function QuestionDialog() {
  const { t } = useI18n();
  const currentQuestion = useQuestionState((s) => s.currentQuestion);
  const resolve = useQuestionState((s) => s.resolve);
  // 已选选项 label（不可变数组；single-select 时替换，multi-select 时切换）
  const [selected, setSelected] = useState<readonly string[]>([]);
  const [custom, setCustom] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const overlayRef = useRef<HTMLDivElement | null>(null);

  // 新提问到达时重置上一个提问遗留的局部 state（store 直接替换
  // currentQuestion，组件不卸载，必须显式重置）；并主动夺取焦点 ——
  // 用户可能正在聊天输入框打字，遮罩不聚焦则键盘快捷键（Esc/数字/Enter）收不到。
  const requestId = currentQuestion?.request_id ?? null;
  const timed = currentQuestion?.timed === true;
  const expiresAt = timed ? currentQuestion?.expires_at : undefined;
  const lateExpiresAt = timed ? currentQuestion?.late_expires_at : undefined;
  // P2-X：定时提问倒计时时钟 —— 每 500ms 推进一次触发重渲染；剩余秒数与
  // 过期判定由当前时钟同步推导（首帧/切换提问不出现虚假 0:00 或陈旧帧）。
  const [clockMs, setClockMs] = useState(0);
  useEffect(() => {
    setSelected([]);
    setCustom('');
    setSubmitting(false);
    if (requestId) overlayRef.current?.focus();
  }, [requestId]);
  useEffect(() => {
    if (typeof expiresAt !== 'number') return;
    const tick = (): void => setClockMs(Date.now());
    tick();
    const timer = setInterval(tick, 500);
    return () => clearInterval(timer);
  }, [expiresAt]);

  const nowMs = Math.max(clockMs, Date.now());
  const remainingSecs =
    typeof expiresAt === 'number' ? Math.max(0, Math.ceil(expiresAt - nowMs / 1000)) : null;
  const expired = remainingSecs === 0;
  const lateExpired = typeof lateExpiresAt === 'number' && nowMs >= lateExpiresAt * 1000;
  // 迟到窗口关闭后服务端已丢弃该请求：自动关闭对话框（提交必然失败）。
  useEffect(() => {
    if (!lateExpired || !requestId) return;
    if (useQuestionState.getState().currentQuestion?.request_id === requestId) {
      resolve();
    }
  }, [lateExpired, requestId, resolve]);

  if (!currentQuestion) return null;

  const multi = currentQuestion.multi_select;
  const customText = custom.trim();
  const canSubmit = selected.length > 0 || customText.length > 0;

  const toggleOption = (label: string): void => {
    setSelected((prev) => {
      if (!multi) return [label]; // 单选：直接替换
      return prev.includes(label) ? prev.filter((l) => l !== label) : [...prev, label];
    });
  };

  const submit = async (answers: readonly string[], customValue: string | null): Promise<void> => {
    if (submitting) return;
    const requestIdAtSubmit = currentQuestion.request_id;
    const wasExpired = expired;
    setSubmitting(true);
    try {
      const resp = await invoke<AnswerResponse>('questions_answer', {
        requestId: requestIdAtSubmit,
        answers,
        custom: customValue,
      });
      if (!resp || resp.ok !== true) {
        toast.error(`${t('question.toast.failed')}: ${resp?.error ?? 'unknown'}`);
      } else if (wasExpired) {
        // P2-X：超时后的提交走迟到回答分支 —— 告知用户答案已补送。
        toast.success(t('question.timed.late_sent'));
      }
    } catch (err) {
      toast.error(
        `${t('question.toast.failed')}: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      // 无论 ok/error 都关闭 — 理由见文件头注。但仅当 store 中仍是本次
      // 提交的提问时关闭：若提交在途时新提问 (Q2) 已到达，Q1 的 finally
      // 不能把 Q2 的对话框一并清掉（否则 Q2 会静默走超时软默认）
      if (useQuestionState.getState().currentQuestion?.request_id === requestIdAtSubmit) {
        resolve();
      }
    }
  };

  const onSubmitClick = (): void => {
    // 按选项原始顺序输出选中项（而非点击顺序），结果稳定可测
    const ordered = currentQuestion.options
      .map((o) => o.label)
      .filter((label) => selected.includes(label));
    void submit(ordered, customText.length > 0 ? customText : null);
  };

  const onKeyDown = (e: React.KeyboardEvent): void => {
    // Escape = 空提交（= 超时语义；不做静默关闭，后端软结果一致）。
    // P2-X：已超时的定时提问仅关闭对话框（agent 已继续，空提交无意义）。
    if (e.key === 'Escape') {
      if (expired) {
        resolve();
        return;
      }
      void submit([], null);
      return;
    }
    const targetTag = (e.target as HTMLElement | null)?.tagName;
    const typing = isTextEntryTarget(e.target);
    if (e.key === 'Enter' && canSubmit && !e.nativeEvent.isComposing) {
      // 自定义单行输入框 Enter 提交；textarea 保留换行；checkbox/radio/button
      // 等表单控件交给原生键盘行为（避免"按 Enter 想勾选项却误提交"）。
      if (typing && targetTag !== 'INPUT') return;
      if (!typing && targetTag === 'INPUT') return;
      e.preventDefault();
      onSubmitClick();
      return;
    }
    if (typing) return;
    // 1-9 数字键：切换对应选项（单选替换 / 多选 toggle）。
    // 忽略组合键（Cmd/Ctrl+1 等平台快捷键）与长按重复（避免反复 toggle）。
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if (/^[1-9]$/.test(e.key)) {
      const opt = currentQuestion.options[Number(e.key) - 1];
      if (opt) {
        e.preventDefault();
        toggleOption(opt.label);
      }
    }
  };

  /* v8 ignore start */

  /* v8 ignore stop */

  return (
    <div
      className="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
      role="presentation"
      /* 2026-09 修复: overlay 可聚焦, 保证弹出后直接按 Esc 生效 */
      tabIndex={-1}
      ref={overlayRef}
      onKeyDown={onKeyDown}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={t('question.title')}
        data-testid="question-dialog"
        className="bg-surface border border-border rounded-lg w-full max-w-md mx-4 p-5 shadow-xl"
      >
        <div className="flex items-center gap-2 mb-3">
          <HelpCircle className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />
          <h3 className="text-sm font-semibold text-text">{t('question.title')}</h3>
          {currentQuestion.header ? (
            <span
              data-testid="question-header"
              className="ml-auto px-2 py-0.5 text-xs rounded border border-primary/40 bg-primary/10 text-primary"
            >
              {currentQuestion.header}
            </span>
          ) : null}
        </div>

        <div className="space-y-3">
          <p data-testid="question-text" className="text-sm text-text leading-relaxed">
            {currentQuestion.question}
            {multi ? (
              <span className="ml-1 text-xs text-text-secondary">{t('question.multi_hint')}</span>
            ) : null}
          </p>

          {remainingSecs !== null && !expired ? (
            <div
              data-testid="question-countdown"
              className="text-xs text-text-secondary tabular-nums"
            >
              {t('question.timed.remaining')} {formatRemaining(remainingSecs)}
            </div>
          ) : null}
          {expired ? (
            <div
              data-testid="question-timed-out-banner"
              className="rounded border border-warning/60 bg-warning/10 px-2.5 py-2 text-xs text-warning"
            >
              {t('question.timed.expired')}
            </div>
          ) : null}

          <div role={multi ? 'group' : 'radiogroup'} className="space-y-2">
            {currentQuestion.options.map((opt, index) => {
              const checked = selected.includes(opt.label);
              return (
                <label
                  key={`${opt.label}-${index}`}
                  data-testid={`question-option-${index}`}
                  className={`flex items-start gap-2 p-2.5 rounded border cursor-pointer select-none transition-colors ${
                    checked ? 'border-primary bg-primary/10' : 'border-border hover:bg-bg-hover'
                  }`}
                >
                  <input
                    type={multi ? 'checkbox' : 'radio'}
                    name={`question-options-${currentQuestion.request_id}`}
                    checked={checked}
                    onChange={() => toggleOption(opt.label)}
                    className="mt-0.5 w-3.5 h-3.5 accent-primary"
                  />
                  <span className="min-w-0">
                    <span className="block text-sm text-text">{opt.label}</span>
                    {opt.description ? (
                      <span className="block text-xs text-text-secondary mt-0.5">
                        {opt.description}
                      </span>
                    ) : null}
                  </span>
                  {index < 9 && (
                    <kbd
                      data-testid={`question-option-kbd-${index}`}
                      aria-hidden="true"
                      className="ml-auto mt-0.5 shrink-0 rounded border border-border px-1 text-ui-2xs text-muted tabular-nums"
                    >
                      {index + 1}
                    </kbd>
                  )}
                </label>
              );
            })}
          </div>

          <div>
            <label
              htmlFor={`question-custom-${currentQuestion.request_id}`}
              className="block text-xs text-text-secondary mb-1"
            >
              {t('question.custom.label')}
            </label>
            <input
              id={`question-custom-${currentQuestion.request_id}`}
              type="text"
              data-testid="question-custom"
              value={custom}
              onChange={(e) => setCustom(e.target.value)}
              placeholder={t('question.custom.placeholder')}
              className="w-full px-2.5 py-1.5 text-sm rounded border border-border bg-bg text-text placeholder:text-text-secondary focus:outline-none focus:border-primary"
            />
          </div>

          <div className="flex items-center justify-between pt-1">
            <div className="flex items-center gap-1.5">
              <span className="text-ui-2xs text-muted">{t('question.shortcut_hint')}</span>
            </div>
            <button
              type="button"
              data-testid="question-submit"
              disabled={!canSubmit || submitting}
              onClick={onSubmitClick}
              className="px-3 py-1.5 text-xs bg-primary text-text-inverse rounded hover:bg-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {t('question.submit')}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
