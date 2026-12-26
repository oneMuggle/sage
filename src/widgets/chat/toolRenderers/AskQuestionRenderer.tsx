/**
 * AskQuestionRenderer — ask_user_question 专用工具卡片（2026-12-26）。
 *
 * 对话流问答留痕：数据只来自已落库的 ToolCall（args 含 question/header/
 * options/multi_select，result 为后端 ask_user_tool.render_answer_result 的
 * 渲染文本），刷新/回放后仍可见 —— 缺的只是专用渲染器（此前走通用卡，
 * 用户看不到当时选了什么）。
 *
 * 行摘要给 verdict（等待回答 / 已回答 / 未回答 / 已转后台等待）；展开是
 * 只读问答记录（选项按是否被选中高亮）。对齐 deepseek-harness toolview 行 +
 * 只读问答记录 / ZCode renderers/ask-question.tsx。
 */
import { Check, HelpCircle } from 'lucide-react';

import type { ToolCall } from '../../../shared/lib/store';

import { ToolCallCard } from './ToolCallCard';

/** 与后端 backend/tools/ask_user_tool.py 的软结果文案对齐（改动需同步）。 */
const ANSWERED_PREFIX = '用户已回答';
const UNANSWERED_MARKER = '用户未回答';
const TIMED_OUT_MARKER = '用户暂未回答';

export type AskAnswerStatus = 'pending' | 'answered' | 'unanswered' | 'timed_out' | 'unknown';

export interface ParsedAskAnswer {
  status: AskAnswerStatus;
  answers: string[];
  custom: string | null;
}

/**
 * 解析 ask_user_question 工具结果文本:
 *   result == null / undefined                    → pending
 *   '用户已回答:' 开头（'- <label>' 行 + 可选 '补充说明: ' 行） → answered
 *   含 '用户未回答，请自行决定合理默认值'           → unanswered
 *   含 '用户暂未回答（已转入后台等待）'             → timed_out
 *   其他                                           → unknown
 */
export function parseAskAnswerResult(result?: string): ParsedAskAnswer {
  if (result == null) return { status: 'pending', answers: [], custom: null };
  const text = result.trim();
  if (text.startsWith(ANSWERED_PREFIX)) {
    const answers: string[] = [];
    let custom: string | null = null;
    for (const line of text.split(/\r?\n/).slice(1)) {
      const trimmed = line.trim();
      if (trimmed.startsWith('- ')) {
        answers.push(trimmed.slice(2));
      } else if (trimmed.startsWith('补充说明:')) {
        custom = trimmed.slice('补充说明:'.length).trim();
      }
    }
    return { status: 'answered', answers, custom };
  }
  if (text.includes(UNANSWERED_MARKER)) return { status: 'unanswered', answers: [], custom: null };
  if (text.includes(TIMED_OUT_MARKER)) return { status: 'timed_out', answers: [], custom: null };
  return { status: 'unknown', answers: [], custom: null };
}

const STATUS_LABEL: Record<AskAnswerStatus, string> = {
  pending: '等待回答',
  answered: '已回答',
  unanswered: '未回答',
  timed_out: '已转后台等待',
  unknown: '已结束',
};

interface AskOption {
  label: string;
  description?: string | null;
}

function readOptions(args: Record<string, unknown>): AskOption[] {
  if (!Array.isArray(args.options)) return [];
  return (args.options as Array<Record<string, unknown>>)
    .map((opt) => ({
      label: typeof opt?.label === 'string' ? opt.label : '',
      description: typeof opt?.description === 'string' ? opt.description : null,
    }))
    .filter((opt) => opt.label.length > 0);
}

export function AskQuestionRenderer({ tc }: { tc: ToolCall }) {
  const question = typeof tc.args.question === 'string' ? tc.args.question : '';
  const header = typeof tc.args.header === 'string' ? tc.args.header : null;
  const options = readOptions(tc.args);
  const parsed = parseAskAnswerResult(tc.result);

  return (
    <ToolCallCard
      tc={tc}
      toolName={tc.name}
      title={
        <span className="flex items-center gap-1.5 min-w-0">
          <HelpCircle className="w-3.5 h-3.5 text-primary shrink-0" aria-hidden="true" />
          <span className="font-medium shrink-0">询问用户</span>
          {header ? (
            <span className="shrink-0 rounded border border-primary/40 bg-primary/10 px-1.5 text-ui-2xs text-primary">
              {header}
            </span>
          ) : null}
          <span className="text-text-secondary truncate max-w-[240px]" title={question}>
            {question}
          </span>
        </span>
      }
      summary={
        <span data-testid="ask-question-status" className="text-ui-2xs text-text-secondary">
          {STATUS_LABEL[parsed.status]}
        </span>
      }
      defaultCollapsed
    >
      <div
        data-testid="ask-question-record"
        className="space-y-1.5 text-ui-2xs text-text-secondary py-0.5"
      >
        <div className="text-text">{question}</div>
        {options.length > 0 ? (
          <ul className="space-y-0.5">
            {options.map((opt, index) => {
              const chosen = parsed.answers.includes(opt.label);
              return (
                <li
                  key={`${opt.label}-${index}`}
                  data-testid={chosen ? `ask-answer-chosen-${index}` : undefined}
                  className={`flex items-start gap-1.5 ${chosen ? 'font-medium text-primary' : ''}`}
                >
                  <span className="shrink-0 w-3">
                    {chosen ? <Check className="w-3 h-3 mt-0.5" aria-hidden="true" /> : null}
                  </span>
                  <span className="min-w-0">
                    <span>{opt.label}</span>
                    {opt.description ? (
                      <span className="ml-1 opacity-70">— {opt.description}</span>
                    ) : null}
                  </span>
                </li>
              );
            })}
          </ul>
        ) : null}
        {parsed.custom ? <div>补充说明: {parsed.custom}</div> : null}
        {parsed.status === 'unanswered' ? (
          <div className="text-warning">用户未回答，Agent 按合理默认值继续。</div>
        ) : null}
        {parsed.status === 'timed_out' ? (
          <div className="text-warning">用户暂未回答，已转后台等待（仍可迟到补答）。</div>
        ) : null}
      </div>
    </ToolCallCard>
  );
}
