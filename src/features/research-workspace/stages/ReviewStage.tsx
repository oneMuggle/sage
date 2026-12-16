/**
 * 模拟审稿阶段：4 专业角色 + 编辑综合的评审面板。
 *
 * 展示决策、改进路线图与各审稿人 findings（severity 标注），
 * 按审稿决策推进流水线（accept → 定稿；minor/major → 修订；reject 终止）。
 */

import { memo, useEffect, useState } from 'react';

import { peerReviewApi } from '../../../shared/api/peerReviewApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { DraftImportDialog } from '../components/DraftImportDialog';
import { REVIEW_ROLE_LABELS, ReviewReportView } from '../components/ReviewReportView';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

export const ReviewStage = memo(function ReviewStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const draft = useResearchWorkspaceStore((s) => s.draft);
  const report = useResearchWorkspaceStore((s) => s.peerReviewReport);
  const setPeerReviewReport = useResearchWorkspaceStore((s) => s.setPeerReviewReport);
  const setViewingStage = useResearchWorkspaceStore((s) => s.setViewingStage);

  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [roles, setRoles] = useState<string[]>([]);
  const [importOpen, setImportOpen] = useState(false);
  const [venue, setVenue] = useState('');

  useEffect(() => {
    let cancelled = false;
    peerReviewApi
      .roles()
      .then((list) => {
        if (!cancelled) setRoles(list);
      })
      .catch(() => {
        /* 角色列表仅用于展示，失败时静默降级 */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const hasDraft = draft.trim().length > 0;
  const isRejected = report?.decision === 'reject';

  const runReview = async () => {
    if (!activeProjectId || !hasDraft || running) return;
    setRunning(true);
    setRunError(null);
    try {
      const targetVenue = venue.trim();
      const next = targetVenue
        ? await peerReviewApi.run(activeProjectId, draft, '', undefined, targetVenue)
        : await peerReviewApi.run(activeProjectId, draft);
      setPeerReviewReport(next);
      // 产物链：审稿报告摘要登记（报告本身不落盘，metadata 为快照）。
      const findings = next.reviewer_reports.reduce(
        (count, reviewer) => count + reviewer.findings.length,
        0,
      );
      void researchPipelineApi
        .recordArtifact(activeProjectId, {
          stage: 'review',
          kind: 'review_report',
          metadata: {
            decision: next.decision,
            findings,
            roadmap: next.roadmap.length,
          },
        })
        .catch(() => {
          /* 产物记录失败不影响主流程 */
        });
    } catch (err) {
      setRunError(err instanceof Error ? err.message : '运行审稿失败');
    } finally {
      setRunning(false);
    }
  };

  const actions = (
    <button
      className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
      onClick={() => void runReview()}
      disabled={!hasDraft || running}
    >
      {running ? '审稿中...' : report ? '重新审稿' : '运行审稿'}
    </button>
  );

  return (
    <StageShell
      title="模拟审稿"
      description="4 个专业审稿角色 + 编辑综合，给出决策与改进路线图。"
      actions={actions}
    >
      <div className="flex-1 overflow-y-auto p-4">
        <div className="mb-3 flex items-center gap-2 text-xs text-text-muted">
          <label htmlFor="review-venue">目标期刊/会议</label>
          <input
            id="review-venue"
            className="min-w-0 flex-1 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
            placeholder="可选，供 Journal-Fit 审稿人评估契合度（如 Nature Machine Intelligence / NeurIPS）"
            value={venue}
            onChange={(event) => setVenue(event.target.value)}
          />
        </div>
        {!hasDraft && (
          <p className="mb-3 rounded bg-bg-hover p-3 text-sm text-text-muted">
            稿件为空，无法审稿。
            <button
              className="ml-1 text-primary underline"
              onClick={() => setViewingStage('writing')}
            >
              前往写作阶段
            </button>
            <span className="mx-1">或</span>
            <button className="text-primary underline" onClick={() => setImportOpen(true)}>
              导入已有稿件
            </button>
          </p>
        )}
        {roles.length > 0 && (
          <div className="mb-3 flex flex-wrap gap-1">
            {roles.map((role) => (
              <span
                key={role}
                className="rounded bg-bg-hover px-1.5 py-0.5 text-xs text-text-muted"
              >
                {REVIEW_ROLE_LABELS[role] ?? role}
              </span>
            ))}
          </div>
        )}
        {runError && (
          <p className="mb-3 rounded border border-error/30 bg-error/5 p-2 text-sm text-error">
            {runError}
          </p>
        )}

        {report ? (
          <ReviewReportView report={report} />
        ) : (
          <p className="py-6 text-center text-sm text-text-muted">
            {running ? '审稿面板运行中...' : '点击「运行审稿」开始。'}
          </p>
        )}
      </div>
      <StageGateBar
        confirmLabel="按决策推进"
        decision={report?.decision}
        disabledReason={!report ? '请先运行审稿' : isRejected ? 'REJECT 决策终止流水线' : null}
      />
      <DraftImportDialog open={importOpen} onClose={() => setImportOpen(false)} />
    </StageShell>
  );
});
