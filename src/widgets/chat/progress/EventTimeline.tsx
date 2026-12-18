// src/widgets/chat/progress/EventTimeline.tsx
/**
 * Event timeline — displays a chronological list of RunEvent objects
 * for a selected task/run. Used inside SubagentDetailDrawer.
 */

import type { RunEvent } from '../../../shared/api/orchEvents';
import { isLaneEvent, isStepEvent, isTaskEvent } from '../../../shared/api/orchEvents';
import { formatTimeOfDay } from '../../../shared/lib/timeFormatter';
import { waitReasonLabel } from '../../../shared/lib/waitReason';

import { formatDuration } from './progressFormat';

interface EventTimelineProps {
  events: RunEvent[];
  /** Max number of events to render (oldest truncated). Default: 200 */
  maxEvents?: number;
}

/** Short human-readable label for event types */
function eventLabel(eventType: string): string {
  const map: Record<string, string> = {
    'task.planned': '已规划',
    'task.queued': '已排队',
    'task.started': '开始执行',
    'task.retrying': '重试中',
    'task.succeeded': '成功完成',
    'task.failed': '执行失败',
    'task.cancelled': '已取消',
    'task.skipped': '已跳过',
    'task.blocked': '已阻塞',
    'task.paused': '任务暂停',
    'task.resumed': '任务恢复',
    'task.waiting_input': '等待输入',
    'task.waiting_approval': '等待审批',
    // P2-S：子代理运行中汇报（子→父）
    'task.reported': '子代理汇报',
    // 2026-12-18：停滞分级守护观测事件
    'task.stalled': '任务停滞',
    'task.approval_requested': '请求审批',
    'task.approval_resolved': '审批已决',
    'task.step.started': '步骤开始',
    'task.step.completed': '步骤完成',
    'task.step.failed': '步骤失败',
    'task.step.progress': '步骤进展',
    // 2026-12-07：lane 域生命周期（lane-executor）
    'lane.ready': 'Lane 就绪',
    'lane.running': 'Lane 执行中',
    'lane.retrying': 'Lane 重试中',
    'lane.succeeded': 'Lane 完成',
    'lane.failed': 'Lane 失败',
    'lane.stopped': 'Lane 停止',
    'lane.progress': 'Lane 进展',
    'lane.stalled': 'Lane 心跳异常',
    // 2026-12-08：run 级生命周期补齐（此前直接回退原始事件名）。
    'run.created': '运行创建',
    'run.started': '运行开始',
    'run.completed': '运行完成',
    'run.failed': '运行失败',
    'run.cancelled': '运行取消',
    'run.paused': '运行暂停',
    'run.resumed': '运行恢复',
    'run.plan.updated': '计划更新',
    'plan.drift': '计划漂移',
  };
  return map[eventType] ?? eventType;
}

/** Icon by event category */
function eventIcon(event: RunEvent): string {
  if (isStepEvent(event)) return '◦';
  if (isTaskEvent(event)) return '●';
  if (isLaneEvent(event)) return '◇';
  if (event.event_type.startsWith('run.')) return '◆';
  return '○';
}

/** Color class by event outcome */
function eventColor(event: RunEvent): string {
  const t = event.event_type;
  if (t.includes('succeeded') || t.includes('completed')) return 'text-green-600';
  if (t.includes('failed') || t.includes('error')) return 'text-red-500';
  if (t.includes('cancelled')) return 'text-text-muted';
  if (t === 'task.stalled') return 'text-amber-500';
  if (t.includes('retrying') || t.includes('blocked')) return 'text-amber-500';
  if (t.includes('running') || t.includes('started')) return 'text-primary';
  return 'text-text-secondary';
}

// formatTime 已统一到 src/shared/lib/timeFormatter#formatTimeOfDay

/** RD22 (round50): 相对首事件的偏移量（+0.0s 起），便于一眼读出步骤间隔。 */
function formatOffset(ms: number): string {
  // RD25 (round56): 时钟偏移可能导致负偏移——clamp 到 0。
  const clamped = Math.max(0, ms);
  if (clamped < 1000) return `+${clamped}ms`;
  const s = clamped / 1000;
  if (s < 60) return `+${s.toFixed(1)}s`;
  const m = Math.floor(s / 60);
  return `+${m}m${(s % 60).toFixed(0)}s`;
}

function extractPreview(payload: Record<string, unknown>): string | null {
  const candidates = [
    'output_preview',
    'preview',
    'summary', // P2-S: task.reported 汇报摘要
    'error',
    'reason',
    'name',
    'tool_name',
  ];
  for (const key of candidates) {
    const val = payload[key];
    if (typeof val === 'string' && val.length > 0) {
      return val.length > 120 ? val.slice(0, 120) + '…' : val;
    }
  }
  return null;
}

export function EventTimeline({ events, maxEvents = 200 }: EventTimelineProps) {
  const visible = events.length > maxEvents ? events.slice(events.length - maxEvents) : events;

  if (visible.length === 0) {
    return (
      <div className="text-xs text-text-muted py-2" data-testid="event-timeline-empty">
        暂无事件
      </div>
    );
  }

  return (
    <div className="space-y-0.5" data-testid="event-timeline">
      <div className="flex items-center justify-end gap-1.5 px-2 pb-1"></div>
      {visible.map((event) => {
        const preview = extractPreview(event.payload);
        // P1-3（2026-12-10）：waiting 事件优先展示等待原因（在等谁）。
        const waitLabel =
          typeof event.payload?.wait_reason === 'string'
            ? waitReasonLabel(event.payload.wait_reason)
            : null;
        // M4.1: canonical step 载荷带工具耗时 —— 时间线行内展示。
        const rawDuration = event.payload?.duration_ms;
        const duration = typeof rawDuration === 'number' ? formatDuration(rawDuration) : null;
        // RD22 (round50): 相对首事件的偏移量 —— 步骤间隔一目了然。
        const base = visible[0]?.occurred_at ?? event.occurred_at;
        const offset = event.occurred_at - base;
        return (
          <div
            key={event.event_id}
            data-testid={`event-timeline-item-${event.event_id}`}
            className="flex items-start gap-2 px-2 py-0.5 text-xs hover:bg-bg-hover rounded"
          >
            <span className="text-text-muted shrink-0 w-16 tabular-nums">
              {formatTimeOfDay(event.occurred_at)}
            </span>
            <span
              className="text-primary shrink-0 w-12 tabular-nums text-ui-xs"
              data-testid={`event-timeline-offset-${event.event_id}`}
            >
              {formatOffset(offset)}
            </span>
            <span className={`shrink-0 w-3 text-center ${eventColor(event)}`}>
              {eventIcon(event)}
            </span>
            <span className={`shrink-0 ${eventColor(event)}`}>{eventLabel(event.event_type)}</span>
            {duration && (
              <span
                className="text-text-muted tabular-nums shrink-0 text-ui-xs"
                data-testid={`event-timeline-duration-${event.event_id}`}
              >
                · {duration}
              </span>
            )}
            {(waitLabel || preview) && (
              <span className="text-text-secondary truncate">{waitLabel ?? preview}</span>
            )}
            {event.entity.step_id && isStepEvent(event) && (
              <span className="text-text-muted text-ui-xs shrink-0">
                #{event.entity.step_id.slice(0, 8)}
              </span>
            )}
          </div>
        );
      })}
      {events.length > maxEvents && (
        <div className="text-xs text-text-muted px-2 py-1">
          … 省略 {events.length - maxEvents} 条更早的事件
        </div>
      )}
    </div>
  );
}
