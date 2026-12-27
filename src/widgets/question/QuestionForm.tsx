/**
 * QuestionForm — AskUserQuestion 表单主体（2026-12-26 从 QuestionDialog 抽取）。
 *
 * 两个宿主共用：
 *   - QuestionDock（Chat 页 composer 上方，非模态，escapeBehavior='collapse'）
 *   - QuestionDialog（全局右下角浮动兜底卡，非模态，escapeBehavior='skip'）
 *
 * 提交语义与旧对话框一致：选择/自定义文本 → invoke('questions_answer') →
 * 无论成败 resolveRequest(requestId) 精确关闭（不波及并发会话/新到达提问）。
 *
 * Escape：'skip' = 空提交（= 超时语义，agent 收到"用户未回答"软结果继续）；
 *         'collapse' = 调 onCollapse 收起面板（不提交 —— Dock 里误按 Esc 不应
 *         替用户做了"跳过"的决定）。
 *
 * 不再主动夺取焦点（旧模态 overlayRef.focus() 已移除）：非模态面板只有用户
 * 点击后才持有键盘焦点，1-9 / Enter / Esc 快捷键随之生效。
 */
import { HelpCircle } from 'lucide-react';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';

import type { PendingUserQuestion } from '../../entities/question/questionState';
import {
  DEFAULT_LATE_WINDOW_S,
  DEFAULT_QUESTION_TIMEOUT_S,
  QUESTION_HIDDEN_GRACE_S,
  useQuestionState,
} from '../../entities/question/questionState';
import { invoke } from '../../shared/api/desktopInvoke';
import { useI18n } from '../../shared/lib/i18n';
import { isTextEntryTarget } from '../../shared/lib/isTextEntryTarget';

/** questions_answer 应答体（HTTP 恒 200，ok 字段区分成败） */
interface AnswerResponse {
  ok: boolean;
  error?: string;
}

export interface QuestionFormProps {
  question: PendingUserQuestion;
  /** Escape 行为：'skip'=空提交（默认，旧模态语义）；'collapse'=收起不提交（Dock 用） */
  escapeBehavior?: 'skip' | 'collapse';
  onCollapse?: () => void;
  /** 外层定位容器 class（浮动卡 fixed 定位 / Dock 留空） */
  outerClassName?: string;
  /** 内层卡片 class */
  cardClassName?: string;
  /** 内层卡片 testid，默认 'question-dialog'（既有测试兼容） */
  testId?: string;
  /** 内层卡片 role，默认 'dialog' */
  role?: 'dialog' | 'region';
  /** 标题行右侧附加按钮（Dock 传收起按钮） */
  headerActions?: React.ReactNode;
}

/** 倒计时显示（mm:ss） */
function formatRemaining(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const m = Math.floor(safe / 60);
  const s = safe % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

export function QuestionForm({
  question,
  escapeBehavior = 'skip',
  onCollapse,
  outerClassName,
  cardClassName,
  testId = 'question-dialog',
  role = 'dialog',
  headerActions,
}: QuestionFormProps) {
  const { t } = useI18n();
  const resolveRequest = useQuestionState((s) => s.resolveRequest);
  const markSnoozed = useQuestionState((s) => s.markSnoozed);
  const snoozed = useQuestionState((s) => s.snoozedIds[question.request_id] === true);
  // 已选选项 label（不可变数组；single-select 时替换，multi-select 时切换）
  const [selected, setSelected] = useState<readonly string[]>([]);
  const [custom, setCustom] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const requestId = question.request_id;
  // 2026-12-26：倒计时/过期对**所有**提问生效 —— timed 用载荷字段，非 timed
  // 按 created_at + 默认 300s 推导（与后端 question_gate 默认等待一致；
  // 后端超时后 Agent 已带着"未回答"软结果继续，迟到回答仍可补送）。
  const expiresAt =
    typeof question.expires_at === 'number'
      ? question.expires_at
      : question.created_at + DEFAULT_QUESTION_TIMEOUT_S;
  const lateExpiresAt =
    typeof question.late_expires_at === 'number'
      ? question.late_expires_at
      : expiresAt + DEFAULT_LATE_WINDOW_S;
  // P2-X：定时提问倒计时时钟 —— 每 500ms 推进一次触发重渲染；剩余秒数与
  // 过期判定由当前时钟同步推导（首帧/切换提问不出现虚假 0:00 或陈旧帧）。
  const [clockMs, setClockMs] = useState(0);
  // 新提问到达时重置上一个提问遗留的局部 state（store 直接替换提问对象，
  // 组件不卸载，必须显式重置）。
  useEffect(() => {
    setSelected([]);
    setCustom('');
    setSubmitting(false);
  }, [requestId]);
  useEffect(() => {
    if (typeof expiresAt !== 'number' && typeof lateExpiresAt !== 'number') return;
    const tick = (): void => setClockMs(Date.now());
    tick();
    const timer = setInterval(tick, 500);
    return () => clearInterval(timer);
  }, [expiresAt, lateExpiresAt]);

  const nowMs = Math.max(clockMs, Date.now());
  const remainingSecs =
    typeof expiresAt === 'number' ? Math.max(0, Math.ceil(expiresAt - nowMs / 1000)) : null;
  // 2026-12-27（ZCode hiddenGrace / snooze）：宽限期内不显示自动继续倒计时；
  // snoozed 后后端跳过剩余超时 —— 不再展示过期 banner / 不再按迟到窗口自动关闭。
  const inGrace = nowMs < (question.created_at + QUESTION_HIDDEN_GRACE_S) * 1000;
  const expired = !snoozed && remainingSecs === 0;
  const lateExpired =
    !snoozed && typeof lateExpiresAt === 'number' && nowMs >= lateExpiresAt * 1000;
  // 迟到窗口关闭后服务端已丢弃该请求：按 request_id 精确关闭（不动其它会话）。
  useEffect(() => {
    if (!lateExpired || !requestId) return;
    resolveRequest(requestId);
  }, [lateExpired, requestId, resolveRequest]);

  const multi = question.multi_select;
  const customText = custom.trim();
  const canSubmit = selected.length > 0 || customText.length > 0;
  const batchIndex = typeof question.batch_index === 'number' ? question.batch_index : null;
  const batchTotal = typeof question.batch_total === 'number' ? question.batch_total : null;
  const subagent = question.subagent;

  const toggleOption = (label: string): void => {
    setSelected((prev) => {
      if (!multi) return [label]; // 单选：直接替换
      return prev.includes(label) ? prev.filter((l) => l !== label) : [...prev, label];
    });
  };

  const submit = async (answers: readonly string[], customValue: string | null): Promise<void> => {
    if (submitting) return;
    const requestIdAtSubmit = requestId;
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
      // 无论 ok/error 都关闭（理由见 QuestionDialog 文件头注）。按 request_id
      // 精确关闭：若提交在途时新提问 (Q2) 已到达，Q1 的 finally 不能把 Q2 清掉。
      resolveRequest(requestIdAtSubmit);
    }
  };

  const onSubmitClick = (): void => {
    // 按选项原始顺序输出选中项（而非点击顺序），结果稳定可测
    const ordered = question.options
      .map((o) => o.label)
      .filter((label) => selected.includes(label));
    void submit(ordered, customText.length > 0 ? customText : null);
  };

  // 2026-12-27（ZCode snooze）：首次有效操作（面板内点击/键入）→ 暂缓自动超时。
  // 乐观 markSnoozed 防重复请求；失败静默（作答路径不受影响，后端仍按原超时收口）。
  const maybeSnooze = (): void => {
    if (snoozed) return;
    markSnoozed(requestId);
    void invoke('questions_snooze', { requestId }).catch(() => {
      // snooze 失败静默：作答路径不受影响
    });
  };

  const onKeyDown = (e: React.KeyboardEvent): void => {
    maybeSnooze();
    if (e.key === 'Escape') {
      if (escapeBehavior === 'collapse') {
        onCollapse?.();
        return;
      }
      // Escape = 空提交（= 超时语义；不做静默关闭，后端软结果一致）。
      // P2-X：已超时的定时提问仅关闭对话框（agent 已继续，空提交无意义）。
      if (expired) {
        resolveRequest(requestId);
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
      const opt = question.options[Number(e.key) - 1];
      if (opt) {
        e.preventDefault();
        toggleOption(opt.label);
      }
    }
  };

  return (
    <div className={outerClassName} onKeyDown={onKeyDown} onMouseDown={maybeSnooze}>
      <div
        role={role}
        aria-label={t('question.title')}
        data-testid={testId}
        className={cardClassName}
      >
        <div className="flex items-center gap-2 mb-3">
          <HelpCircle className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />
          <h3 className="text-sm font-semibold text-text">{t('question.title')}</h3>
          {question.header ? (
            <span
              data-testid="question-header"
              className="px-2 py-0.5 text-xs rounded border border-primary/40 bg-primary/10 text-primary"
            >
              {question.header}
            </span>
          ) : null}
          {batchIndex !== null && batchTotal !== null && batchTotal > 1 ? (
            <span
              data-testid="question-batch-progress"
              className="px-1.5 py-0.5 text-ui-2xs rounded border border-border text-text-secondary tabular-nums"
            >
              {t('question.batch.progress')
                .replace('{n}', String(batchIndex + 1))
                .replace('{total}', String(batchTotal))}
            </span>
          ) : null}
          <div className="ml-auto flex items-center gap-1">{headerActions}</div>
        </div>

        <div className="space-y-3">
          <p data-testid="question-text" className="text-sm text-text leading-relaxed">
            {question.question}
            {multi ? (
              <span className="ml-1 text-xs text-text-secondary">{t('question.multi_hint')}</span>
            ) : null}
          </p>

          {subagent ? (
            <div data-testid="question-subagent" className="text-xs text-text-secondary">
              {`${t('question.subagent.from')} ${[subagent.task_id, subagent.agent_id]
                .filter(Boolean)
                .join(' · ')}${subagent.goal ? ` — ${subagent.goal}` : ''}`}
            </div>
          ) : null}

          {remainingSecs !== null && !expired && !snoozed && !inGrace ? (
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
            {question.options.map((opt, index) => {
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
                    name={`question-options-${question.request_id}`}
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
              htmlFor={`question-custom-${question.request_id}`}
              className="block text-xs text-text-secondary mb-1"
            >
              {t('question.custom.label')}
            </label>
            <input
              id={`question-custom-${question.request_id}`}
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
