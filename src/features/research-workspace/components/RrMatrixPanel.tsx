/**
 * R&R 追溯矩阵面板：审稿改进路线图项 → 修订补丁 → 复验状态。
 *
 * 调 revisionCoachApi.rrMatrix（确定性，无 LLM）。随会话更新（updated_at）与
 * 稿件变化自动刷新，也可手动刷新。
 */

import { useCallback, useEffect, useState } from 'react';

import { revisionCoachApi } from '../../../shared/api/revisionCoachApi';
import type { PeerReviewReport, RevisionSession, RrMatrixView } from '../types';

const STATUS_LABELS: Record<string, string> = {
  applied: '已修订',
  patch_pending: '待应用补丁',
  addressed: '已回应',
  open: '未处理',
};

const STATUS_CLASS: Record<string, string> = {
  applied: 'text-success',
  patch_pending: 'text-primary',
  addressed: 'text-text',
  open: 'text-text-muted',
};

interface RrMatrixPanelProps {
  session: RevisionSession;
  report: PeerReviewReport | null;
  draft: string;
  /** 修订前基线稿；提供时后端附带修订防漂移评估（drift）。 */
  previousDraft?: string;
}

export function RrMatrixPanel({ session, report, draft, previousDraft }: RrMatrixPanelProps) {
  const [matrix, setMatrix] = useState<RrMatrixView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const findings = report
        ? report.reviewer_reports.flatMap((reviewer) =>
            reviewer.findings.map((finding) => ({
              role: finding.role,
              severity: finding.severity,
              title: finding.title,
              evidence: finding.evidence ?? '',
              evidence_ok: finding.evidence_ok !== false,
            })),
          )
        : [];
      setMatrix(
        await revisionCoachApi.rrMatrix(
          session.id,
          previousDraft ? { draft, findings, previousDraft } : { draft, findings },
        ),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : '矩阵加载失败');
    } finally {
      setLoading(false);
    }
  }, [session.id, draft, report, previousDraft]);

  useEffect(() => {
    void load();
  }, [load, session.updated_at]);

  const summary = matrix?.summary;

  return (
    <div className="rounded border border-border bg-surface p-3 text-xs">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-sm font-medium text-text">R&R 追溯矩阵</span>
        <span className="text-text-muted">审稿改进项 → 修订补丁 → 复验状态</span>
        <button
          className="ml-auto rounded border border-border px-2 py-0.5 text-text-muted hover:bg-bg-hover hover:text-text disabled:opacity-50"
          onClick={() => void load()}
          disabled={loading}
        >
          {loading ? '刷新中...' : '刷新'}
        </button>
      </div>
      {error && (
        <p className="mb-2 rounded border border-error/30 bg-error/5 p-2 text-error">{error}</p>
      )}
      {matrix ? (
        <>
          <p className="mb-2 text-text-muted">
            共 {summary?.total ?? 0} 条 · 已修订 {summary?.applied ?? 0}（复验通过{' '}
            {summary?.verified ?? 0}
            {summary && summary.verification_failed > 0
              ? `，未通过 ${summary.verification_failed}`
              : ''}
            ）· 待应用补丁 {summary?.patch_pending ?? 0} · 已回应 {summary?.addressed ?? 0} · 未处理{' '}
            {summary?.open ?? 0}
          </p>
          {session.status === 'round_completed' &&
            summary &&
            summary.total > 0 &&
            summary.open === 0 &&
            summary.patch_pending === 0 &&
            summary.verification_failed === 0 && (
              <p className="mb-2 rounded border border-success/30 bg-success/5 p-2 text-success">
                路线图项已全部处理，可直接确认修订完成进入终检（早停，无需开启下一轮）。
              </p>
            )}
          {session.status === 'max_rounds_reached' &&
            summary &&
            (summary.open > 0 || summary.patch_pending > 0 || summary.verification_failed > 0) && (
              <p className="mb-2 rounded border border-warning/40 bg-warning/5 p-2 text-warning">
                已达修订轮次上限：仍有 {summary.open} 项未处理 / {summary.patch_pending}{' '}
                项补丁待应用
                {summary.verification_failed > 0
                  ? `（另有 ${summary.verification_failed} 项复验未过）`
                  : ''}
                ，确认后将带警告进入终检。
              </p>
            )}
          {matrix.items.length > 0 ? (
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="text-text-muted">
                  <th className="border-b border-border py-1 pr-2 font-normal">#</th>
                  <th className="border-b border-border py-1 pr-2 font-normal">审稿改进项</th>
                  <th className="border-b border-border py-1 pr-2 font-normal">补丁</th>
                  <th className="border-b border-border py-1 pr-2 font-normal">轮次</th>
                  <th className="border-b border-border py-1 pr-2 font-normal">状态</th>
                  <th className="border-b border-border py-1 font-normal">复验</th>
                </tr>
              </thead>
              <tbody>
                {matrix.items.map((row) => (
                  <tr key={row.priority} className="align-top">
                    <td className="border-b border-border py-1 pr-2 text-text-muted">
                      {row.priority}
                    </td>
                    <td className="border-b border-border py-1 pr-2 text-text">{row.item}</td>
                    <td className="border-b border-border py-1 pr-2 text-text-muted">
                      {row.patches_total > 0 ? `${row.patches_applied}/${row.patches_total}` : '—'}
                    </td>
                    <td className="border-b border-border py-1 pr-2 text-text-muted">
                      {row.rounds.length > 0
                        ? row.rounds.map((round) => `第${round}轮`).join('、')
                        : '—'}
                    </td>
                    <td
                      className={`border-b border-border py-1 pr-2 ${
                        STATUS_CLASS[row.status] ?? ''
                      }`}
                    >
                      {STATUS_LABELS[row.status] ?? row.status}
                    </td>
                    <td
                      className={`border-b border-border py-1 ${
                        row.verified === true
                          ? 'text-success'
                          : row.verified === false
                            ? 'text-error'
                            : 'text-text-muted'
                      }`}
                    >
                      {row.verified === true ? '✔ 通过' : row.verified === false ? '✘ 未过' : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="text-text-muted">修订路线图为空，暂无矩阵行。</p>
          )}
          {matrix.findings_check && (
            <p className="mt-2 text-text-muted">
              审稿意见原文复验：{matrix.findings_check.checked} 条带逐字证据的意见中，
              {matrix.findings_check.resolved} 条原证据片段已不在稿件中（可能已修复），
              {matrix.findings_check.still_present} 条仍在；
              {matrix.findings_check.unverifiable} 条不可复验
            </p>
          )}
          {matrix.drift && (
            <div className="mt-2 rounded border border-border bg-bg p-2">
              <p className="text-text">
                修订防漂移：
                {matrix.drift.status === 'clean'
                  ? '未发现断言强度/数字/引用漂移'
                  : matrix.drift.status === 'disposed'
                    ? `发现 ${matrix.drift.findings.length} 条漂移，已全部处置`
                    : `发现 ${matrix.drift.findings.length} 条漂移，${matrix.drift.pending_count} 条待处置`}
                {matrix.drift.token_pending ? '；数字/引用 token 发生变化，待确认' : ''}
              </p>
              {matrix.drift.findings.length > 0 && (
                <ul className="mt-1 space-y-1 text-text-muted">
                  {matrix.drift.findings.map((finding, index) => (
                    <li key={index}>
                      · {finding.detail}：「{finding.old_text}」→「{finding.new_text}」
                    </li>
                  ))}
                </ul>
              )}
              {!matrix.drift.token_conservation.ok && (
                <p className="mt-1 text-warning">
                  token 变化：数字 +
                  {matrix.drift.token_conservation.numbers.added.join('、') || '无'} / −
                  {matrix.drift.token_conservation.numbers.removed.join('、') || '无'}；引用 +
                  {matrix.drift.token_conservation.citations.added.join('、') || '无'} / −
                  {matrix.drift.token_conservation.citations.removed.join('、') || '无'}
                </p>
              )}
            </div>
          )}
        </>
      ) : !error ? (
        <p className="text-text-muted">加载中...</p>
      ) : null}
    </div>
  );
}
