/**
 * PendingInteractionBanner — composer 上方的统一挂起交互横幅
 * （2026-12-18，round5 剩余 P2-2 统一 pending interaction 注册表 + 倒计时）。
 *
 * 把当前会话的待审批 / 待回答 / 待确认（useSessionPendingInteractions 只读聚合）
 * 归一展示：kind 标签 + 标题（approval 用工具名优先）+ 倒计时（1s tick）；
 * 空则不渲染。不新增请求、不阻断输入。
 */
import { Clock } from 'lucide-react';

import { usePermissionState } from '../../entities/permission/permissionState';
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
import { selectSessionSlots, useChatStreamStore } from '../../features/send-message/chatStreamStore';
import { useI18n } from '../../shared/lib/i18n';

export interface PendingInteractionBannerProps {
  sessionId: string | null | undefined;
}

export function PendingInteractionBanner({ sessionId }: PendingInteractionBannerProps) {
  const { t } = useI18n();
  // P0-2 (2026-12-30): 挂起交互单一出口 —— 三类交互各自的内联 Dock/Dialog
  // 接管本会话时横幅让位（避免同屏双显）：question→QuestionDock（dockSessionId）、
  // approval→ApprovalDock（dockSessionId）、step_confirm→StepConfirmDialog（槽位）。
  const questionDockSessionId = useQuestionState((s) => s.dockSessionId);
  const approvalDockSessionId = usePermissionState((s) => s.dockSessionId);
  const stepConfirmTakenOver = useChatStreamStore(
    (s) => sessionId != null && selectSessionSlots(s, sessionId).stepConfirm != null,
  );
  // 2026-12-27（ZCode hiddenGrace / snooze）：question 项在宽限期（60s）内或
  // 已 snooze 时不显示倒计时（displayRemainingMs 统一规则）。
  const snoozedIds = useQuestionState((s) => s.snoozedIds);
  const interactions = useSessionPendingInteractions(sessionId).filter((item) => {
    if (item.kind === 'approval') {
      return !(approvalDockSessionId != null && approvalDockSessionId === sessionId);
    }
    if (item.kind === 'question') {
      return !(questionDockSessionId != null && questionDockSessionId === sessionId);
    }
    if (item.kind === 'step_confirm') return !stepConfirmTakenOver;
    return true;
  });
  // 评审 M1：只有存在「还在倒计时」（remaining > 0）的项才启动 1s tick ——
  // step_confirm / 已到 0:00 的项不空转重渲染。
  const ticking = interactions.some((item) => {
    const remaining = displayRemainingMs(item, Date.now(), snoozedIds);
    return remaining !== null && remaining > 0;
  });
  const nowMs = useInteractionNow(ticking);

  if (interactions.length === 0) return null;

  return (
    <div
      data-testid="pending-interaction-banner"
      role="status"
      className="mx-4 mb-1 flex flex-wrap items-center gap-x-3 gap-y-1 rounded border border-warning/40 bg-warning/10 px-3 py-1.5 text-xs text-warning"
    >
      {interactions.map((item) => {
        const remaining = displayRemainingMs(item, nowMs, snoozedIds);
        const subtitle = item.kind === 'approval' && item.toolName ? item.toolName : item.title;
        return (
          <span
            key={`${item.kind}:${item.id}`}
            data-testid={`pending-interaction-${item.kind}`}
            title={item.title}
            className="inline-flex min-w-0 max-w-full items-center gap-1.5"
          >
            <span className="font-medium shrink-0">
              {t(pendingInteractionKindLabelKey(item.kind))}
            </span>
            <span className="min-w-0 truncate opacity-90">{subtitle}</span>
            {remaining !== null ? (
              <span
                data-testid="pending-interaction-countdown"
                className="inline-flex shrink-0 items-center gap-1 tabular-nums"
              >
                <Clock className="w-3 h-3" aria-hidden="true" />
                {t('pendingInteraction.countdownPrefix')} {formatInteractionCountdown(remaining)}
              </span>
            ) : null}
          </span>
        );
      })}
    </div>
  );
}
