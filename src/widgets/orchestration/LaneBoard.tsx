/**
 * LaneBoard - three-column board view of orchestration lanes.
 *
 * Displays lanes grouped by status (active / blocked / finished) with
 * real-time updates via the laneBoardStore. Each lane card shows the
 * lane ID, bound agent, status badge, heartbeat freshness, elapsed time,
 * and pulse indicator for running lanes.
 */
import { useEffect, useMemo, useState } from 'react';

import { useLaneBoardStore } from '../../entities/orchestration/laneBoardStore';
import { useTaskCenterStore } from '../../features/task-center/taskCenterStore';
import type {
  FreshnessSummaryInfo,
  Lane,
  LaneBoardGroup,
  LaneStatus,
} from '../../shared/api/types';
import { useI18n, type TranslationKey } from '../../shared/lib/i18n';

function formatElapsed(ms: number): string {
  const totalSeconds = Math.floor(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) return `${minutes}m ${seconds}s`;
  const hours = Math.floor(minutes / 60);
  const remainMinutes = minutes % 60;
  return `${hours}h ${remainMinutes}m`;
}

const STATUS_COLORS: Record<LaneStatus, string> = {
  created: 'bg-bg-subtle text-text-secondary',
  ready: 'bg-info/15 text-info',
  running: 'bg-success/15 text-success',
  blocked: 'bg-warning/15 text-warning',
  succeeded: 'bg-success/15 text-success',
  failed: 'bg-error/15 text-error',
  stopped: 'bg-line text-muted',
  cancelled: 'bg-line text-muted',
};

interface LaneCardProps {
  lane: Lane;
  now: number;
  onCancel: (laneId: string) => void;
  onSelect: (laneId: string) => void;
}

function LaneCard({ lane, now, onCancel, onSelect }: LaneCardProps) {
  const { t } = useI18n();
  const statusLabels: Record<LaneStatus, string> = {
    created: t('orchestration.status.created'),
    ready: t('orchestration.status.ready'),
    running: t('orchestration.status.running'),
    blocked: t('orchestration.status.blocked'),
    succeeded: t('orchestration.status.succeeded'),
    failed: t('orchestration.status.failed'),
    stopped: t('orchestration.status.stopped'),
    cancelled: t('orchestration.status.cancelled'),
  };
  const statusLabel = statusLabels[lane.status] ?? lane.status;
  const statusColor = STATUS_COLORS[lane.status] ?? 'bg-bg-subtle text-text-secondary';
  const source = typeof lane.metadata?.source === 'string' ? lane.metadata.source : null;

  const heartbeatLabel = useMemo(() => {
    if (!lane.heartbeat) return t('orchestration.heartbeat.none');
    const age = Date.now() - lane.heartbeat.last_ping_at;
    if (!lane.heartbeat.transport_alive) return t('orchestration.heartbeat.transportDead');
    if (age < 60_000) return `${Math.floor(age / 1000)}${t('orchestration.heartbeat.secondsAgo')}`;
    if (age < 3_600_000)
      return `${Math.floor(age / 60_000)}${t('orchestration.heartbeat.minutesAgo')}`;
    return `${Math.floor(age / 3_600_000)}${t('orchestration.heartbeat.hoursAgo')}`;
  }, [lane.heartbeat, t]);

  const isTerminal = ['succeeded', 'failed', 'stopped', 'cancelled'].includes(lane.status);
  const isRunning = lane.status === 'running';

  const elapsedLabel = useMemo(() => {
    if (isRunning && lane.started_at) return formatElapsed(now - lane.started_at);
    if (isTerminal && lane.started_at && lane.completed_at)
      return formatElapsed(lane.completed_at - lane.started_at);
    return null;
  }, [isRunning, isTerminal, lane.started_at, lane.completed_at, now]);

  return (
    <div
      data-testid={`lane-${lane.lane_id}`}
      className="p-3 rounded-lg border border-border bg-surface hover:border-border-hover transition-colors cursor-pointer"
      onClick={() => onSelect(lane.lane_id)}
    >
      <div className="flex items-center justify-between gap-1 mb-1">
        <span className="font-mono text-xs text-text-muted truncate">{lane.lane_id}</span>
        <span className="flex items-center gap-1 shrink-0">
          {isRunning && (
            <span
              data-testid="lane-pulse"
              className="inline-block w-2 h-2 rounded-full bg-success animate-pulse"
              title={t('orchestration.status.running')}
            />
          )}
          {source === 'subagent' && (
            <span
              data-testid="lane-source-badge"
              className="px-2 py-0.5 text-xs rounded-full whitespace-nowrap bg-role-purple text-role-purple-text"
            >
              {t('orchestration.badge.subagent')}
            </span>
          )}
          {source === 'planner' && (
            <span
              data-testid="lane-source-badge"
              className="px-2 py-0.5 text-xs rounded-full whitespace-nowrap bg-primary/15 text-primary"
            >
              {t('orchestration.badge.planner')}
            </span>
          )}
          <span className={`px-2 py-0.5 text-xs rounded-full whitespace-nowrap ${statusColor}`}>
            {statusLabel}
          </span>
        </span>
      </div>
      <div className="text-sm text-text-secondary mb-1 truncate">
        {t('orchestration.lane.task')} {lane.task_id}
      </div>
      <div className="flex items-center justify-between text-xs text-text-muted">
        <span>
          {t('orchestration.lane.agent')} {lane.agent_id ?? t('orchestration.heartbeat.none')}
        </span>
        <span className="flex items-center gap-2">
          {elapsedLabel && (
            <span
              data-testid="lane-elapsed"
              className="tabular-nums"
              title={isRunning ? t('orchestration.lane.elapsed') : t('orchestration.lane.duration')}
            >
              {elapsedLabel}
            </span>
          )}
          <span title={lane.heartbeat?.status ?? t('orchestration.heartbeat.noHeartbeat')}>
            {heartbeatLabel}
          </span>
        </span>
      </div>
      {lane.error && (
        <div className="mt-1 text-xs text-error truncate" title={lane.error}>
          {lane.error}
        </div>
      )}
      {!isTerminal && (
        <button
          onClick={(e) => {
            e.stopPropagation();
            onCancel(lane.lane_id);
          }}
          className="mt-2 text-xs text-error hover:text-error/80"
        >
          {t('common.cancel')}
        </button>
      )}
    </div>
  );
}

interface ColumnProps {
  title: string;
  lanes: Lane[];
  now: number;
  onCancel: (laneId: string) => void;
  onSelect: (laneId: string) => void;
}

/** P2-5: overall_level → 色徽章映射（fresh=green / stale=yellow / dead=red）。 */
const FRESHNESS_LEVEL_COLORS: Record<FreshnessSummaryInfo['overall_level'], string> = {
  fresh: 'bg-success/15 text-success',
  stale: 'bg-warning/15 text-warning',
  dead: 'bg-error/15 text-error',
};

const FRESHNESS_LEVEL_I18N: Record<
  FreshnessSummaryInfo['overall_level'],
  TranslationKey
> = {
  fresh: 'orchestration.board.level.fresh',
  stale: 'orchestration.board.level.stale',
  dead: 'orchestration.board.level.dead',
};

function FreshnessBadge({ summary }: { summary: FreshnessSummaryInfo }) {
  const { t } = useI18n();
  // 项目 t() 不支持占位符插值 —— 沿用 Orchestration.tsx 的调用点
  // .replace() 先例（与 toast.create_success 的 {count} 同模式）。
  const summaryText = t('orchestration.board.summary')
    .replace('{total}', String(summary.total))
    .replace('{fresh}', String(summary.fresh))
    .replace('{stale}', String(summary.stale))
    .replace('{dead}', String(summary.dead));
  const levelLabel = t(FRESHNESS_LEVEL_I18N[summary.overall_level]);
  return (
    <div
      data-testid="board-freshness-summary"
      className="flex items-center gap-2 mb-3 text-xs text-text-secondary"
    >
      <span>{summaryText}</span>
      <span
        data-testid="board-freshness-badge"
        className={`px-2 py-0.5 rounded-full whitespace-nowrap ${FRESHNESS_LEVEL_COLORS[summary.overall_level]}`}
      >
        {levelLabel}
      </span>
    </div>
  );
}
function Column({ title, lanes, now, onCancel, onSelect }: ColumnProps) {
  const { t } = useI18n();
  return (
    <div className="flex-1 min-w-0">
      <div className="flex items-center justify-between mb-2">
        <h3 className="font-medium text-sm">{title}</h3>
        <span className="text-xs text-text-muted">{lanes.length}</span>
      </div>
      <div className="space-y-2">
        {lanes.length === 0 ? (
          <div className="text-xs text-text-muted text-center py-4">
            {t('orchestration.column.empty')}
          </div>
        ) : (
          lanes.map((lane) => (
            <LaneCard
              key={lane.lane_id}
              lane={lane}
              now={now}
              onCancel={onCancel}
              onSelect={onSelect}
            />
          ))
        )}
      </div>
    </div>
  );
}

interface BoardSummaryBarProps {
  lanes: Lane[];
}

function BoardSummaryBar({ lanes }: BoardSummaryBarProps) {
  const { t } = useI18n();
  const total = lanes.length;
  const done = lanes.filter((l) => l.status === 'succeeded').length;
  const failed = lanes.filter((l) => l.status === 'failed').length;
  const running = lanes.filter((l) => l.status === 'running').length;

  if (total === 0) return null;

  return (
    <div
      data-testid="board-summary-bar"
      className="flex items-center gap-3 text-xs text-text-secondary mb-3 px-1"
    >
      <span>
        {t('orchestration.board.total')}:{' '}
        <span data-testid="board-summary-total" className="font-medium text-text-primary">
          {total}
        </span>
      </span>
      <span className="text-success">
        {t('orchestration.board.done')}:{' '}
        <span data-testid="board-summary-done" className="font-medium">
          {done}
        </span>
      </span>
      {failed > 0 && (
        <span className="text-error">
          {t('orchestration.board.failed')}:{' '}
          <span data-testid="board-summary-failed" className="font-medium">
            {failed}
          </span>
        </span>
      )}
      {running > 0 && (
        <span className="text-success flex items-center gap-1">
          <span className="inline-block w-1.5 h-1.5 rounded-full bg-success animate-pulse" />
          {t('orchestration.board.running')}:{' '}
          <span data-testid="board-summary-running" className="font-medium">
            {running}
          </span>
        </span>
      )}
    </div>
  );
}

export function LaneBoard() {
  const { t } = useI18n();
  const lanes = useLaneBoardStore((s) => s.lanes);
  const boardSummary = useLaneBoardStore((s) => s.boardSummary);
  const loading = useLaneBoardStore((s) => s.loading);
  const error = useLaneBoardStore((s) => s.error);
  const load = useLaneBoardStore((s) => s.load);
  const cancel = useLaneBoardStore((s) => s.cancel);
  const [teamId] = useState<string | undefined>(undefined);
  const openDelivery = useTaskCenterStore((s) => s.openDelivery);

  const hasRunning = useMemo(() => lanes.some((l) => l.status === 'running'), [lanes]);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!hasRunning) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [hasRunning]);

  useEffect(() => {
    void load(teamId);
  }, [load, teamId]);

  const board: LaneBoardGroup = useMemo(() => {
    const active: Lane[] = [];
    const blocked: Lane[] = [];
    const finished: Lane[] = [];
    for (const lane of lanes) {
      if (['created', 'ready', 'running'].includes(lane.status)) {
        active.push(lane);
      } else if (lane.status === 'blocked') {
        blocked.push(lane);
      } else {
        finished.push(lane);
      }
    }
    return { active, blocked, finished };
  }, [lanes]);

  const handleCancel = (laneId: string) => {
    void cancel(laneId).catch(() => {
      // Error already stored in state
    });
  };

  const handleSelect = (laneId: string) => {
    openDelivery({ kind: 'lane', laneId });
  };

  if (loading && lanes.length === 0) {
    return <div className="p-4 text-center text-text-secondary">{t('orchestration.loading')}</div>;
  }

  if (error) {
    return (
      <div className="p-4 text-center text-error">
        {t('orchestration.error')} {error}
      </div>
    );
  }

  return (
    <div className="p-4">
      <BoardSummaryBar lanes={lanes} />
      <div className="flex items-center justify-between gap-2 mb-3">
        <div>{boardSummary && <FreshnessBadge summary={boardSummary} />}</div>
        <div className="flex items-center gap-1.5">
        </div>
      </div>
      <div className="flex gap-4">
        <Column
          title={t('orchestration.column.active')}
          lanes={board.active}
          now={now}
          onCancel={handleCancel}
          onSelect={handleSelect}
        />
        <Column
          title={t('orchestration.column.blocked')}
          lanes={board.blocked}
          now={now}
          onCancel={handleCancel}
          onSelect={handleSelect}
        />
        <Column
          title={t('orchestration.column.finished')}
          lanes={board.finished}
          now={now}
          onCancel={handleCancel}
          onSelect={handleSelect}
        />
      </div>
    </div>
  );
}
