/**
 * QuestionDialog — AskUserQuestion 全局浮动兜底卡（2026-12-26 由全屏模态降级）。
 *
 * 呈现分层：
 *   - Chat 页：提问由 composer 上方的 QuestionDock（非模态，见 QuestionDock.tsx）
 *     渲染；本组件通过 questionState.dockSessionId 让位，避免双显。
 *   - 非 Chat 页面 / Dock 未挂载：本组件在右下角渲染非模态浮动卡兜底 ——
 *     无遮罩、**不抢焦点**，不打断用户正在做的事（对齐 deepseek-harness
 *     QuestionComposer / opencode SessionQuestionDock 的「不打断对话流」）。
 *
 * 提交语义不变：选择/填写后点「提交」→ invoke('questions_answer', ...) →
 * 无论成败 resolveRequest(requestId) 精确关闭：
 *   - ok=false（unknown_or_expired / question_gate_not_initialized）或
 *     invoke 抛错 → 后端 gate 已自行超时/丢弃，挂着只会误导用户。
 * Escape = 空提交（answers=[], custom=null），等价于超时语义 —— agent
 * 收到"用户未回答，请自行决定合理默认值"后继续，不卡住。
 *
 * 错误通过 sonner toast 暴露（与 ApprovalDialog 一致）。
 */
<<<<<<< HEAD
import { useQuestionState } from '../../entities/question/questionState';

import { QuestionForm } from './QuestionForm';
=======
import { batchForSession, useQuestionState } from '../../entities/question/questionState';

import { QuestionForm } from './QuestionForm';
import { QuestionnairePanel } from './QuestionnairePanel';
>>>>>>> origin/main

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

export function QuestionDialog() {
  const currentQuestion = useQuestionState((s) => s.currentQuestion);
  const dockSessionId = useQuestionState((s) => s.dockSessionId);
<<<<<<< HEAD
=======
  const batch = useQuestionState((s) => batchForSession(s, currentQuestion?.session_id));
>>>>>>> origin/main
  if (!currentQuestion) return null;
  // Chat 页 Dock 正渲染同一会话的提问 → 浮动卡让位（避免双显）
  if (dockSessionId != null && (currentQuestion.session_id ?? null) === dockSessionId) {
    return null;
  }
<<<<<<< HEAD
=======
  // 2026-12-26 一次问卷：同批多题 → stepper 面板（浮动宿主）
  if (batch && batch.length > 1) {
    return (
      <QuestionnairePanel
        questions={batch}
        outerClassName="fixed bottom-4 right-4 z-50 w-full max-w-sm"
        cardClassName="bg-surface border border-border rounded-lg p-4 shadow-xl"
        testId="question-dialog"
        role="dialog"
      />
    );
  }
>>>>>>> origin/main
  return (
    <QuestionForm
      question={currentQuestion}
      escapeBehavior="skip"
      outerClassName="fixed bottom-4 right-4 z-50 w-full max-w-sm"
      cardClassName="bg-surface border border-border rounded-lg p-4 shadow-xl"
      testId="question-dialog"
      role="dialog"
    />
  );
}
