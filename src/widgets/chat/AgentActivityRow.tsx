// src/widgets/chat/AgentActivityRow.tsx
/**
 * 子代理活动行（P2-2，2026-12-12 从 SubagentLivePanel 抽出）。
 *
 * 中央投影 ``AgentActivityItem`` 的共享渲染：状态 glyph（主题色）+
 * 标题 + 单行摘要 + 耗时。实时面板（``subagent-activity-*``）与委派
 * 嵌套树（``delegate-tree-activity-*``）通过 ``testIdPrefix`` 复用。
 */
import { clsx } from 'clsx';

import type {
  AgentActivityItem,
  AgentActivityStatus,
} from '../../features/send-message/activityProjection';

import { formatDuration } from './progress/progressFormat';

/** 活动状态 → 行内 glyph / 主题色。 */
const ACTIVITY_STATUS_GLYPH: Record<AgentActivityStatus, string> = {
  running: '●',
  completed: '✓',
  error: '✗',
  waiting: '⏳',
  info: 'ℹ',
};

const ACTIVITY_STATUS_CLASS: Record<AgentActivityStatus, string> = {
  running: 'text-primary',
  completed: 'text-success',
  error: 'text-error',
  waiting: 'text-warning',
  info: 'text-text-muted',
};

interface AgentActivityRowProps {
  activity: AgentActivityItem;
  /** testid 前缀（默认 ``subagent-activity``，面板既有断言依赖）。 */
  testIdPrefix?: string;
}

export function AgentActivityRow({
  activity,
  testIdPrefix = 'subagent-activity',
}: AgentActivityRowProps) {
  return (
    <li data-testid={`${testIdPrefix}-item`} className="flex items-center gap-1.5 min-w-0">
      <span
        data-testid={`${testIdPrefix}-${activity.status}`}
        className={clsx('shrink-0', ACTIVITY_STATUS_CLASS[activity.status])}
        aria-hidden="true"
      >
        {ACTIVITY_STATUS_GLYPH[activity.status]}
      </span>
      <span className="text-text-secondary truncate shrink-0 max-w-[40%]">{activity.title}</span>
      {activity.detail && (
        <span className="text-text-muted truncate min-w-0">· {activity.detail}</span>
      )}
      {typeof activity.durationMs === 'number' && activity.durationMs > 0 && (
        <span className="text-text-muted tabular-nums shrink-0">
          {formatDuration(activity.durationMs)}
        </span>
      )}
    </li>
  );
}
