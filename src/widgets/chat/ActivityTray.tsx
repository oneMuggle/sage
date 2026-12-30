/**
 * ActivityTray — Chat 底部运行态面板收口（P0-1 UI 去杂乱，2026-12-30）。
 *
 * 把原先垂直堆叠的 4 个面板（ActiveAgentIndicator / WaveBar /
 * SubagentLivePanel / RunSummaryPanel）聚合成一行胶囊 + 可展开托盘：
 *   - 默认折叠，只占一行（运行中显示轮次，结束后显示完成统计）；
 *   - run 结束（running → 非 running 且有 taskBoard）自动展开一次摘要，
 *     新 run 开始自动收回；
 *   - 用户可随时点击胶囊手动展开/收起。
 */
import { ChevronDown, Loader2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import type { TaskBoardState } from '../../features/send-message/chatStreamStore';
import type { AgentEvent } from '../../shared/api';
import { fillTemplate } from '../../shared/lib/fillTemplate';
import { useOptionalT } from '../../shared/lib/i18n';

import { ActiveAgentIndicator } from './ActiveAgentIndicator';
import { RunSummaryPanel } from './RunSummaryPanel';
import { SubagentLivePanel } from './SubagentLivePanel';
import { WaveBar } from './WaveBar';

export interface ActivityTrayProps {
  sessionId: string | null;
  board: TaskBoardState | null;
  agentId: string | null;
  iteration?: number;
  iterationOffset?: number;
  streamingState?: AgentEvent['state'] | null;
  onRerunFailed?: () => void;
}

export function ActivityTray({
  sessionId,
  board,
  agentId,
  iteration = 0,
  iterationOffset = 0,
  streamingState = null,
  onRerunFailed,
}: ActivityTrayProps) {
  const t = useOptionalT();
  const running = agentId != null || streamingState != null;
  const hasContent = running || board != null;
  const [expanded, setExpanded] = useState(false);
  const prevRunningRef = useRef(running);

  useEffect(() => {
    const prev = prevRunningRef.current;
    prevRunningRef.current = running;
    if (!prev && running) {
      setExpanded(false);
    } else if (prev && !running && board != null) {
      setExpanded(true);
    }
  }, [running, board]);

  if (!hasContent) return null;

  const progress = board?.progress;
  const done = progress?.done ?? 0;
  const total = progress?.total ?? 0;
  const failed = progress?.failed ?? 0;
  const summary = running
    ? fillTemplate(t('activityTray.running'), { round: String(iteration + iterationOffset) })
    : fillTemplate(t('activityTray.summary'), { done: String(done), total: String(total) }) +
      (failed > 0 ? fillTemplate(t('activityTray.summary_failed'), { failed: String(failed) }) : '');

  return (
    <div data-testid="activity-tray" className="mb-1.5">
      <button
        type="button"
        data-testid="activity-tray-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
        className="mx-auto flex w-full max-w-3xl items-center gap-2 rounded-radius-sm border border-border bg-bg-subtle px-3 py-1 text-xs text-text-muted hover:bg-bg-hover"
      >
        {running ? (
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" aria-hidden="true" />
        ) : (
          <span className="h-2 w-2 shrink-0 rounded-full bg-success" aria-hidden="true" />
        )}
        <span data-testid="activity-tray-summary" className="min-w-0 flex-1 truncate text-left">
          {summary}
        </span>
        <ChevronDown
          className={`h-3.5 w-3.5 shrink-0 transition-transform ${expanded ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>
      {expanded && (
        <div data-testid="activity-tray-detail" role="region" aria-label={t('activityTray.region')}>
          <ActiveAgentIndicator
            agentId={agentId}
            iteration={iteration}
            iterationOffset={iterationOffset}
            streamingState={streamingState}
          />
          {board && <WaveBar sessionId={sessionId} />}
          <SubagentLivePanel sessionId={sessionId} board={board} />
          <RunSummaryPanel sessionId={sessionId} board={board} onRerunFailed={onRerunFailed} />
        </div>
      )}
    </div>
  );
}
