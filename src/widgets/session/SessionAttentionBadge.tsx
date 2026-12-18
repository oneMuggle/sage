/**
 * SessionAttentionBadge — 会话行的统一挂起交互徽章（2026-12-18，round5
 * 剩余 P2-2）。取代 SessionItem 里原来的纯脉冲圆点：展示主挂起交互的
 * kind 标签与倒计时（1s tick）；无挂起交互返回 null（不占位）。
 * 保留 data-testid="session-attention" 兼容旧语义。
 */
import {
  formatInteractionCountdown,
  interactionRemainingMs,
  pendingInteractionKindLabelKey,
} from '../../features/pending-interaction/pendingInteractionRegistry';
import {
  useInteractionNow,
  useSessionPendingInteractions,
} from '../../features/pending-interaction/usePendingInteractions';
import { useI18n } from '../../shared/lib/i18n';

export interface SessionAttentionBadgeProps {
  sessionId: string;
}

export function SessionAttentionBadge({ sessionId }: SessionAttentionBadgeProps) {
  const { t } = useI18n();
  const interactions = useSessionPendingInteractions(sessionId);
  const active = interactions.length > 0;
  const nowMs = useInteractionNow(active);

  if (!active) return null;

  const primary = interactions[0];
  const remaining = interactionRemainingMs(primary, nowMs);
  const kindLabel = t(pendingInteractionKindLabelKey(primary.kind));
  const title =
    remaining !== null
      ? `${t('session.attention')} · ${kindLabel} ${t('pendingInteraction.countdownPrefix')} ${formatInteractionCountdown(remaining)}`
      : `${t('session.attention')} · ${kindLabel}`;

  return (
    <span
      data-testid="session-attention"
      aria-label={title}
      title={title}
      className="inline-flex flex-shrink-0 items-center gap-1 text-warning"
    >
      <span
        className="inline-block w-2 h-2 rounded-full bg-warning animate-pulse"
        aria-hidden="true"
      />
      {remaining !== null ? (
        <span data-testid="session-attention-countdown" className="text-ui-2xs tabular-nums">
          {formatInteractionCountdown(remaining)}
        </span>
      ) : (
        <span data-testid="session-attention-kind" className="text-ui-2xs">
          {kindLabel}
        </span>
      )}
    </span>
  );
}
