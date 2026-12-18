// src/widgets/chat/progress/SwimlaneTimeline.tsx
/**
 * SwimlaneTimeline — agent×时间泳道（Gantt）视图。
 *
 * 参考 DSH TrajectoryTimeline / ZCode WorkflowTimeline / hermes GanttStrip：
 * 每个子代理任务一行（任务条 + 工具步骤细条 + 等待区间），
 * 共享时间轴（相对偏移刻度）与运行中 now 游标。纯 DOM + 百分比定位，
 * 无第三方图表库。点击行 → 打开任务详情。
 */
import { memo, useEffect, useMemo, useState } from 'react';

import { useRunControlStore } from '../../../entities/orchestration/runControlStore';
import type { TaskBoard } from '../../../features/send-message/useChat';
import type { RunEvent } from '../../../shared/api/orchEvents';

import { formatClockTime, formatDuration, formatElapsed } from './progressFormat';
import {
  buildSwimlaneModel,
  computeSwimlaneTicks,
  SWIMLANE_STATUS_LABEL,
  swimlaneSpanPct,
  type SwimlaneModel,
  type SwimlaneRow,
  type SwimlaneRowStatus,
  type SwimlaneStepSpan,
  type SwimlaneStepStatus,
  type SwimlaneTaskHint,
  type SwimlaneWaitSpan,
} from './swimlaneModel';

const EMPTY_EVENTS: RunEvent[] = [];

const BAR_CLASS: Record<SwimlaneRowStatus, string> = {
  queued: 'bg-text-muted/50',
  running: 'bg-primary',
  waiting: 'bg-warning',
  paused: 'bg-warning/70',
  retrying: 'bg-warning',
  blocked: 'bg-warning/70',
  done: 'bg-success',
  failed: 'bg-error',
  cancelled: 'bg-text-muted/60',
  skipped: 'bg-text-muted/60',
};

const STATUS_TEXT_CLASS: Record<SwimlaneRowStatus, string> = {
  queued: 'text-text-muted',
  running: 'text-primary',
  waiting: 'text-warning',
  paused: 'text-warning',
  retrying: 'text-warning',
  blocked: 'text-warning',
  done: 'text-success',
  failed: 'text-error',
  cancelled: 'text-text-muted',
  skipped: 'text-text-muted',
};

const STEP_CLASS: Record<SwimlaneStepStatus, string> = {
  running: 'bg-primary animate-pulse',
  done: 'bg-text-secondary/70',
  failed: 'bg-error',
};

const LEGEND: readonly { label: string; className: string }[] = [
  { label: '运行中', className: 'bg-primary' },
  { label: '完成', className: 'bg-success' },
  { label: '失败', className: 'bg-error' },
  { label: '等待', className: 'bg-warning' },
  { label: '已取消', className: 'bg-text-muted/60' },
];

function rowElapsedText(row: SwimlaneRow, now: number): string | null {
  if (row.start === null) return null;
  if (row.end !== null) return formatDuration(Math.max(0, row.end - row.start));
  return formatElapsed(Math.max(0, now - row.start));
}

function rowTitle(row: SwimlaneRow, now: number): string {
  const end = row.end ?? now;
  const lines = [
    `${row.agentId ?? 'agent'} · ${row.taskId}`,
    row.label ? `目标: ${row.label}` : null,
    `状态: ${SWIMLANE_STATUS_LABEL[row.status]}`,
    row.start !== null ? `开始: ${formatClockTime(row.start)}` : null,
    row.start !== null
      ? row.end !== null
        ? `结束: ${formatClockTime(row.end)}`
        : `进行至: ${formatClockTime(end)}`
      : null,
    row.start !== null ? `耗时: ${formatDuration(Math.max(0, end - row.start))}` : null,
  ];
  return lines.filter(Boolean).join('\n');
}

function stepTitle(step: SwimlaneStepSpan, end: number): string {
  const lines = [
    `${step.name} · ${step.status === 'failed' ? '失败' : step.status === 'running' ? '运行中' : '完成'}`,
    `耗时: ${formatDuration(Math.max(0, end - step.start))}`,
  ];
  if (step.preview) {
    const preview = step.preview.length > 120 ? `${step.preview.slice(0, 120)}…` : step.preview;
    lines.push(preview);
  }
  return lines.join('\n');
}

function waitTitle(wait: SwimlaneWaitSpan, end: number): string {
  const label = wait.kind === 'approval' ? '等待审批' : '等待回答';
  return `${label} · ${formatDuration(Math.max(0, end - wait.start))}`;
}

interface SwimlaneRowViewProps {
  row: SwimlaneRow;
  model: SwimlaneModel;
  now: number;
  nowPct: number;
  onSelectTask?: (taskId: string) => void;
}

const SwimlaneRowView = memo(function SwimlaneRowView({
  row,
  model,
  now,
  nowPct,
  onSelectTask,
}: SwimlaneRowViewProps) {
  const end = row.end ?? now;
  const barPct = row.start !== null ? swimlaneSpanPct(row.start, end, model) : null;
  const elapsed = rowElapsedText(row, now);
  const nowLeft = nowPct >= 99.5 ? 'calc(100% - 1px)' : `${nowPct}%`;

  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`swimlane-row-${row.taskId}`}
      aria-label={`${row.agentId ?? 'agent'} ${row.label || row.taskId} ${SWIMLANE_STATUS_LABEL[row.status]}${elapsed ? ` ${elapsed}` : ''}，打开任务详情`}
      onClick={() => onSelectTask?.(row.taskId)}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onSelectTask?.(row.taskId);
        }
      }}
      className="w-full text-left rounded px-1.5 py-1 hover:bg-bg-hover/60 transition-colors cursor-pointer"
    >
      <div className="flex items-center gap-1.5 text-xs min-w-0">
        <span
          data-testid={`swimlane-agent-${row.taskId}`}
          className="px-1 rounded bg-primary/10 text-primary text-ui-2xs shrink-0"
        >
          {row.agentId ?? 'agent'}
        </span>
        <span className="flex-1 min-w-0 truncate text-text" title={row.label || row.taskId}>
          {row.label || row.taskId}
        </span>
        <span
          data-testid={`swimlane-status-${row.taskId}`}
          className={`text-ui-2xs shrink-0 ${STATUS_TEXT_CLASS[row.status]}`}
        >
          {SWIMLANE_STATUS_LABEL[row.status]}
        </span>
        {elapsed && (
          <span
            data-testid={`swimlane-elapsed-${row.taskId}`}
            className="text-ui-2xs text-text-muted tabular-nums shrink-0"
          >
            {elapsed}
          </span>
        )}
      </div>
      <div
        data-testid={`swimlane-track-${row.taskId}`}
        className="relative h-[22px] rounded bg-bg-hover/70 mt-1 overflow-hidden"
      >
        {barPct && (
          <div
            data-testid={`swimlane-bar-${row.taskId}`}
            data-status={row.status}
            title={rowTitle(row, now)}
            className={`absolute top-[3px] h-[10px] rounded-sm ${BAR_CLASS[row.status]}`}
            style={{ left: `${barPct.left}%`, width: `${barPct.width}%`, minWidth: 2 }}
          />
        )}
        {row.start !== null &&
          row.waits.map((wait, index) => {
            const pct = swimlaneSpanPct(wait.start, wait.end ?? end, model);
            return (
              <div
                key={`wait-${String(index)}`}
                data-testid={`swimlane-wait-${row.taskId}-${String(index)}`}
                title={waitTitle(wait, wait.end ?? end)}
                className="absolute top-[5px] h-[6px] rounded-sm bg-warning/30 border border-warning/70"
                style={{ left: `${pct.left}%`, width: `${pct.width}%`, minWidth: 2 }}
              />
            );
          })}
        {row.start !== null &&
          row.steps.map((step, index) => {
            const pct = swimlaneSpanPct(step.start, step.end ?? end, model);
            return (
              <div
                key={`${step.stepId}-${String(index)}`}
                data-testid={`swimlane-step-${row.taskId}-${String(index)}`}
                data-step-status={step.status}
                title={stepTitle(step, step.end ?? end)}
                className={`absolute bottom-[2px] h-[5px] rounded-sm ${STEP_CLASS[step.status]}`}
                style={{ left: `${pct.left}%`, width: `${pct.width}%`, minWidth: 2 }}
              />
            );
          })}
        {model.hasRunning && nowPct >= 0 && nowPct <= 100 && (
          <div
            data-testid={`swimlane-now-line-${row.taskId}`}
            className="absolute top-0 bottom-0 w-px bg-error/80 pointer-events-none"
            style={{ left: nowLeft }}
          />
        )}
      </div>
    </div>
  );
});

interface SwimlaneTimelineProps {
  board: TaskBoard;
  onSelectTask?: (taskId: string) => void;
}

export function SwimlaneTimeline({ board, onSelectTask }: SwimlaneTimelineProps) {
  const events = useRunControlStore((s) => s.eventsByRunId.get(board.runId)) ?? EMPTY_EVENTS;
  const [now, setNow] = useState(() => Date.now());

  const hints = useMemo<SwimlaneTaskHint[]>(() => {
    const map = new Map<string, SwimlaneTaskHint>();
    for (const item of board.plan) {
      map.set(item.task_id, {
        task_id: item.task_id,
        agent_id: item.agent_id,
        goal: item.goal,
      });
    }
    for (const [taskId, status] of Object.entries(board.statuses)) {
      const prev = map.get(taskId) ?? { task_id: taskId };
      map.set(taskId, {
        ...prev,
        agent_id: status.agent_id || prev.agent_id,
        goal: status.goal || prev.goal,
        status: status.status,
        runningSince: status.runningSince,
        duration_ms: status.duration_ms,
      });
    }
    return Array.from(map.values());
  }, [board.plan, board.statuses]);

  const model = useMemo(() => buildSwimlaneModel(events, hints, now), [events, hints, now]);
  const ticks = useMemo(
    () => computeSwimlaneTicks(model.domainStart, model.domainEnd),
    [model.domainStart, model.domainEnd],
  );

  const { hasRunning } = model;
  // 切 run 时重置 now（避免沿用上一个 run 的冻结时间）。
  useEffect(() => {
    setNow(Date.now());
  }, [board.runId]);

  useEffect(() => {
    if (!hasRunning) return undefined;
    // 从静止切入运行态时立即刷新 now（否则首帧用过期 now → 条宽 0/游标消失）。
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [hasRunning]);

  const domainSpan = Math.max(1, model.domainEnd - model.domainStart);
  const nowPct = ((now - model.domainStart) / domainSpan) * 100;

  return (
    <div data-testid="swimlane-timeline" className="space-y-2">
      <div
        data-testid="swimlane-legend"
        className="flex items-center gap-2 flex-wrap text-ui-2xs text-text-muted"
      >
        {LEGEND.map((item) => (
          <span key={item.label} className="inline-flex items-center gap-1">
            <span className={`inline-block w-2 h-2 rounded-sm ${item.className}`} />
            <span>{item.label}</span>
          </span>
        ))}
      </div>

      {model.rows.length === 0 ? (
        <div data-testid="swimlane-empty" className="text-xs text-text-muted py-4 text-center">
          暂无编排任务数据
        </div>
      ) : (
        <>
          <div data-testid="swimlane-axis" className="relative h-4">
            {ticks.map((tick, index) => (
              <span
                key={tick.ts}
                data-testid={`swimlane-tick-${String(index)}`}
                className="absolute top-0 text-ui-2xs text-text-muted tabular-nums whitespace-nowrap"
                style={{
                  left: `${tick.pct}%`,
                  transform:
                    tick.pct <= 0
                      ? undefined
                      : tick.pct >= 100
                        ? 'translateX(-100%)'
                        : 'translateX(-50%)',
                }}
              >
                {tick.label}
              </span>
            ))}
          </div>
          <div className="space-y-1">
            {model.rows.map((row) => (
              <SwimlaneRowView
                key={row.taskId}
                row={row}
                model={model}
                now={now}
                nowPct={nowPct}
                onSelectTask={onSelectTask}
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
