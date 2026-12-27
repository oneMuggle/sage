/**
 * SessionAttentionBadge — 会话行的统一挂起交互徽章（2026-12-18，round5
 * 剩余 P2-2）。取代 SessionItem 里原来的纯脉冲圆点：展示主挂起交互的
 * kind 标签与倒计时（1s tick）；无挂起交互返回 null（不占位）。
 * 保留 data-testid="session-attention" 兼容旧语义。
 */
import { useQuestionState } from '../../entities/question/questionState';
import {
  displayRemainingMs,
  formatInteractionCountdown,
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
  const snoozedIds = useQuestionState((s) => s.snoozedIds);
  const interactions = useSessionPendingInteractions(sessionId);
  const primary = interactions.length > 0 ? interactions[0] : null;
  // 评审 M1：只有主项仍在倒计时（remaining > 0）才启动 1s tick。
  // 2026-12-27（ZCode hiddenGrace / snooze）：question 宽限期内/snoozed 时
  // displayRemainingMs 返回 null → 徽章只显示静态 kind 标签（无倒计时）。
  const initialRemaining = primary ? displayRemainingMs(primary, Date.now(), snoozedIds) : null;
  const ticking = initialRemaining !== null && initialRemaining > 0;
  const nowMs = useInteractionNow(ticking);

  if (!primary) return null;

  const remaining = displayRemainingMs(primary, nowMs, snoozedIds);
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
