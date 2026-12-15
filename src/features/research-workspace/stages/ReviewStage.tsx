/**
 * 模拟审稿阶段：3 专业角色 + 编辑综合的评审面板。
 *
 * 展示决策、改进路线图与各审稿人 findings（severity 标注），
 * 按审稿决策推进流水线（accept → 定稿；minor/major → 修订；reject 终止）。
 */

import { memo, useEffect, useState } from 'react';

import { peerReviewApi } from '../../../shared/api/peerReviewApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { DraftImportDialog } from '../components/DraftImportDialog';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { ReviewFinding } from '../types';

const ROLE_LABELS: Record<string, string> = {
  methodology_reviewer: '方法论审稿人',
  domain_reviewer: '领域专家',
  devils_advocate: '对抗审稿人',
  editorial_synthesizer: '编辑综合',
};

const DECISION_LABELS: Record<string, string> = {
  accept: '接收',
  minor: '小修',
  major: '大修',
  reject: '拒稿',
};

const SEVERITY_LABELS: Record<string, string> = {
  critical: '严重',
  major: '重要',
  minor: '次要',
  comment: '建议',
};

const SEVERITY_CLASS: Record<string, string> = {
  critical: 'text-error',
  major: 'text-error',
  minor: 'text-primary',
  comment: 'text-text-muted',
};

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
      const next = await peerReviewApi.run(activeProjectId, draft);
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
      description="3 个专业审稿角色 + 编辑综合，给出决策与改进路线图。"
      actions={actions}
    >
      <div className="flex-1 overflow-y-auto p-4">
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
                {ROLE_LABELS[role] ?? role}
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
          <div className="flex flex-col gap-4">
            <div className="rounded border border-border bg-surface p-3">
              <div className="flex items-center gap-2">
                <span className="text-sm text-text-muted">编辑决策</span>
                <span className="text-sm font-medium text-text">
                  {DECISION_LABELS[report.decision] ?? report.decision}
                </span>
                {isRejected && <span className="text-xs text-error">拒稿决策终止流水线</span>}
              </div>
              {report.rationale && (
                <p className="mt-2 whitespace-pre-wrap text-xs text-text-muted">
                  {report.rationale}
                </p>
              )}
              {report.grounding && (
                <p
                  className={`mt-2 text-xs ${
                    report.grounding.unbound_count > 0 ? 'text-error' : 'text-text-muted'
                  }`}
                >
                  {report.grounding.checked
                    ? `证据绑定：对照文献池 ${report.grounding.paper_count} 篇${
                        report.grounding.unbound_count > 0
                          ? `，${report.grounding.unbound_count} 条意见未绑定证据`
                          : '，全文证据均可核验'
                      }`
                    : '逐字证据已校验；文献池未参与 cite key 核对（未找到护照）'}
                </p>
              )}
            </div>

            {report.roadmap.length > 0 && (
              <section>
                <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-text-muted">
                  改进路线图
                </h3>
                <ol className="space-y-1">
                  {[...report.roadmap]
                    .sort((a, b) => a.priority - b.priority)
                    .map((item) => (
                      <li
                        key={`${item.priority}-${item.description}`}
                        className="text-sm text-text"
                      >
                        <span className="mr-2 text-text-muted">{item.priority}.</span>
                        {item.description}
                      </li>
                    ))}
                </ol>
              </section>
            )}

            <section className="flex flex-col gap-3">
              <h3 className="text-xs font-medium uppercase tracking-wide text-text-muted">
                审稿人意见
              </h3>
              {report.reviewer_reports.map((review) => (
                <div key={review.role} className="rounded border border-border bg-surface p-3">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-text">
                      {ROLE_LABELS[review.role] ?? review.role}
                    </span>
                    <span className="text-xs text-text-muted">
                      反驳强度 {review.rebuttal_strength}/5
                    </span>
                    {typeof review.bound_count === 'number' && (
                      <span
                        className={`text-xs ${
                          (review.unbound_count ?? 0) > 0 ? 'text-error' : 'text-text-muted'
                        }`}
                      >
                        证据 {review.bound_count}/{review.bound_count + (review.unbound_count ?? 0)}
                      </span>
                    )}
                  </div>
                  {review.summary && (
                    <p className="mt-1 text-xs text-text-muted">{review.summary}</p>
                  )}
                  {review.findings.length > 0 && (
                    <ul className="mt-2 space-y-2">
                      {review.findings.map((finding, idx) => (
                        <FindingRow key={idx} finding={finding} />
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </section>
          </div>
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

function FindingRow({ finding }: { finding: ReviewFinding }) {
  const unbound = finding.evidence_ok === false;
  const evidence =
    finding.evidence && finding.evidence.length > 120
      ? `${finding.evidence.slice(0, 120)}…`
      : finding.evidence;
  return (
    <li className="rounded bg-bg p-2">
      <div className="flex items-center gap-2">
        <span className={`text-xs font-medium ${SEVERITY_CLASS[finding.severity] ?? ''}`}>
          [{SEVERITY_LABELS[finding.severity] ?? finding.severity}]
        </span>
        <span className="text-sm text-text">{finding.title}</span>
        {unbound && <span className="rounded bg-error/10 px-1 text-xs text-error">未绑定证据</span>}
        {finding.location && (
          <span className="ml-auto text-xs text-text-muted">{finding.location}</span>
        )}
      </div>
      {finding.detail && <p className="mt-1 text-xs text-text-muted">{finding.detail}</p>}
      {finding.suggestion && <p className="mt-1 text-xs text-text">建议：{finding.suggestion}</p>}
      {evidence ? (
        <p className="mt-1 text-xs italic text-text-muted">证据：「{evidence}」</p>
      ) : unbound ? (
        <p className="mt-1 text-xs text-text-muted">证据：未能引用稿件原文</p>
      ) : null}
    </li>
  );
}
