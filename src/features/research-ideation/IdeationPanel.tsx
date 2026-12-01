/**
 * 研究构思面板（Research Ideation Panel）。
 *
 * 三态 UI：
 * - idle：初始方向输入 + 启动按钮
 * - exploring/converging：对话历史 + 输入框 + 生成 brief 按钮
 * - brief_ready：RQ Brief 结构化视图
 */

import { memo, useState } from 'react';

import { useIdeationStore } from './ideationStore';
import type { IdeationTurn, RQBrief } from './types';

const STATUS_LABEL: Record<string, string> = {
  idle: '待启动',
  exploring: '探索中',
  converging: '收敛中',
  brief_ready: 'Brief 就绪',
};

export const IdeationPanel = memo(function IdeationPanel() {
  const { status, turns, brief, isLoading, error, maxTurns, start, sendTurn, finalize, reset } =
    useIdeationStore();

  if (status === 'idle') {
    return <IdleView onStart={start} isLoading={isLoading} error={error} />;
  }

  if (status === 'brief_ready' && brief) {
    return <BriefReadyView brief={brief} onReset={reset} />;
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <span className="rounded bg-primary/10 px-2 py-0.5 text-xs text-primary">
          {STATUS_LABEL[status] ?? status}
        </span>
        <span className="text-xs text-muted">
          {turns.length}/{maxTurns} 轮
        </span>
      </div>

      <div className="flex-1 overflow-y-auto px-3 py-2">
        {turns.map((turn) => (
          <TurnBubble key={turn.turn_number} turn={turn} />
        ))}
        {isLoading && <div className="py-2 text-center text-sm text-muted">思考中...</div>}
        {error && <div className="py-2 text-center text-sm text-danger">{error}</div>}
      </div>

      <div className="border-t border-border p-3">
        <TurnInput
          onSend={sendTurn}
          onFinalize={finalize}
          isLoading={isLoading}
          turnCount={turns.length}
        />
      </div>
    </div>
  );
});

function IdleView({
  onStart,
  isLoading,
  error,
}: {
  onStart: (direction: string) => Promise<void>;
  isLoading: boolean;
  error: string | null;
}) {
  const [direction, setDirection] = useState('');

  return (
    <div className="flex h-full flex-col gap-3 p-4">
      <h3 className="text-sm font-medium text-text">研究构思</h3>
      <p className="text-xs text-muted">
        输入你的研究方向，我会通过苏格拉底式提问帮助你收敛到一个结构化的研究问题。
      </p>
      <textarea
        className="flex-1 resize-none rounded border border-border bg-surface p-2 text-sm text-text placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-primary"
        placeholder="例如：我想研究大语言模型在代码生成中的幻觉问题..."
        value={direction}
        onChange={(e) => setDirection(e.target.value)}
        rows={4}
      />
      {error && <div className="text-sm text-danger">{error}</div>}
      <button
        className="rounded bg-primary px-3 py-1.5 text-sm text-white disabled:opacity-50"
        disabled={!direction.trim() || isLoading}
        onClick={() => void onStart(direction.trim())}
      >
        {isLoading ? '启动中...' : '开始构思'}
      </button>
    </div>
  );
}

function TurnBubble({ turn }: { turn: IdeationTurn }) {
  const isUser = turn.role === 'user';
  return (
    <div className={`mb-2 flex ${isUser ? 'justify-end' : 'justify-start'}`}>
      <div
        className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${
          isUser ? 'bg-primary text-white' : 'border border-border bg-surface text-text'
        }`}
      >
        {turn.content}
      </div>
    </div>
  );
}

function TurnInput({
  onSend,
  onFinalize,
  isLoading,
  turnCount,
}: {
  onSend: (message: string) => Promise<void>;
  onFinalize: () => Promise<void>;
  isLoading: boolean;
  turnCount: number;
}) {
  const [input, setInput] = useState('');

  const handleSend = () => {
    if (!input.trim() || isLoading) return;
    void onSend(input.trim());
    setInput('');
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex gap-2">
        <input
          className="flex-1 rounded border border-border bg-surface px-2 py-1.5 text-sm text-text placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="输入你的想法..."
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleSend();
            }
          }}
          disabled={isLoading}
        />
        <button
          className="rounded bg-primary px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={!input.trim() || isLoading}
          onClick={handleSend}
        >
          发送
        </button>
      </div>
      {turnCount >= 3 && (
        <button
          className="self-end rounded border border-primary px-3 py-1 text-xs text-primary hover:bg-primary/5 disabled:opacity-50"
          disabled={isLoading}
          onClick={() => void onFinalize()}
        >
          生成 RQ Brief
        </button>
      )}
    </div>
  );
}

function BriefReadyView({ brief, onReset }: { brief: RQBrief; onReset: () => void }) {
  return (
    <div className="flex h-full flex-col gap-3 overflow-y-auto p-4">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium text-text">RQ Brief</h3>
        <button className="text-xs text-muted hover:text-text" onClick={onReset}>
          重新开始
        </button>
      </div>

      <Section label="研究问题" content={brief.research_question} />
      <Section label="假设" items={brief.hypotheses} />
      <Section label="核心概念" items={brief.key_concepts} />
      <Section label="方法提示" items={brief.method_hints} />

      {brief.seed_literature.length > 0 && (
        <div>
          <h4 className="mb-1 text-xs font-medium text-muted">种子文献</h4>
          <ul className="space-y-1">
            {brief.seed_literature.map((lit, i) => (
              <li key={i} className="text-xs text-text">
                <span className="font-medium">{lit.title}</span>
                {lit.year ? ` (${lit.year})` : ''}
                {lit.authors.length > 0 && ` — ${lit.authors.join(', ')}`}
                <p className="text-muted">{lit.relevance_note}</p>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Section({ label, content, items }: { label: string; content?: string; items?: string[] }) {
  return (
    <div>
      <h4 className="mb-1 text-xs font-medium text-muted">{label}</h4>
      {content ? (
        <p className="text-sm text-text">{content}</p>
      ) : items && items.length > 0 ? (
        <ul className="list-inside list-disc space-y-0.5">
          {items.map((item, i) => (
            <li key={i} className="text-sm text-text">
              {item}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-muted">（无）</p>
      )}
    </div>
  );
}
