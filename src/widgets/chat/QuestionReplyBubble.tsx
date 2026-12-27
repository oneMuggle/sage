/**
 * QuestionReplyBubbles — 提问应答写回（2026-12-27）。
 *
 * 从已落库的 ask_user_question 工具调用（args.question + result 文本）派生
 * 右对齐「用户回复」气泡（对齐 deepseek-harness QuestionReplyView）：
 *   - 仅渲染已作答（parseAskAnswerResult === 'answered'）的提问；未答/超时/
 *     转后台走 AskQuestionRenderer 的 verdict，不伪造用户回复气泡；
 *   - 数据只来自 ToolCall —— 刷新/回放后仍在，零后端改动（不新增 messages
 *     行：消息表即 LLM 历史，插入 user message 会重复注入答案）。
 */
import { CornerDownRight } from 'lucide-react';

import { useI18n } from '../../shared/lib/i18n';
import type { ToolCall } from '../../shared/lib/store';

import { parseAskAnswerResult } from './toolRenderers/AskQuestionRenderer';

/** 与后端 backend/tools/ask_user_tool.py 的工具名常量一致 */
const ASK_TOOL_NAME = 'ask_user_question';

export interface QuestionReplyBubblesProps {
  toolCalls: readonly ToolCall[];
}

export function QuestionReplyBubbles({ toolCalls }: QuestionReplyBubblesProps) {
  const { t } = useI18n();
  const answered = toolCalls.filter(
    (tc) => tc.name === ASK_TOOL_NAME && parseAskAnswerResult(tc.result).status === 'answered',
  );
  if (answered.length === 0) return null;

  return (
    <div data-testid="question-reply-bubbles" className="flex flex-col items-end gap-1.5 mb-2">
      {answered.map((tc, index) => {
        const parsed = parseAskAnswerResult(tc.result);
        const question = typeof tc.args.question === 'string' ? tc.args.question : '';
        return (
          <div
            key={tc.id ?? `ask-reply-${index}`}
            data-testid="question-reply-bubble"
            className="self-end max-w-[85%] rounded-radius-sm border border-primary/30 bg-primary/10 px-3 py-2 text-ui-caption leading-relaxed text-text"
          >
            <div className="mb-0.5 flex items-center gap-1 text-ui-2xs text-text-secondary">
              <CornerDownRight className="w-3 h-3 shrink-0" aria-hidden="true" />
              <span className="shrink-0">{t('question.reply.label')}</span>
              <span className="min-w-0 truncate" title={question}>
                {question}
              </span>
            </div>
            {parsed.answers.length > 0 ? (
              <div data-testid="question-reply-answers" className="text-text">
                {t('question.reply.selected')}：{parsed.answers.join('、')}
              </div>
            ) : null}
            {parsed.custom ? (
              <div data-testid="question-reply-custom" className="text-text">
                {t('question.reply.custom')}：{parsed.custom}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
