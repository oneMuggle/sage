/**
 * QuestionnairePanel — 多题一次问卷面板（2026-12-26）。
 *
 * 澄清预检（plan_preflight._clarify）现在一次发射全部提问事件；本组件把
 * 同批提问（questionState.batchBySession，长度 >1）合并为单面板 stepper：
 *   - 第 n/N 题 + 进度点；上一题 / 下一题；最后一题「提交全部」
 *   - 翻页保留各题草稿（按 request_id 存 selected/custom）
 *   - 提交：对每题调一次既有 `questions_answer`（未作答题提交空答案 =
 *     skipped 语义，与单题 Escape 一致）；全部 invoke 完成后统一
 *     resolveRequest（避免提交中途面板列表缩水）
 *
 * 宿主：QuestionDock（Chat 页 composer 上方）/ QuestionDialog（浮动兜底）。
 */
import { HelpCircle } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';

import type { PendingUserQuestion } from '../../entities/question/questionState';
import { useQuestionState } from '../../entities/question/questionState';
import { invoke } from '../../shared/api/desktopInvoke';
import { useI18n } from '../../shared/lib/i18n';

/** questions_answer 应答体（HTTP 恒 200，ok 字段区分成败） */
interface AnswerResponse {
  ok: boolean;
  error?: string;
}

export interface QuestionnairePanelProps {
  /** 同批提问，已按 batch_index 排序 */
  questions: PendingUserQuestion[];
  outerClassName?: string;
  cardClassName?: string;
  /** 内层卡片 testid，默认 'question-questionnaire' */
  testId?: string;
  role?: 'dialog' | 'region';
}

interface DraftAnswer {
  selected: readonly string[];
  custom: string;
}

const EMPTY_DRAFT: DraftAnswer = { selected: [], custom: '' };

export function QuestionnairePanel({
  questions,
  outerClassName,
  cardClassName,
  testId = 'question-questionnaire',
  role = 'region',
}: QuestionnairePanelProps) {
  const { t } = useI18n();
  const resolveRequest = useQuestionState((s) => s.resolveRequest);
  const [index, setIndex] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, DraftAnswer>>({});
  const [submitting, setSubmitting] = useState(false);

  const total = questions.length;
  // 批次可能在提交过程中缩水（逐条 resolveRequest）—— 索引钳制防越界
  const safeIndex = Math.min(Math.max(index, 0), Math.max(total - 1, 0));
  const current = questions[safeIndex];
  if (!current) return null;
  const draft = drafts[current.request_id] ?? EMPTY_DRAFT;
  const multi = current.multi_select;

  const setDraft = (patch: Partial<DraftAnswer>): void => {
    setDrafts((prev) => ({
      ...prev,
      [current.request_id]: { ...(prev[current.request_id] ?? EMPTY_DRAFT), ...patch },
    }));
  };

  const toggleOption = (label: string): void => {
    setDraft({
      selected: multi
        ? draft.selected.includes(label)
          ? draft.selected.filter((l) => l !== label)
          : [...draft.selected, label]
        : [label],
    });
  };

  const submitAll = async (): Promise<void> => {
    if (submitting) return;
    setSubmitting(true);
    const ids = questions.map((q) => q.request_id);
    let failures = 0;
    for (const q of questions) {
      const d = drafts[q.request_id];
      const custom = d?.custom.trim() ?? '';
      // 按选项原始顺序输出选中项（结果稳定可测，与单题表单一致）
      const ordered = q.options
        .map((o) => o.label)
        .filter((label) => d?.selected.includes(label) ?? false);
      try {
        const resp = await invoke<AnswerResponse>('questions_answer', {
          requestId: q.request_id,
          answers: ordered,
          custom: custom.length > 0 ? custom : null,
        });
        if (!resp || resp.ok !== true) failures += 1;
      } catch {
        failures += 1;
      }
    }
    // 全部 invoke 完成后统一关闭（避免提交中途列表缩水）
    for (const id of ids) resolveRequest(id);
    setSubmitting(false);
    if (failures > 0) {
      toast.error(`${t('question.toast.failed')}: ${failures}/${total}`);
    }
  };

  return (
    <div className={outerClassName}>
      <div
        role={role}
        aria-label={t('question.title')}
        data-testid={testId}
        className={cardClassName}
      >
        <div className="flex items-center gap-2 mb-3">
          <HelpCircle className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />
          <h3 className="text-sm font-semibold text-text">{t('question.title')}</h3>
          <span
            data-testid="question-batch-progress"
            className="px-1.5 py-0.5 text-ui-2xs rounded border border-border text-text-secondary tabular-nums"
          >
            {t('question.batch.progress')
              .replace('{n}', String(safeIndex + 1))
              .replace('{total}', String(total))}
          </span>
          <div className="ml-auto flex items-center gap-1">
            {questions.map((q, i) => (
              <span
                key={q.request_id}
                data-testid={`questionnaire-dot-${i}`}
                className={`h-1.5 w-1.5 rounded-full ${i === safeIndex ? 'bg-primary' : 'bg-border'}`}
              />
            ))}
          </div>
        </div>

        <div className="space-y-3">
          {current.header ? (
            <span
              data-testid="question-header"
              className="inline-block px-2 py-0.5 text-xs rounded border border-primary/40 bg-primary/10 text-primary"
            >
              {current.header}
            </span>
          ) : null}
          <p
            data-testid="questionnaire-question-text"
            className="text-sm text-text leading-relaxed"
          >
            {current.question}
            {multi ? (
              <span className="ml-1 text-xs text-text-secondary">{t('question.multi_hint')}</span>
            ) : null}
          </p>

          <div role={multi ? 'group' : 'radiogroup'} className="space-y-2">
            {current.options.map((opt, i) => {
              const checked = draft.selected.includes(opt.label);
              return (
                <label
                  key={`${opt.label}-${i}`}
                  data-testid={`questionnaire-option-${i}`}
                  className={`flex items-start gap-2 p-2.5 rounded border cursor-pointer select-none transition-colors ${
                    checked ? 'border-primary bg-primary/10' : 'border-border hover:bg-bg-hover'
                  }`}
                >
                  <input
                    type={multi ? 'checkbox' : 'radio'}
                    name={`questionnaire-${current.request_id}`}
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
                </label>
              );
            })}
          </div>

          <div>
            <label
              htmlFor={`questionnaire-custom-${current.request_id}`}
              className="block text-xs text-text-secondary mb-1"
            >
              {t('question.custom.label')}
            </label>
            <input
              id={`questionnaire-custom-${current.request_id}`}
              type="text"
              data-testid="question-custom"
              value={draft.custom}
              onChange={(e) => setDraft({ custom: e.target.value })}
              placeholder={t('question.custom.placeholder')}
              className="w-full px-2.5 py-1.5 text-sm rounded border border-border bg-bg text-text placeholder:text-text-secondary focus:outline-none focus:border-primary"
            />
          </div>

          <div className="flex items-center justify-between pt-1">
            <button
              type="button"
              data-testid="questionnaire-prev"
              disabled={safeIndex === 0 || submitting}
              onClick={() => setIndex(safeIndex - 1)}
              className="px-2.5 py-1 text-xs border border-border rounded text-text-secondary hover:bg-bg-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {t('question.questionnaire.prev')}
            </button>
            {safeIndex < total - 1 ? (
              <button
                type="button"
                data-testid="questionnaire-next"
                disabled={submitting}
                onClick={() => setIndex(safeIndex + 1)}
                className="px-3 py-1.5 text-xs bg-primary text-text-inverse rounded hover:bg-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {t('question.questionnaire.next')}
              </button>
            ) : (
              <button
                type="button"
                data-testid="questionnaire-submit"
                disabled={submitting}
                onClick={() => void submitAll()}
                className="px-3 py-1.5 text-xs bg-primary text-text-inverse rounded hover:bg-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {t('question.questionnaire.submit')}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
