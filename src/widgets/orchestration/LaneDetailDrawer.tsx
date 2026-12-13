// src/widgets/orchestration/LaneDetailDrawer.tsx
/**
 * Lane detail drawer — slides in from the right when a lane card is clicked
 * on the LaneBoard. Shows:
 * - Lane header (id, agent, status)
 * - Delivery package (A4): acceptance state, worktree path, acceptance checks
 *   (parsed from the lane.acceptance.completed event), merge/audit info
 * - Decision zone for succeeded-but-undecided lanes: reason input + Accept /
 *   Reject buttons wired to laneBoardStore.decide().
 *
 * Degradation: acceptance-check loading failure only empties that section —
 * it never blocks the decision zone.
 */
import { useEffect, useMemo, useState } from 'react';

import { useLaneBoardStore } from '../../entities/orchestration/laneBoardStore';
import { useRunControlStore } from '../../entities/orchestration/runControlStore';
import { orchestrationClient } from '../../shared/api/orchestrationClient';
import type { Lane, LaneEvent } from '../../shared/api/types';
import { useI18n } from '../../shared/lib/i18n';

import { PlanRevisionPanel } from './PlanRevisionPanel';
import { TaskDependencyGraph } from './TaskDependencyGraph';

interface AcceptanceCheckView {
  name: string;
  passed: boolean;
  skipped: boolean;
  summary: string;
}

interface MergeInfoView {
  code: string;
  branch: string;
  mergeHead: string;
  filesChanged: string[];
}

interface TddEvidenceView {
  mode: 'tdd' | 'fast' | string;
  rounds: number;
  redSeen: boolean;
  greenSeen: boolean;
  violations: number;
  testCommands: string[];
}

function toStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((v): v is string => typeof v === 'string');
}

function parseChecks(event: LaneEvent | undefined): AcceptanceCheckView[] | null {
  if (!event) return null;
  const raw: unknown = event.metadata.checks;
  if (!Array.isArray(raw)) return null;
  // 名为 diff 的是产物摘要项，归摘要段独立展示，不进检查列表。
  return raw
    .map((c) => {
      const item: Record<string, unknown> =
        typeof c === 'object' && c !== null ? (c as Record<string, unknown>) : {};
      return {
        name: typeof item.name === 'string' ? item.name : '?',
        passed: item.passed === true,
        skipped: item.skipped === true,
        summary: typeof item.summary === 'string' ? item.summary : '',
      };
    })
    .filter((c) => c.name !== 'diff');
}

function parseMergeInfo(metadata: Record<string, unknown>): MergeInfoView | null {
  const raw: unknown = metadata.merge;
  if (typeof raw !== 'object' || raw === null) return null;
  const m = raw as Record<string, unknown>;
  if (typeof m.code !== 'string') return null;
  return {
    code: m.code,
    branch: typeof m.branch === 'string' ? m.branch : '',
    mergeHead: typeof m.merge_head === 'string' ? m.merge_head : '',
    filesChanged: toStringArray(m.files_changed),
  };
}

/**
 * A4: 产物摘要 —— acceptance 事件中名为 diff 的 check 恒跑
 * `git diff --stat`，其 summary 即文件级变更统计。缺席返回 ''。
 */
function parseDiffSummary(event: LaneEvent | undefined): string {
  if (!event) return '';
  const raw: unknown = event.metadata.checks;
  if (!Array.isArray(raw)) return '';
  for (const c of raw) {
    if (typeof c !== 'object' || c === null) continue;
    const item = c as Record<string, unknown>;
    if (item.name === 'diff' && typeof item.summary === 'string' && item.summary !== '') {
      return item.summary;
    }
  }
  return '';
}

function parseTddEvidence(events: LaneEvent[]): TddEvidenceView | null {
  const evidence = [...events].reverse().find((e) => e.event_type === 'lane.tdd.evidence');
  if (!evidence) return null;
  const meta = evidence.metadata;
  const snapshot =
    typeof meta.snapshot === 'object' && meta.snapshot !== null
      ? (meta.snapshot as Record<string, unknown>)
      : {};
  const redSeen = snapshot.red_seen === true;
  const greenSeen = snapshot.green_seen === true;
  const violationsRaw = snapshot.violations;
  const violations = Array.isArray(violationsRaw) ? violationsRaw.length : 0;
  const testCommandsRaw = snapshot.test_commands;
  const testCommands = Array.isArray(testCommandsRaw)
    ? testCommandsRaw.filter((v): v is string => typeof v === 'string')
    : [];
  return {
    mode: typeof meta.mode === 'string' ? meta.mode : 'tdd',
    rounds: typeof meta.rounds === 'number' ? meta.rounds : 0,
    redSeen,
    greenSeen,
    violations,
    testCommands,
  };
}

interface LaneDetailDrawerProps {
  /** Lane to display (usually selected from laneBoardStore by the parent) */
  lane: Lane | null;
  /** Currently visible (controlled by parent) */
  open: boolean;
  /** Called when the drawer should close */
  onClose: () => void;
}

export function LaneDetailDrawer({ lane, open, onClose }: LaneDetailDrawerProps) {
  const { t } = useI18n();
  const decide = useLaneBoardStore((s) => s.decide);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [checks, setChecks] = useState<AcceptanceCheckView[] | null>(null);
  // null = 加载中；'' = 无产物摘要。
  const [diffSummary, setDiffSummary] = useState<string | null>(null);
  // null = 未加载 / 无证据
  const [tddEvidence, setTddEvidence] = useState<TddEvidenceView | null>(null);

  const laneId = lane?.lane_id;

  useEffect(() => {
    if (!open || !laneId) return;
    let cancelled = false;
    setChecks(null);
    setDiffSummary(null);
    setTddEvidence(null);
    orchestrationClient
      .listLaneEvents(laneId)
      .then((events) => {
        if (cancelled) return;
        const acceptance = [...events]
          .reverse()
          .find((e) => e.event_type === 'lane.acceptance.completed');
        setChecks(parseChecks(acceptance) ?? []);
        setDiffSummary(parseDiffSummary(acceptance));
        setTddEvidence(parseTddEvidence(events));
      })
      .catch(() => {
        if (!cancelled) {
          setChecks([]);
          setDiffSummary('');
          setTddEvidence(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, laneId]);

  // M3: find tasks for dependency graph — look up the run containing this lane's task_id
  const peerTasks = useMemo(() => {
    if (!lane) return [];
    const runs = useRunControlStore.getState().runs;
    for (const run of runs.values()) {
      const match = run.tasks.find((t) => t.task_id === lane.task_id);
      if (match) return run.tasks;
    }
    return [];
  }, [lane?.task_id]);

  if (!open || !lane) {
    return null;
  }

  const meta = lane.metadata ?? {};
  const acceptedAt = typeof meta.accepted_at === 'number' ? meta.accepted_at : null;
  const rejectedAt = typeof meta.rejected_at === 'number' ? meta.rejected_at : null;
  const warning = typeof meta.warning === 'string' && meta.warning !== '' ? meta.warning : null;
  const merge = parseMergeInfo(meta);
  // A4: 复核结论（dispatcher 写回 lane.metadata，见 _stamp_review_verdict）。
  const reviewVerdict = typeof meta.review_verdict === 'string' ? meta.review_verdict : null;
  const reviewCount =
    typeof meta.review_assertion_count === 'number' ? meta.review_assertion_count : null;
  const canDecide = lane.status === 'succeeded' && acceptedAt === null && rejectedAt === null;

  const handleDecision = async (decision: 'accept' | 'reject') => {
    setBusy(true);
    setError(null);
    try {
      await decide(lane.lane_id, decision, reason);
      setReason('');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-y-0 right-0 w-96 bg-surface border-l border-border shadow-lg z-50 flex flex-col"
      data-testid="lane-detail-drawer"
    >
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-3 border-b border-border">
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-xs text-text-muted truncate">{lane.lane_id}</span>
          <span className="text-xs px-2 py-0.5 rounded bg-bg-hover text-text-secondary shrink-0">
            {lane.status}
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={onClose}
            className="text-text-muted hover:text-text"
            data-testid="drawer-close"
            aria-label={t('orchestration.drawer.close')}
          >
            ✕
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto">
        {/* M3: Task dependency graph */}
        {peerTasks.length > 1 && (
          <div className="px-4 py-3 border-b border-border">
            <div className="text-xs text-text-muted mb-2">任务依赖关系</div>
            <TaskDependencyGraph tasks={peerTasks} activeTaskId={lane.task_id} />
          </div>
        )}

        {/* 2026-12-06（M3）：计划修订历史 —— 懒加载，失败只降级本段落。 */}
        <PlanRevisionPanel runId={lane.run_id} />

        {/* Delivery package */}
        <div className="px-4 py-3 border-b border-border">
          <div className="text-xs text-text-muted mb-2">{t('orchestration.drawer.delivery')}</div>
          <div className="flex items-center gap-2 mb-2" data-testid="acceptance-state">
            {acceptedAt !== null ? (
              <span className="text-xs px-2 py-0.5 rounded bg-success/15 text-success">
                {t('orchestration.drawer.accepted')}
              </span>
            ) : rejectedAt !== null ? (
              <span className="text-xs px-2 py-0.5 rounded bg-error/15 text-error">
                {t('orchestration.drawer.rejected')}
              </span>
            ) : (
              <span className="text-xs px-2 py-0.5 rounded bg-warning/15 text-warning">
                {t('orchestration.drawer.acceptancePending')}
              </span>
            )}
          </div>
          <div className="text-xs text-text-secondary mb-1">
            {t('orchestration.drawer.worktree')}
          </div>
          {lane.worktree ? (
            <div className="font-mono text-xs truncate" title={lane.worktree}>
              {lane.worktree}
            </div>
          ) : (
            <div className="text-xs text-text-muted">{t('orchestration.drawer.noWorktree')}</div>
          )}
          {warning && (
            <div
              className="mt-2 text-xs text-warning bg-warning/10 rounded px-2 py-1"
              data-testid="decision-warning"
            >
              {warning}
            </div>
          )}
          {merge && (
            <div className="mt-2 text-xs space-y-1" data-testid="merge-info">
              {merge.branch !== '' && (
                <div className="truncate" title={merge.branch}>
                  {t('orchestration.drawer.mergeBranch')}：{merge.branch}
                </div>
              )}
              {merge.mergeHead !== '' && (
                <div className="font-mono truncate" title={merge.mergeHead}>
                  {t('orchestration.drawer.mergeCommit')}：{merge.mergeHead.slice(0, 12)}
                </div>
              )}
              {merge.filesChanged.length > 0 && (
                <div>
                  <div className="text-text-muted">
                    {t('orchestration.drawer.filesChanged').replace(
                      '{n}',
                      String(merge.filesChanged.length),
                    )}
                  </div>
                  <ul className="font-mono truncate">
                    {merge.filesChanged.slice(0, 20).map((f) => (
                      <li key={f} className="truncate" title={f}>
                        {f}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Acceptance checks */}
        <div className="px-4 py-3 border-b border-border">
          <div className="text-xs text-text-muted mb-2">{t('orchestration.drawer.checks')}</div>
          {checks === null ? (
            <div className="text-xs text-text-muted">{t('orchestration.loading')}</div>
          ) : checks.length === 0 ? (
            <div className="text-xs text-text-muted" data-testid="acceptance-checks-empty">
              {t('orchestration.drawer.checksEmpty')}
            </div>
          ) : (
            <ul className="space-y-1" data-testid="acceptance-checks">
              {checks.map((c) => (
                <li key={c.name} className="text-xs flex items-start gap-2">
                  <span
                    className={
                      c.passed
                        ? 'text-success shrink-0'
                        : c.skipped
                          ? 'text-text-muted shrink-0'
                          : 'text-error shrink-0'
                    }
                  >
                    {c.passed ? '✓' : c.skipped ? '○' : '✗'}
                  </span>
                  <span className="min-w-0">
                    <span className="font-medium">{c.name}</span>
                    {c.summary !== '' && (
                      <span className="text-text-muted truncate block" title={c.summary}>
                        {c.summary}
                      </span>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* TDD evidence */}
        <div className="px-4 py-3 border-b border-border">
          <div className="text-xs text-text-muted mb-2">
            {t('orchestration.drawer.tddEvidence')}
          </div>
          {tddEvidence === null ? (
            <div className="text-xs text-text-muted" data-testid="tdd-evidence-empty">
              {t('orchestration.drawer.tddNoEvidence')}
            </div>
          ) : (
            <div className="space-y-2" data-testid="tdd-evidence">
              <div className="flex items-center gap-2 flex-wrap">
                <span
                  className={
                    'text-xs px-2 py-0.5 rounded ' +
                    (tddEvidence.mode === 'tdd'
                      ? 'bg-primary/15 text-primary'
                      : 'bg-bg-hover text-text-secondary')
                  }
                  data-testid="tdd-mode-badge"
                >
                  {tddEvidence.mode === 'tdd'
                    ? t('orchestration.drawer.tddModeTdd')
                    : t('orchestration.drawer.tddModeFast')}
                </span>
                <span
                  className={
                    'text-xs px-2 py-0.5 rounded ' +
                    (tddEvidence.redSeen ? 'bg-error/15 text-error' : 'bg-bg-hover text-text-muted')
                  }
                  data-testid="tdd-red-badge"
                >
                  {t('orchestration.drawer.tddRedSeen')}
                </span>
                <span
                  className={
                    'text-xs px-2 py-0.5 rounded ' +
                    (tddEvidence.greenSeen
                      ? 'bg-success/15 text-success'
                      : 'bg-bg-hover text-text-muted')
                  }
                  data-testid="tdd-green-badge"
                >
                  {t('orchestration.drawer.tddGreenSeen')}
                </span>
              </div>
              <div className="flex items-center gap-4 text-xs text-text-secondary">
                <span>
                  {t('orchestration.drawer.tddRounds')}：
                  <span className="font-medium" data-testid="tdd-rounds">
                    {t('orchestration.drawer.tddRoundsCount').replace(
                      '{n}',
                      String(tddEvidence.rounds),
                    )}
                  </span>
                </span>
                <span>
                  {t('orchestration.drawer.tddViolations')}：
                  <span
                    className={
                      tddEvidence.violations > 0 ? 'font-medium text-warning' : 'font-medium'
                    }
                    data-testid="tdd-violations"
                  >
                    {t('orchestration.drawer.tddViolationsCount').replace(
                      '{n}',
                      String(tddEvidence.violations),
                    )}
                  </span>
                </span>
              </div>
              {tddEvidence.testCommands.length > 0 && (
                <div>
                  <div className="text-text-muted text-xs mb-1">
                    {t('orchestration.drawer.tddTestRuns')}
                  </div>
                  <ul className="space-y-0.5">
                    {tddEvidence.testCommands.map((cmd, idx) => (
                      <li
                        key={`${cmd}-${idx}`}
                        className="text-xs font-mono truncate bg-bg-subtle rounded px-1.5 py-0.5"
                        title={cmd}
                      >
                        {cmd}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Review verdict (A4: dispatcher 写回，无复核则整段隐藏) */}
        {reviewVerdict !== null && (
          <div className="px-4 py-3 border-b border-border">
            <div className="text-xs text-text-muted mb-2">{t('orchestration.drawer.review')}</div>
            <div className="flex items-center gap-2" data-testid="review-verdict">
              {reviewVerdict === 'pass' ? (
                <span className="text-xs px-2 py-0.5 rounded bg-success/15 text-success">
                  {t('orchestration.drawer.reviewPass')}
                </span>
              ) : (
                <span className="text-xs px-2 py-0.5 rounded bg-error/15 text-error">
                  {t('orchestration.drawer.reviewFail')}
                </span>
              )}
              {reviewCount !== null && (
                <span className="text-xs text-text-secondary">
                  {t('orchestration.drawer.reviewAssertions').replace('{n}', String(reviewCount))}
                </span>
              )}
            </div>
          </div>
        )}

        {/* Change summary (diff --stat from the acceptance event) */}
        <div className="px-4 py-3 border-b border-border">
          <div className="text-xs text-text-muted mb-2">{t('orchestration.drawer.diff')}</div>
          {diffSummary === null ? (
            <div className="text-xs text-text-muted">{t('orchestration.loading')}</div>
          ) : diffSummary === '' ? (
            <div className="text-xs text-text-muted" data-testid="diff-empty">
              {t('orchestration.drawer.diffEmpty')}
            </div>
          ) : (
            <pre
              className="text-xs font-mono whitespace-pre-wrap max-h-48 overflow-y-auto bg-bg-subtle rounded px-2 py-1"
              data-testid="diff-summary"
            >
              {diffSummary}
            </pre>
          )}
        </div>

        {/* Lane meta */}
        <div className="px-4 py-3 text-xs text-text-secondary space-y-1">
          <div>
            {t('orchestration.lane.task')} {lane.task_id}
          </div>
          <div>
            {t('orchestration.lane.agent')} {lane.agent_id ?? '—'}
          </div>
          {lane.error && (
            <div className="text-error truncate" title={lane.error}>
              {lane.error}
            </div>
          )}
        </div>
      </div>

      {/* Decision zone */}
      {canDecide && (
        <div className="px-4 py-3 border-t border-border" data-testid="decision-zone">
          <input
            type="text"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder={t('orchestration.drawer.reasonPlaceholder')}
            disabled={busy}
            className="w-full text-sm px-2 py-1.5 rounded border border-border bg-surface mb-2 disabled:opacity-50"
            data-testid="decision-reason"
          />
          {error && (
            <div className="text-xs text-error mb-2" data-testid="decision-error">
              {error}
            </div>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleDecision('accept')}
              className="flex-1 text-sm px-3 py-1.5 rounded bg-primary text-white hover:opacity-90 disabled:opacity-50"
              data-testid="decision-accept"
            >
              {busy ? t('orchestration.drawer.deciding') : t('orchestration.drawer.accept')}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleDecision('reject')}
              className="flex-1 text-sm px-3 py-1.5 rounded border border-error/40 text-error hover:bg-error/10 disabled:opacity-50"
              data-testid="decision-reject"
            >
              {busy ? t('orchestration.drawer.deciding') : t('orchestration.drawer.reject')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
