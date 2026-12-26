/**
 * QuestionDock — Chat 页 composer 上方的非模态提问面板（2026-12-26）。
 *
 * 取代旧的全局强模态 QuestionDialog 成为 Chat 页的主交互形态：
 *   - 内嵌在 composer 上方（与 PendingInteractionBanner / RunSummaryPanel 同区），
 *     不遮罩、不抢焦点 —— 用户可边看上下文（计划/任务/工具输出）边作答；
 *   - Escape / 收起按钮 → 折叠为 slim 行（question-dock-collapsed），
 *     不提交任何答案；新提问到达自动重新展开；
 *   - 挂载时通过 setDockSession 登记本会话 —— 全局浮动 QuestionDialog 与
 *     PendingInteractionBanner 据此让位（同一提问只渲染一处）。
 *
 * 数据源：useQuestionState.pendingBySession[当前会话]（并发会话互不干扰）。
 */
import { ChevronDown, HelpCircle } from 'lucide-react';
import { useEffect, useState } from 'react';

<<<<<<< HEAD
import { questionForSession, useQuestionState } from '../../entities/question/questionState';
import { useI18n } from '../../shared/lib/i18n';

import { QuestionForm } from './QuestionForm';
=======
import {
  batchForSession,
  questionForSession,
  useQuestionState,
} from '../../entities/question/questionState';
import { useI18n } from '../../shared/lib/i18n';

import { QuestionForm } from './QuestionForm';
import { QuestionnairePanel } from './QuestionnairePanel';
>>>>>>> origin/main

export interface QuestionDockProps {
  sessionId: string | null | undefined;
}

export function QuestionDock({ sessionId }: QuestionDockProps) {
  const { t } = useI18n();
  const question = useQuestionState((s) => questionForSession(s, sessionId));
<<<<<<< HEAD
=======
  const batch = useQuestionState((s) => batchForSession(s, sessionId));
>>>>>>> origin/main
  const setDockSession = useQuestionState((s) => s.setDockSession);
  const [collapsed, setCollapsed] = useState(false);
  const requestId = question?.request_id ?? null;

  // 挂载/切换会话：登记本 Dock 接管的会话（全局浮动卡据此让位）
  useEffect(() => {
    setDockSession(sessionId ?? null);
    return () => setDockSession(null);
  }, [sessionId, setDockSession]);

  // 新提问到达 → 自动展开（即便用户刚把上一条收起）
  useEffect(() => {
    setCollapsed(false);
  }, [requestId]);

<<<<<<< HEAD
=======
  // 2026-12-26 一次问卷：同批多题（clarify）→ stepper 面板（不做 slim 折叠）
  if (batch && batch.length > 1) {
    return (
      <QuestionnairePanel
        questions={batch}
        outerClassName="mx-auto mb-1.5 max-w-3xl"
        cardClassName="rounded-radius-sm border border-border bg-bg-subtle px-3 py-2"
        testId="question-questionnaire"
        role="region"
      />
    );
  }

>>>>>>> origin/main
  if (!question) return null;

  if (collapsed) {
    return (
      <div
        data-testid="question-dock-collapsed"
        role="status"
        className="mx-auto mb-1.5 flex max-w-3xl items-center gap-2 rounded border border-warning/40 bg-warning/10 px-3 py-1.5 text-xs text-warning"
      >
        <HelpCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span className="shrink-0 font-medium">{t('question.dock.waiting')}</span>
        <span className="min-w-0 flex-1 truncate opacity-90" title={question.question}>
          {question.question}
        </span>
        <button
          type="button"
          data-testid="question-dock-expand"
          onClick={() => setCollapsed(false)}
          className="shrink-0 rounded px-1.5 py-0.5 font-medium hover:bg-warning/20 hover:underline"
        >
          {t('question.dock.expand')}
        </button>
      </div>
    );
  }

  return (
    <QuestionForm
      question={question}
      escapeBehavior="collapse"
      onCollapse={() => setCollapsed(true)}
      outerClassName="mx-auto mb-1.5 max-w-3xl"
      cardClassName="rounded-radius-sm border border-border bg-bg-subtle px-3 py-2"
      testId="question-dock"
      role="region"
      headerActions={
        <button
          type="button"
          data-testid="question-dock-collapse"
          aria-label={t('question.dock.collapse')}
          onClick={() => setCollapsed(true)}
          className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-ui-2xs font-normal text-text-muted transition-colors hover:bg-bg-hover hover:text-text"
        >
          <span>{t('question.dock.collapse')}</span>
          <ChevronDown className="h-3 w-3 rotate-180" aria-hidden="true" />
        </button>
      }
    />
  );
}
