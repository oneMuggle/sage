/**
 * 审稿报告展示（决策 / 改进路线图 / 审稿人 findings）。
 * 供流水线「模拟审稿」阶段与单环节审稿工具复用。
 */

import type { PeerReviewReport, ReviewFinding } from '../types';

// eslint-disable-next-line react-refresh/only-export-components
export const REVIEW_ROLE_LABELS: Record<string, string> = {
  methodology_reviewer: '方法论审稿人',
  domain_reviewer: '领域专家',
  devils_advocate: '对抗审稿人',
  journal_fit_reviewer: '期刊契合度审稿人',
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

export function ReviewReportView({ report }: { report: PeerReviewReport }) {
  const isRejected = report.decision === 'reject';
  return (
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
          <p className="mt-2 whitespace-pre-wrap text-xs text-text-muted">{report.rationale}</p>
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
                <li key={`${item.priority}-${item.description}`} className="text-sm text-text">
                  <span className="mr-2 text-text-muted">{item.priority}.</span>
                  {item.description}
                </li>
              ))}
          </ol>
        </section>
      )}

      <section className="flex flex-col gap-3">
        <h3 className="text-xs font-medium uppercase tracking-wide text-text-muted">审稿人意见</h3>
        {report.reviewer_reports.map((review) => (
          <div key={review.role} className="rounded border border-border bg-surface p-3">
            <div className="flex items-center gap-2">
              <span className="text-sm font-medium text-text">
                {REVIEW_ROLE_LABELS[review.role] ?? review.role}
              </span>
              <span className="text-xs text-text-muted">反驳强度 {review.rebuttal_strength}/5</span>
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
            {review.summary && <p className="mt-1 text-xs text-text-muted">{review.summary}</p>}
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
  );
}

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
