/**
 * 构思阶段（第 1 阶段）：苏格拉底式选题对话。
 *
 * 由 features/research-ideation/IdeationPanel.tsx 迁移而来，从右栏 tab
 * 升级为流水线阶段视图：
 * - 选题 session 通过 workspace_id 绑定到当前科研项目
 * - 布局不再受右栏宽度约束，改为全宽
 */

import { memo, useEffect, useRef, useState } from 'react';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useIdeationStore } from '../../research-ideation/ideationStore';
import type { IdeationTurn, RQBrief } from '../../research-ideation/types';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

const STATUS_LABEL: Record<string, string> = {
  idle: '待启动',
  exploring: '探索中',
  converging: '收敛中',
  brief_ready: 'Brief 就绪',
};

export const IdeationStage = memo(function IdeationStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const { status, turns, brief, isLoading, error, maxTurns, start, sendTurn, finalize, reset } =
    useIdeationStore();
  const recordedBriefRef = useRef<string | null>(null);

  // 产物链：RQ Brief 就绪后登记到流水线（按项目+问题去重；失败静默）。
  useEffect(() => {
    if (!activeProjectId || !brief) return;
    const key = `${activeProjectId}:${brief.research_question}`;
    if (recordedBriefRef.current === key) return;
    recordedBriefRef.current = key;
    void researchPipelineApi
      .recordArtifact(activeProjectId, {
        stage: 'ideation',
        kind: 'rq_brief',
        metadata: {
          research_question: brief.research_question,
          hypotheses: brief.hypotheses.length,
          seed_literature: brief.seed_literature.length,
        },
      })
      .catch(() => {
        /* 产物记录失败不影响主流程 */
      });
  }, [activeProjectId, brief]);

  const handleStart = (direction: string) => start(direction, activeProjectId ?? undefined);

  const actions = (
    <>
      <span className="rounded bg-primary/10 px-2 py-0.5 text-xs text-primary">
        {STATUS_LABEL[status] ?? status}
      </span>
      <span className="text-xs text-text-muted">
        {turns.length}/{maxTurns} 轮
      </span>
    </>
  );

  return (
    <StageShell
      title="研究构思"
      description="苏格拉底式提问，把研究方向收敛成结构化的研究问题。"
      actions={actions}
    >
      {status === 'idle' ? (
        <IdleView
          onStart={handleStart}
          isLoading={isLoading}
          error={error}
          projectId={activeProjectId}
        />
      ) : status === 'brief_ready' && brief ? (
        <BriefReadyView brief={brief} onReset={reset} />
      ) : (
        <ConversationView
          turns={turns}
          isLoading={isLoading}
          error={error}
          onSend={sendTurn}
          onFinalize={finalize}
        />
      )}
      <StageGateBar confirmLabel="确认构思，进入文献阶段" />
    </StageShell>
  );
});

function IdleView({
  onStart,
  isLoading,
  error,
  projectId,
}: {
  onStart: (direction: string) => Promise<void>;
  isLoading: boolean;
  error: string | null;
  projectId: string | null;
}) {
  const [direction, setDirection] = useState('');

  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6">
      <div className="w-full max-w-xl">
        <textarea
          className="h-32 w-full resize-none rounded border border-border bg-surface p-3 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="例如：我想研究大语言模型在代码生成中的幻觉问题..."
          value={direction}
          onChange={(e) => setDirection(e.target.value)}
        />
        {projectId ? (
          <p className="mt-1 text-xs text-text-muted">已绑定项目 {projectId.slice(0, 8)}</p>
        ) : null}
        {error ? <p className="mt-2 text-sm text-error">{error}</p> : null}
        <button
          className="mt-3 rounded bg-primary px-4 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={!direction.trim() || isLoading}
          onClick={() => void onStart(direction.trim())}
        >
          {isLoading ? '启动中...' : '开始构思'}
        </button>
      </div>
    </div>
  );
}

function ConversationView({
  turns,
  isLoading,
  error,
  onSend,
  onFinalize,
}: {
  turns: IdeationTurn[];
  isLoading: boolean;
  error: string | null;
  onSend: (message: string) => Promise<void>;
  onFinalize: () => Promise<void>;
}) {
  return (
    <>
      <div className="flex-1 overflow-y-auto px-4 py-3">
        {turns.map((turn) => (
          <TurnBubble key={turn.turn_number} turn={turn} />
        ))}
        {isLoading && <div className="py-2 text-center text-sm text-text-muted">思考中...</div>}
        {error && <div className="py-2 text-center text-sm text-error">{error}</div>}
      </div>

      <div className="border-t border-border p-3">
        <TurnInput
          onSend={onSend}
          onFinalize={onFinalize}
          isLoading={isLoading}
          turnCount={turns.length}
        />
      </div>
    </>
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
          className="flex-1 rounded border border-border bg-surface px-2 py-1.5 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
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
    <div className="flex-1 overflow-y-auto p-4">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-sm font-medium text-text">RQ Brief</h3>
        <button className="text-xs text-text-muted hover:text-text" onClick={onReset}>
          重新开始
        </button>
      </div>

      <Section label="研究问题" content={brief.research_question} />
      <Section label="假设" items={brief.hypotheses} />
      <Section label="核心概念" items={brief.key_concepts} />
      <Section label="方法提示" items={brief.method_hints} />

      {brief.seed_literature.length > 0 && (
        <div>
          <h4 className="mb-1 text-xs font-medium text-text-muted">种子文献</h4>
          <ul className="space-y-1">
            {brief.seed_literature.map((lit, i) => (
              <li key={i} className="text-xs text-text">
                <span className="font-medium">{lit.title}</span>
                {lit.is_verified ? (
                  <span className="ml-1 rounded bg-primary/10 px-1 text-primary">已核验</span>
                ) : (
                  <span className="ml-1 rounded bg-bg-hover px-1 text-text-muted">未核验</span>
                )}
                {lit.year ? ` (${lit.year})` : ''}
                {lit.authors.length > 0 && ` — ${lit.authors.join(', ')}`}
                {lit.verified_url && (
                  <a
                    className="ml-1 text-primary underline"
                    href={lit.verified_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    原文
                  </a>
                )}
                <p className="text-text-muted">{lit.relevance_note}</p>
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
      <h4 className="mb-1 text-xs font-medium text-text-muted">{label}</h4>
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
        <p className="text-xs text-text-muted">（无）</p>
      )}
    </div>
  );
}
