/**
 * 单环节工具：模拟审稿（4 专业角色 + 编辑综合）。
 *
 * 直接调用 peer_review/run（不依赖流水线状态）；关联项目时用其文献池做证据绑定。
 */

import { useState } from 'react';

import { peerReviewApi } from '../../../shared/api/peerReviewApi';
import { ReviewReportView } from '../components/ReviewReportView';
import type { PeerReviewReport } from '../types';

import { StandaloneDraftInput } from './StandaloneDraftInput';

export function ReviewTool({ projectId }: { projectId: string | null }) {
  const [draft, setDraft] = useState('');
  const [venue, setVenue] = useState('');
  const [report, setReport] = useState<PeerReviewReport | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!draft.trim() || running) return;
    setRunning(true);
    setError(null);
    try {
      const targetVenue = venue.trim();
      const next = targetVenue
        ? await peerReviewApi.run(projectId ?? '', draft, '', undefined, targetVenue)
        : await peerReviewApi.run(projectId ?? '', draft);
      setReport(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : '运行审稿失败');
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">模拟审稿</h2>
          <p className="mt-0.5 text-xs text-text-muted">
            4 个专业审稿角色 + 编辑综合，给出决策与改进路线图。关联项目时用其文献池校验证据。
          </p>
        </div>
        <button
          className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void run()}
          disabled={!draft.trim() || running}
        >
          {running ? '审稿中...' : report ? '重新审稿' : '运行审稿'}
        </button>
      </div>
      <div className="flex items-center gap-2 text-xs text-text-muted">
        <label htmlFor="standalone-review-venue">目标期刊/会议</label>
        <input
          id="standalone-review-venue"
          className="min-w-0 flex-1 rounded border border-border bg-bg-subtle px-2 py-1 text-xs text-text placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="可选，供 Journal-Fit 审稿人评估契合度（如 NeurIPS）"
          value={venue}
          onChange={(event) => setVenue(event.target.value)}
        />
      </div>
      <StandaloneDraftInput value={draft} onChange={setDraft} disabled={running} />
      {error && (
        <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">{error}</p>
      )}
      {report ? (
        <ReviewReportView report={report} />
      ) : !running ? (
        <p className="py-4 text-center text-sm text-text-muted">粘贴稿件后点击「运行审稿」开始。</p>
      ) : null}
    </div>
  );
}
