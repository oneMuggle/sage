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
import type { GateIssue, IdeationTurn, RQBrief } from '../../research-ideation/types';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

const STATUS_LABEL: Record<string, string> = {
  idle: '待启动',
  exploring: '探索中',
  converging: '收敛中',
  brief_ready: 'Brief 就绪',
};

/** P2-3：门禁结论 → 徽标文案。 */
const VERDICT_LABEL: Record<string, string> = {
  blocked: '未通过',
  borderline: '存疑',
  unrated: '未评分',
  advisory: '有改进建议',
  pass: '通过',
};

/** P2-3：门禁结论 → 徽标配色。 */
const VERDICT_TONE: Record<string, string> = {
  blocked: 'bg-error/10 text-error',
  borderline: 'bg-warning/10 text-warning',
  unrated: 'bg-bg-hover text-text-muted',
  advisory: 'bg-primary/10 text-primary',
  pass: 'bg-success/10 text-success',
};

/** P2-3：指标方向 → 中文。 */
const DIRECTION_LABEL: Record<string, string> = {
  increase: '上升',
  decrease: '下降',
  no_change: '不变',
};

export const IdeationStage = memo(function IdeationStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const {
    status,
    turns,
    brief,
    isLoading,
    error,
    maxTurns,
    maxTurnsCeiling,
    start,
    sendTurn,
    extend,
    finalize,
    reset,
  } = useIdeationStore();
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

  const handleStart = (direction: string, maxTurnsChoice: number) =>
    start(direction, activeProjectId ?? undefined, maxTurnsChoice);
  const handleExtend = (additionalTurns: number) => extend(additionalTurns);

  // P2-3：选题质量门禁存在阻塞问题时禁用阶段推进。
  const gateBlockedReason = gateDisabledReason(brief);

  const actions = (
    <>
      <span className="rounded bg-primary/10 px-2 py-0.5 text-xs text-primary">
        {STATUS_LABEL[status] ?? status}
      </span>
      <span className="text-xs text-text-muted">
        {Math.min(turns.length, maxTurns)}/{maxTurns} 轮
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
          onExtend={handleExtend}
          maxTurns={maxTurns}
          maxTurnsCeiling={maxTurnsCeiling}
          converging={status === 'converging'}
        />
      )}
      <StageGateBar disabledReason={gateBlockedReason} confirmLabel="确认构思，进入文献阶段" />
    </StageShell>
  );
});

function IdleView({
  onStart,
  isLoading,
  error,
  projectId,
}: {
  onStart: (direction: string, maxTurns: number) => Promise<void>;
  isLoading: boolean;
  error: string | null;
  projectId: string | null;
}) {
  const [direction, setDirection] = useState('');
  const [maxTurnsChoice, setMaxTurnsChoice] = useState(10);

  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6">
      <div className="w-full max-w-xl">
        <textarea
          className="h-32 w-full resize-none rounded border border-border bg-surface p-3 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="例如：我想研究大语言模型在代码生成中的幻觉问题..."
          value={direction}
          onChange={(e) => setDirection(e.target.value)}
        />
        <div className="mt-2 flex items-center gap-2 text-xs text-text-muted">
          <label htmlFor="ideation-max-turns">构思轮数</label>
          <select
            id="ideation-max-turns"
            className="rounded border border-border bg-surface px-2 py-1 text-xs text-text"
            value={maxTurnsChoice}
            onChange={(e) => setMaxTurnsChoice(Number(e.target.value))}
          >
            <option value={4}>快速（4 轮）</option>
            <option value={10}>标准（10 轮）</option>
            <option value={20}>深入（20 轮）</option>
          </select>
        </div>
        {projectId ? (
          <p className="mt-1 text-xs text-text-muted">已绑定项目 {projectId.slice(0, 8)}</p>
        ) : null}
        {error ? <p className="mt-2 text-sm text-error">{error}</p> : null}
        <button
          className="mt-3 rounded bg-primary px-4 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={!direction.trim() || isLoading}
          onClick={() => void onStart(direction.trim(), maxTurnsChoice)}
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
  onExtend,
  maxTurns,
  maxTurnsCeiling,
  converging,
}: {
  turns: IdeationTurn[];
  isLoading: boolean;
  error: string | null;
  onSend: (message: string) => Promise<void>;
  onFinalize: () => Promise<void>;
  onExtend: (additionalTurns: number) => Promise<void>;
  maxTurns: number;
  maxTurnsCeiling: number;
  converging: boolean;
}) {
  return (
    <>
      {converging ? (
        <div className="border-b border-success/30 bg-success/10 px-4 py-1.5 text-xs text-success">
          对话已进入收敛（判据达标），建议现在生成 RQ Brief。
        </div>
      ) : null}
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
          onExtend={onExtend}
          isLoading={isLoading}
          turnCount={turns.length}
          maxTurns={maxTurns}
          maxTurnsCeiling={maxTurnsCeiling}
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
  onExtend,
  isLoading,
  turnCount,
  maxTurns,
  maxTurnsCeiling,
}: {
  onSend: (message: string) => Promise<void>;
  onFinalize: () => Promise<void>;
  onExtend: (additionalTurns: number) => Promise<void>;
  isLoading: boolean;
  turnCount: number;
  maxTurns: number;
  maxTurnsCeiling: number;
}) {
  const [input, setInput] = useState('');
  const atCap = turnCount >= maxTurns;
  const atCeiling = maxTurns >= maxTurnsCeiling;
  const extendBy = Math.max(1, Math.min(5, maxTurnsCeiling - maxTurns));

  const handleSend = () => {
    if (!input.trim() || isLoading || atCap) return;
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
          disabled={isLoading || atCap}
        />
        <button
          className="rounded bg-primary px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={!input.trim() || isLoading || atCap}
          onClick={handleSend}
        >
          发送
        </button>
      </div>
      {atCap && (
        <div className="flex items-center justify-between gap-2 rounded border border-warning/40 bg-warning/5 px-2 py-1.5 text-xs text-text">
          {atCeiling ? (
            <span>已达全局上限（{maxTurns} 轮），请生成 Brief。</span>
          ) : (
            <>
              <span>已达轮次上限（{maxTurns} 轮），可继续扩展或现在生成 Brief。</span>
              <button
                className="rounded border border-primary px-2 py-1 text-primary hover:bg-primary/5 disabled:opacity-50"
                disabled={isLoading}
                onClick={() => void onExtend(extendBy)}
              >
                再聊 {extendBy} 轮
              </button>
            </>
          )}
        </div>
      )}
      {(turnCount >= 3 || atCap) && (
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

      <QualityGateCard brief={brief} />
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

/**
 * P2-3：选题质量门禁卡片。
 *
 * 展示后端读时重算的门禁报告（可证伪性结构 / naive baseline / 三轴评分）。
 * 阻塞级问题标红——这类问题会同时禁用阶段推进按钮。
 */
function QualityGateCard({ brief }: { brief: RQBrief }) {
  const report = brief.quality_report;
  if (!report) return null;

  const predictions = brief.falsification_predictions ?? [];
  const baseline = brief.naive_baseline ?? null;
  const quality = brief.idea_quality ?? null;
  const blockingIssues = report.issues.filter((issue) => issue.blocking);
  const advisoryIssues = report.issues.filter((issue) => !issue.blocking);

  return (
    <div className="mt-4 rounded border border-border bg-bg p-3">
      <div className="mb-2 flex items-center justify-between">
        <h4 className="text-xs font-medium text-text-muted">选题质量门禁</h4>
        <span
          className={`rounded px-2 py-0.5 text-xs ${
            VERDICT_TONE[report.verdict] ?? VERDICT_TONE.unrated
          }`}
        >
          {VERDICT_LABEL[report.verdict] ?? report.verdict}
        </span>
      </div>

      {blockingIssues.length > 0 ? (
        <IssueList title="阻塞问题" issues={blockingIssues} tone="error" />
      ) : null}
      {advisoryIssues.length > 0 ? (
        <IssueList title="改进建议" issues={advisoryIssues} tone="muted" />
      ) : null}

      {predictions.length > 0 ? (
        <div className="mt-2">
          <h5 className="mb-1 text-xs font-medium text-text-muted">可证伪性预测</h5>
          <ul className="space-y-1">
            {predictions.map((prediction, index) => (
              <li key={index} className="text-xs text-text">
                <span className="font-medium">{prediction.metric || '未指定指标'}</span>
                <span className="text-text-muted">
                  （预期{directionLabel(prediction.expected_direction)}
                  {prediction.executed
                    ? `，实测${directionLabel(prediction.observed_direction)}`
                    : '，未执行'}
                  ）
                </span>
                <p className="text-text-muted">
                  最小实验：{prediction.minimal_experiment || '（缺）'}
                </p>
                <p className="text-text-muted">
                  承重变量：{prediction.load_bearing_variable || '（缺）'}
                </p>
                <p className="text-text-muted">负控：{prediction.negative_control || '（缺）'}</p>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {baseline ? (
        <div className="mt-2">
          <h5 className="mb-1 text-xs font-medium text-text-muted">Naive Baseline</h5>
          <p className="text-xs text-text">最朴素版本：{baseline.naive_approach || '（缺）'}</p>
          <p className="text-xs text-text-muted">
            为什么已经不行：{baseline.why_insufficient || '（缺）'}
          </p>
        </div>
      ) : null}

      {quality && quality.axes.length > 0 ? (
        <div className="mt-2">
          <h5 className="mb-1 text-xs font-medium text-text-muted">选题质量评分</h5>
          <ul className="space-y-0.5">
            {quality.axes.map((axis) => (
              <li key={axis.axis} className="text-xs text-text">
                轴 {axis.axis}：{axis.score} 分
                {axis.evidence.length > 0 ? (
                  <span className="text-text-muted">（证据：{axis.evidence.join('；')}）</span>
                ) : null}
                {axis.rationale ? (
                  <span className="text-text-muted">— {axis.rationale}</span>
                ) : null}
              </li>
            ))}
          </ul>
          {quality.pairwise_wins + quality.pairwise_losses > 0 ? (
            <p className="text-xs text-text-muted">
              成对盲评：{quality.pairwise_wins} 胜 / {quality.pairwise_losses} 负
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function IssueList({
  title,
  issues,
  tone,
}: {
  title: string;
  issues: GateIssue[];
  tone: 'error' | 'muted';
}) {
  return (
    <div className="mb-1">
      <h5 className="text-xs font-medium text-text-muted">{title}</h5>
      <ul className="list-inside list-disc space-y-0.5">
        {issues.map((issue, index) => (
          <li
            key={`${issue.code}-${index}`}
            className={`text-xs ${tone === 'error' ? 'text-error' : 'text-text-muted'}`}
          >
            {issue.message}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** P2-3：门禁阻塞 → 阶段推进的禁用原因（只有阻塞级问题才禁用）。 */
function gateDisabledReason(brief: RQBrief | null): string | null {
  const report = brief?.quality_report;
  if (!report?.blocking) return null;
  const first = report.issues.find((issue) => issue.blocking);
  return first ? `选题质量门禁未通过：${first.message}` : '选题质量门禁未通过';
}

/** 指标方向 → 中文（未识别时回落到原值）。 */
function directionLabel(value: string): string {
  if (!value) return '未记录';
  return DIRECTION_LABEL[value] ?? value;
}
