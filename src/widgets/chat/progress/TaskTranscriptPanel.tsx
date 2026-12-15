/**
 * M1: 任务 Transcript 视图 —— 子代理消息级过程记录。
 *
 * 与「过程」（实时事件/时间线）互补：这里展示 goal / 思考 / 正文 /
 * 工具调用与结果全文，运行中由 {@link useTaskTranscript} 增量轮询。
 * 思考行遵守全局/会话思考展示档位（detail 展开、trace 折叠、result 折叠
 * 为摘要条）。
 */

import { useEffect, useMemo, useRef, useState } from 'react';

import {
  type LiveOutputChunk,
  useRunControlStore,
} from '../../../entities/orchestration/runControlStore';
import type { DisplayMode } from '../../../features/chat/displayMode/types';
import { useDisplayMode } from '../../../features/chat/displayMode/useDisplayMode';
import type { TaskTranscriptMessage } from '../../../shared/api/orchEvents';

import { formatDuration } from './progressFormat';
import { useTaskTranscript } from './useTaskTranscript';

/** P2-Q: store 无该 task 实时输出时的稳定空数组（避免 selector 每次返回新引用）。 */
const EMPTY_LIVE_CHUNKS: LiveOutputChunk[] = [];

interface TaskTranscriptPanelProps {
  runId: string;
  taskId: string;
  /** 任务仍在运行（开启增量轮询）。 */
  live: boolean;
  sessionId?: string | null;
  /** M2.3：父任务已完成且可继续对话。 */
  canFollowup?: boolean;
  followupBusy?: boolean;
  onFollowup?: (content: string) => void;
}

function summarizeArgs(args: unknown): string {
  if (args === null || args === undefined) return '';
  try {
    const text = typeof args === 'string' ? args : JSON.stringify(args);
    return text.length > 120 ? `${text.slice(0, 120)}…` : text;
  } catch {
    return String(args);
  }
}

function ReasoningBlock({ text, mode }: { text: string; mode: DisplayMode }) {
  // verbose（完整明细）与 detail 一样默认展开思考块。
  const open = mode === 'detail' || mode === 'verbose';
  const label =
    mode === 'result'
      ? `已隐藏思考过程（${text.length} 字，点击展开）`
      : `思考（${text.length} 字）`;
  return (
    <details
      open={open}
      data-testid="task-transcript-reasoning"
      className="rounded border border-border/60 bg-bg-hover/40 px-2 py-1"
    >
      <summary className="cursor-pointer text-ui-2xs text-text-muted select-none">{label}</summary>
      <pre className="mt-1 text-xs text-text-secondary whitespace-pre-wrap break-words">{text}</pre>
    </details>
  );
}

function ToolCallBlock({
  message,
  durationMs,
}: {
  message: TaskTranscriptMessage;
  durationMs?: number | null;
}) {
  const args = summarizeArgs(message.tool_args);
  const fullArgs = useMemo(() => {
    if (message.tool_args === null || message.tool_args === undefined) return '';
    try {
      return typeof message.tool_args === 'string'
        ? message.tool_args
        : JSON.stringify(message.tool_args, null, 2);
    } catch {
      return String(message.tool_args);
    }
  }, [message.tool_args]);

  return (
    <div
      data-testid="task-transcript-tool-call"
      className="rounded border border-border/60 bg-surface px-2 py-1"
    >
      <div className="text-xs text-primary break-words">
        🔧 {message.tool_name ?? 'tool'}
        {durationMs !== null && durationMs !== undefined && (
          <span
            data-testid="task-transcript-tool-call-duration"
            className="text-text-muted tabular-nums"
          >
            {' '}
            · {formatDuration(durationMs)}
          </span>
        )}
        {args && <span className="text-text-secondary"> {args}</span>}
      </div>
      {fullArgs && fullArgs !== args && (
        <details className="mt-0.5">
          <summary className="cursor-pointer text-ui-2xs text-text-muted select-none">
            完整参数
          </summary>
          <pre className="mt-1 text-ui-2xs text-text-secondary whitespace-pre-wrap break-words">
            {fullArgs}
          </pre>
        </details>
      )}
    </div>
  );
}

function ToolResultBlock({ message }: { message: TaskTranscriptMessage }) {
  const duration =
    message.duration_ms !== null && message.duration_ms !== undefined
      ? formatDuration(message.duration_ms)
      : '';
  return (
    <details
      open={message.is_error}
      data-testid="task-transcript-tool-result"
      className={`rounded border px-2 py-1 ${
        message.is_error ? 'border-error/40 bg-error/5' : 'border-border/60 bg-bg-hover/40'
      }`}
    >
      <summary className="cursor-pointer text-ui-2xs select-none text-text-muted">
        👀 {message.tool_call_id ?? 'tool'} 返回{duration ? ` · ${duration}` : ''}
        {message.is_error ? '（错误）' : ''}
      </summary>
      <pre
        className={`mt-1 text-xs whitespace-pre-wrap break-words ${
          message.is_error ? 'text-error' : 'text-text-secondary'
        }`}
      >
        {message.tool_result ?? ''}
      </pre>
    </details>
  );
}

function MessageRow({
  message,
  mode,
  durationByCallId,
}: {
  message: TaskTranscriptMessage;
  mode: DisplayMode;
  durationByCallId: ReadonlyMap<string, number>;
}) {
  switch (message.message_type) {
    case 'goal':
      return (
        <div data-testid="task-transcript-goal" className="rounded bg-primary/5 px-2 py-1">
          <div className="text-ui-2xs text-text-muted mb-0.5">任务目标</div>
          <div className="text-xs text-text whitespace-pre-wrap break-words">
            {message.content ?? ''}
          </div>
        </div>
      );
    case 'reasoning':
      return message.reasoning ? <ReasoningBlock text={message.reasoning} mode={mode} /> : null;
    case 'assistant':
      return (
        <div
          data-testid="task-transcript-assistant"
          className="text-xs text-text whitespace-pre-wrap break-words"
        >
          {message.content ?? ''}
        </div>
      );
    case 'tool_call':
      return (
        <ToolCallBlock
          message={message}
          durationMs={
            message.tool_call_id ? (durationByCallId.get(message.tool_call_id) ?? null) : null
          }
        />
      );
    case 'tool_result':
      return <ToolResultBlock message={message} />;
    case 'error':
      return (
        <pre
          data-testid="task-transcript-error-row"
          className="rounded bg-error/5 px-2 py-1 text-xs text-error whitespace-pre-wrap break-words"
        >
          {message.content ?? ''}
        </pre>
      );
    default:
      return null;
  }
}

export function TaskTranscriptPanel({
  runId,
  taskId,
  live,
  sessionId,
  canFollowup,
  followupBusy,
  onFollowup,
}: TaskTranscriptPanelProps) {
  const { mode } = useDisplayMode(sessionId ?? null, null);
  // P2-Q: 订阅 canonical output_delta 的实时输出缓冲（run → task → 增量块）。
  const liveChunks = useRunControlStore(
    (s) => s.liveOutputByRunId.get(runId)?.get(taskId) ?? EMPTY_LIVE_CHUNKS,
  );
  const liveKey = `${runId}:${taskId}`;
  // REST 回填出新行时 cutoff 推进到当前最新 chunk seq —— 之前的实时文本
  // 已由权威 transcript 行固化，seq 去重避免重复渲染。cutoff 带 key 隔离
  // run/task 切换（旧 task 的 cutoff 不得压住新 task 的低位 seq）。
  const [liveCutoff, setLiveCutoff] = useState<{ key: string; seq: number }>({
    key: '',
    seq: 0,
  });
  const latestLiveSeqRef = useRef(0);
  useEffect(() => {
    latestLiveSeqRef.current = liveChunks.length > 0 ? liveChunks[liveChunks.length - 1].seq : 0;
  }, [liveChunks]);
  const liveCutoffSeq = liveCutoff.key === liveKey ? liveCutoff.seq : 0;
  const liveText = useMemo(() => {
    let content = '';
    let reasoning = '';
    for (const chunk of liveChunks) {
      if (chunk.seq <= liveCutoffSeq) continue;
      if (chunk.stream === 'reasoning') reasoning += chunk.delta;
      else content += chunk.delta;
    }
    return { content, reasoning };
  }, [liveChunks, liveCutoffSeq]);
  const hasLiveText = liveText.content.length > 0 || liveText.reasoning.length > 0;
  const { messages, loading, error, refresh } = useTaskTranscript({
    runId,
    taskId,
    enabled: true,
    live,
    liveStreaming: live && hasLiveText,
  });
  const prevMessagesRef = useRef(messages);
  useEffect(() => {
    // REST 回填出新行（尾 seq 变化）→ 推进 cutoff 去重已固化文本；挂载/重置
    // 产生的空数组新引用不算回填（否则会把刚到的实时块误隐藏）。
    const prev = prevMessagesRef.current;
    if (prev === messages) return;
    prevMessagesRef.current = messages;
    const prevLastSeq = prev.length > 0 ? prev[prev.length - 1].seq : 0;
    const nextLastSeq = messages.length > 0 ? messages[messages.length - 1].seq : 0;
    if (nextLastSeq !== prevLastSeq) {
      setLiveCutoff({ key: liveKey, seq: latestLiveSeqRef.current });
    }
  }, [messages, liveKey]);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [followupDraft, setFollowupDraft] = useState('');

  // M4.1: tool_call 行本身不含耗时（后端在 OBSERVING 时才知道），
  // 按 tool_call_id 关联 tool_result 行的 duration_ms 展示。
  const durationByCallId = useMemo(() => {
    const map = new Map<string, number>();
    for (const message of messages) {
      if (
        message.message_type === 'tool_result' &&
        message.tool_call_id &&
        typeof message.duration_ms === 'number'
      ) {
        map.set(message.tool_call_id, message.duration_ms);
      }
    }
    return map;
  }, [messages]);

  const submitFollowup = () => {
    const text = followupDraft.trim();
    if (!text || followupBusy || !onFollowup) return;
    onFollowup(text);
    setFollowupDraft('');
  };

  // 运行中在靠近底部时自动跟随新消息/实时输出（用户上翻时不打扰）。
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !live) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
    if (nearBottom) el.scrollTop = el.scrollHeight;
  }, [messages, liveText, live]);

  return (
    <div data-testid="task-transcript-panel" className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <span className="text-ui-2xs text-text-muted">
          对话记录（{messages.length} 条{live ? ' · 实时更新' : ''}）
        </span>
        <button
          type="button"
          onClick={refresh}
          data-testid="task-transcript-refresh"
          className="text-ui-2xs text-text-secondary hover:text-text"
        >
          刷新
        </button>
      </div>
      {error && (
        <div data-testid="task-transcript-fetch-error" className="text-ui-2xs text-error">
          加载失败：{error}
        </div>
      )}
      {messages.length === 0 && !hasLiveText ? (
        <div data-testid="task-transcript-empty" className="text-xs text-text-muted">
          {loading ? '加载中…' : '暂无过程记录（任务可能尚未开始）'}
        </div>
      ) : (
        <div ref={scrollRef} className="max-h-[60vh] overflow-y-auto pr-1">
          <ul className="space-y-2">
            {messages.map((message) => (
              <li key={message.seq}>
                <MessageRow message={message} mode={mode} durationByCallId={durationByCallId} />
              </li>
            ))}
          </ul>
          {/* P2-Q: 实时输出尾块（output_delta 流；REST 回填后按 seq cutoff 去重） */}
          {liveText.reasoning && (
            <div className="mt-2" data-testid="task-transcript-live-reasoning">
              <ReasoningBlock text={liveText.reasoning} mode={mode} />
            </div>
          )}
          {liveText.content && (
            <div
              data-testid="task-transcript-live-assistant"
              className="mt-2 flex items-baseline gap-1 rounded border border-border/60 bg-surface px-2 py-1 text-xs text-text whitespace-pre-wrap break-words"
            >
              <span>{liveText.content}</span>
              <span
                aria-hidden="true"
                className="inline-block w-1 h-3 bg-primary animate-pulse shrink-0"
              />
            </div>
          )}
        </div>
      )}
      {canFollowup && onFollowup && (
        <form
          data-testid="task-transcript-followup"
          className="flex items-center gap-1 border-t border-border pt-2"
          onSubmit={(e) => {
            e.preventDefault();
            submitFollowup();
          }}
        >
          <input
            value={followupDraft}
            onChange={(e) => setFollowupDraft(e.target.value)}
            placeholder="继续追问这个子代理…"
            aria-label="继续追问"
            data-testid="task-transcript-followup-input"
            className="flex-1 min-w-0 px-2 py-1 text-xs rounded border border-border bg-bg text-text"
          />
          <button
            type="submit"
            disabled={!followupDraft.trim() || followupBusy}
            data-testid="task-transcript-followup-submit"
            className="px-2 py-1 text-ui-2xs rounded border border-primary text-primary disabled:opacity-50"
          >
            {followupBusy ? '派发中…' : '继续'}
          </button>
        </form>
      )}
    </div>
  );
}
