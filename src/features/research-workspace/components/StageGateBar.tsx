/**
 * 阶段门禁条：确认/跳过当前阶段 checkpoint 并推进流水线。
 *
 * - PENDING：备注输入 + 「确认并进入下一阶段」主按钮；非强制阶段可「跳过」（需填理由）
 * - 已确认/已跳过但未推进（如网络失败）：主按钮变为「进入下一阶段」重试
 *
 * 对应后端 POST /checkpoints/{id}/confirm|skip + /advance 组合语义。
 */

import { useState } from 'react';

import { findPendingCheckpoint, useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { PipelineStageValue } from '../types';

/** 强制确认阶段（与后端 MANDATORY_STAGES 对齐）。 */
export const MANDATORY_STAGES: ReadonlySet<PipelineStageValue> = new Set([
  'pre_integrity',
  'review',
  'post_integrity',
]);

interface StageGateBarProps {
  /** 前置条件不满足时禁用推进按钮（如草稿为空） */
  disabledReason?: string | null;
  /** 确认时附带的决策（REVIEW 阶段传入 report.decision） */
  decision?: string;
  /** 推进时透传的完整性检查结果（PRE/POST_INTEGRITY 阶段） */
  integrityPassed?: boolean;
  /** 主按钮文案 */
  confirmLabel?: string;
  /** 覆盖默认跳过权限（默认仅非强制阶段可跳过） */
  canSkip?: boolean;
}

export function StageGateBar({
  disabledReason = null,
  decision,
  integrityPassed,
  confirmLabel = '确认并进入下一阶段',
  canSkip,
}: StageGateBarProps) {
  const pipelineState = useResearchWorkspaceStore((s) => s.pipelineState);
  const loading = useResearchWorkspaceStore((s) => s.loading);
  const error = useResearchWorkspaceStore((s) => s.error);
  const completeStageAndAdvance = useResearchWorkspaceStore((s) => s.completeStageAndAdvance);
  const skipStageAndAdvance = useResearchWorkspaceStore((s) => s.skipStageAndAdvance);
  const [note, setNote] = useState('');
  const [skipping, setSkipping] = useState(false);
  const [skipReason, setSkipReason] = useState('');

  if (!pipelineState || pipelineState.status === 'completed') return null;

  const pending = findPendingCheckpoint(pipelineState);
  const skipAllowed = canSkip ?? !MANDATORY_STAGES.has(pipelineState.current_stage);
  const blocked = Boolean(disabledReason);

  const handleConfirm = () => {
    if (blocked || loading || skipping) return;
    void completeStageAndAdvance({
      decision,
      note: note.trim() || undefined,
      integrityPassed,
    });
  };

  const handleSkipConfirm = () => {
    const reason = skipReason.trim();
    if (!reason || blocked || loading) return;
    setSkipping(false);
    setSkipReason('');
    void skipStageAndAdvance(reason);
  };

  return (
    <div className="border-t border-border bg-surface px-4 py-2">
      {error ? <p className="mb-1 text-xs text-error">{error}</p> : null}
      <div className="flex items-center gap-2">
        <span className={`shrink-0 text-xs ${pending ? 'text-text-muted' : 'text-success'}`}>
          {pending ? '本阶段待确认' : '本阶段已确认'}
        </span>
        {pending ? (
          <input
            className="min-w-0 flex-1 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
            placeholder="确认备注（可选）"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            disabled={loading || blocked}
          />
        ) : (
          <span className="min-w-0 flex-1 text-xs text-text-muted">
            {disabledReason ?? '可继续推进到下一阶段'}
          </span>
        )}
        {pending && disabledReason ? (
          <span className="shrink-0 text-xs text-text-muted">{disabledReason}</span>
        ) : null}
        {pending && skipAllowed && !skipping ? (
          <button
            className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text-muted hover:bg-bg-hover disabled:opacity-50"
            onClick={() => setSkipping(true)}
            disabled={loading || blocked}
            title="跳过本阶段（需填写理由）"
          >
            跳过本阶段
          </button>
        ) : null}
        <button
          className="shrink-0 rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
          onClick={handleConfirm}
          disabled={loading || blocked || skipping}
        >
          {loading ? '处理中...' : pending ? confirmLabel : '进入下一阶段'}
        </button>
      </div>
      {pending && skipAllowed && skipping ? (
        <div className="mt-2 flex items-center gap-2">
          <input
            className="min-w-0 flex-1 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
            placeholder="跳过理由（必填）"
            value={skipReason}
            onChange={(e) => setSkipReason(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                handleSkipConfirm();
              }
              if (e.key === 'Escape') {
                setSkipping(false);
                setSkipReason('');
              }
            }}
            autoFocus
            disabled={loading || blocked}
          />
          <button
            className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
            onClick={handleSkipConfirm}
            disabled={loading || blocked || !skipReason.trim()}
          >
            确认跳过
          </button>
          <button
            className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text-muted hover:bg-bg-hover disabled:opacity-50"
            onClick={() => {
              setSkipping(false);
              setSkipReason('');
            }}
            disabled={loading}
          >
            取消
          </button>
        </div>
      ) : null}
    </div>
  );
}
