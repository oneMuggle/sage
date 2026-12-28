/**
 * GoalProposalRenderer — goal_draft 专用工具卡（v56）。
 *
 * 对话侧立项提案卡：展示目标名称/描述、完成契约、检查点、质量门禁、
 * 预算与验收模式；提供「确认立项」（POST /goals/proposals/{id}/confirm）
 * 与「忽略」（dismiss）。确认前目标不存在 —— 提案只是提案。
 *
 * 数据来源优先级：工具结果结构化 JSON（含后端归一化后的 proposal）→
 * 工具入参 args（流式/结果缺失时兜底）。
 */
import { Check, FileCheck2, Target, X } from 'lucide-react';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';

import * as goalApi from '../../../entities/autonomous-goals/goalApi';
import type { GoalProposalPayload } from '../../../entities/autonomous-goals/types';
import type { ToolCall } from '../../../shared/lib/store';
import { parseStructuredToolResult } from '../../../shared/lib/toolCallEnvelope';

import { ToolCallCard } from './ToolCallCard';

const PROPOSAL_ID_RE = /goalprop_[0-9a-f]{12}/;

export interface ParsedGoalProposal {
  proposalId: string | null;
  payload: Partial<GoalProposalPayload> | null;
}

/** 从工具结果/入参解析提案 ID 与内容（result 结构化 JSON 优先）。 */
// eslint-disable-next-line react-refresh/only-export-components
export function parseGoalProposal(tc: Pick<ToolCall, 'args' | 'result'>): ParsedGoalProposal {
  const structured = parseStructuredToolResult(tc.result);
  const content =
    structured && typeof structured.content === 'object' && structured.content !== null
      ? (structured.content as Record<string, unknown>)
      : null;
  let proposalId: string | null = null;
  let payload: Partial<GoalProposalPayload> | null = null;
  if (content && typeof content.proposal_id === 'string') {
    proposalId = content.proposal_id;
  }
  if (content && typeof content.proposal === 'object' && content.proposal !== null) {
    payload = content.proposal as Partial<GoalProposalPayload>;
  }
  if (!proposalId && typeof tc.result === 'string') {
    const match = tc.result.match(PROPOSAL_ID_RE);
    if (match) proposalId = match[0];
  }
  if (!payload) {
    const args = tc.args ?? {};
    payload = {
      name: typeof args.name === 'string' ? args.name : undefined,
      description: typeof args.description === 'string' ? args.description : undefined,
      contract:
        args.contract && typeof args.contract === 'object'
          ? (args.contract as GoalProposalPayload['contract'])
          : null,
      checkpoints: Array.isArray(args.checkpoints)
        ? (args.checkpoints as GoalProposalPayload['checkpoints'])
        : [],
      quality_gates: Array.isArray(args.quality_gates)
        ? (args.quality_gates as GoalProposalPayload['quality_gates'])
        : [],
      require_acceptance:
        typeof args.require_acceptance === 'boolean' ? args.require_acceptance : true,
    };
  }
  return { proposalId, payload };
}

type ActionState = 'idle' | 'confirming' | 'confirmed' | 'dismissing' | 'dismissed' | 'error';

export function GoalProposalRenderer({ tc }: { tc: ToolCall }) {
  const navigate = useNavigate();
  const { proposalId, payload } = parseGoalProposal(tc);
  const [state, setState] = useState<ActionState>('idle');
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [createdGoalId, setCreatedGoalId] = useState<string | null>(null);

  const name = typeof payload?.name === 'string' ? payload.name : '（未命名目标）';
  const description = typeof payload?.description === 'string' ? payload.description : '';
  const contract = payload?.contract ?? null;
  const contractEntries = contract
    ? (
        [
          ['成果', contract.outcome],
          ['验收依据', contract.verification],
          ['约束', contract.constraints],
          ['边界', contract.boundaries],
          ['停损条件', contract.stop_when],
        ] as Array<[string, string]>
      ).filter(([, value]) => typeof value === 'string' && value.trim().length > 0)
    : [];
  const checkpoints = Array.isArray(payload?.checkpoints) ? payload.checkpoints : [];
  const gates = Array.isArray(payload?.quality_gates) ? payload.quality_gates : [];
  const requireAcceptance = payload?.require_acceptance !== false;

  const confirmProposal = async () => {
    if (!proposalId || state === 'confirming') return;
    setState('confirming');
    setErrorMessage(null);
    try {
      const result = await goalApi.confirmGoalProposal(proposalId);
      setCreatedGoalId(result.goal.id);
      setState('confirmed');
    } catch (err: unknown) {
      setErrorMessage(err instanceof Error ? err.message : String(err));
      setState('error');
    }
  };

  const dismissProposal = async () => {
    if (!proposalId || state === 'dismissing') return;
    setState('dismissing');
    setErrorMessage(null);
    try {
      await goalApi.dismissGoalProposal(proposalId);
      setState('dismissed');
    } catch (err: unknown) {
      setErrorMessage(err instanceof Error ? err.message : String(err));
      setState('error');
    }
  };

  const actionLabel =
    state === 'confirmed'
      ? '已立项'
      : state === 'dismissed'
        ? '已忽略'
        : state === 'confirming'
          ? '立项中...'
          : state === 'dismissing'
            ? '忽略中...'
            : state === 'error'
              ? '操作失败'
              : '待用户确认';

  return (
    <ToolCallCard
      tc={tc}
      toolName={tc.name}
      title={
        <span className="flex items-center gap-1.5 min-w-0">
          <Target className="w-3.5 h-3.5 text-primary shrink-0" aria-hidden="true" />
          <span className="font-medium shrink-0">目标立项提案</span>
          <span className="text-text-secondary truncate max-w-[240px]" title={name}>
            {name}
          </span>
        </span>
      }
      summary={
        <span data-testid="goal-proposal-status" className="text-ui-2xs text-text-secondary">
          {actionLabel}
        </span>
      }
      defaultCollapsed
    >
      <div data-testid="goal-proposal-card" className="space-y-2 text-ui-2xs text-text-secondary">
        {description && <div className="text-text">{description}</div>}

        {contractEntries.length > 0 && (
          <div className="space-y-0.5">
            <div className="font-medium text-text">完成契约</div>
            {contractEntries.map(([label, value]) => (
              <div key={label}>
                <span className="text-text-muted">{label}：</span>
                {value}
              </div>
            ))}
          </div>
        )}

        {checkpoints.length > 0 && (
          <div className="space-y-0.5">
            <div className="font-medium text-text">验收检查点（{checkpoints.length}）</div>
            <ul className="space-y-0.5">
              {checkpoints.map((cp, index) => (
                <li key={cp?.id ?? index}>
                  · {cp?.description}
                  {cp?.verification_command ? `（命令：${cp.verification_command}）` : ''}
                </li>
              ))}
            </ul>
          </div>
        )}

        {gates.length > 0 && (
          <div className="space-y-0.5">
            <div className="font-medium text-text">质量门禁（每轮执行）</div>
            <ul className="space-y-0.5 font-mono">
              {gates.map((gate, index) => (
                <li key={index}>· {gate?.command}</li>
              ))}
            </ul>
          </div>
        )}

        <div className="text-text-muted">
          完成后：{requireAcceptance ? '进入待验收，等你确认' : '自动完成'}
        </div>

        {errorMessage && <div className="text-error">{errorMessage}</div>}

        <div className="flex items-center gap-1.5 pt-1">
          {state === 'confirmed' && createdGoalId ? (
            <button
              type="button"
              onClick={() => navigate(`/goals/${encodeURIComponent(createdGoalId)}`)}
              className="inline-flex items-center gap-1 rounded border border-primary/40 bg-primary/10 px-2 py-0.5 text-primary hover:bg-primary/20"
            >
              <FileCheck2 className="w-3 h-3" aria-hidden="true" />
              查看目标
            </button>
          ) : proposalId && state !== 'dismissed' ? (
            <>
              <button
                type="button"
                disabled={state === 'confirming' || state === 'dismissing'}
                onClick={() => void confirmProposal()}
                className="inline-flex items-center gap-1 rounded border border-primary/40 bg-primary/10 px-2 py-0.5 text-primary hover:bg-primary/20 disabled:opacity-50"
              >
                <Check className="w-3 h-3" aria-hidden="true" />
                确认立项
              </button>
              <button
                type="button"
                disabled={state === 'confirming' || state === 'dismissing'}
                onClick={() => void dismissProposal()}
                className="inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-text-muted hover:text-error disabled:opacity-50"
              >
                <X className="w-3 h-3" aria-hidden="true" />
                忽略
              </button>
            </>
          ) : state === 'dismissed' ? (
            <span className="text-text-muted">已忽略该提案</span>
          ) : (
            <span className="text-text-muted">提案生成中…</span>
          )}
        </div>
      </div>
    </ToolCallCard>
  );
}
