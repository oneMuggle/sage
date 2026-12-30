/**
 * ApprovalDock — Chat 页 composer 上方的非模态审批面板（2026-12-26）。
 *
 * 承接 §254 提问内联化的同一模式：审批不再弹全屏强模态（抢焦点、遮上下文），
 * 而是内嵌在 composer 上方（与 QuestionDock / StepConfirmDialog 同区）。
 *   - 数据源：usePermissionState.pendingBySession[当前会话]（并发会话互不干扰）；
 *   - 挂载时通过 setDockSession 登记本会话 —— 全局浮动 ApprovalDialog 据此
 *     让位（同一审批只渲染一处）；OS 通知仍由全局 ApprovalDialog 触发；
 *   - Escape 不决定（ApprovalForm escapeBehavior='ignore'）—— 审批是安全
 *     决定，误按 Esc 不应替用户拒绝；Ctrl/Cmd+Enter=允许、按钮点击不变。
 *   - 无折叠态：审批是安全门槛，不接受被静默收起（倒计时由本 Dock 自己
 *     展示 —— P0-2 之后 PendingInteractionBanner 对 approval 让位）。
 */
import { Clock } from 'lucide-react';
import { useEffect, useMemo } from 'react';

import {
  permissionForSession,
  usePermissionState,
} from '../../entities/permission/permissionState';
import {
  displayRemainingMs,
  formatInteractionCountdown,
  interactionsFromPermissions,
} from '../../features/pending-interaction/pendingInteractionRegistry';
import { useInteractionNow } from '../../features/pending-interaction/usePendingInteractions';
import { useI18n } from '../../shared/lib/i18n';

import { ApprovalForm } from './ApprovalForm';

export interface ApprovalDockProps {
  sessionId: string | null | undefined;
}

const NO_SNOOZED: Readonly<Record<string, true>> = {};

export function ApprovalDock({ sessionId }: ApprovalDockProps) {
  const { t } = useI18n();
  const request = usePermissionState((s) => permissionForSession(s, sessionId));
  const setDockSession = usePermissionState((s) => s.setDockSession);

  // 挂载/切换会话：登记本 Dock 接管的会话（全局浮动卡据此让位）
  useEffect(() => {
    setDockSession(sessionId ?? null);
    return () => setDockSession(null);
  }, [sessionId, setDockSession]);

  const interaction = useMemo(
    () =>
      request ? (interactionsFromPermissions({ [request.request_id]: request })[0] ?? null) : null,
    [request],
  );
  const ticking =
    interaction != null && displayRemainingMs(interaction, Date.now(), NO_SNOOZED) != null;
  const nowMs = useInteractionNow(ticking);
  const remaining = interaction ? displayRemainingMs(interaction, nowMs, NO_SNOOZED) : null;

  if (!request) return null;

  return (
    <div data-testid="approval-dock" className="mx-auto mb-1.5 max-w-3xl">
      {remaining != null && (
        <div
          data-testid="approval-dock-countdown"
          className="mb-1 flex items-center gap-1 px-1 text-ui-2xs text-warning tabular-nums"
        >
          <Clock className="h-3 w-3" aria-hidden="true" />
          <span>
            {t('pendingInteraction.countdownPrefix')} {formatInteractionCountdown(remaining)}
          </span>
        </div>
      )}
      <ApprovalForm
        request={request}
        escapeBehavior="ignore"
        cardClassName="rounded-radius-sm border border-border bg-bg-subtle px-3 py-2"
        testId="permission-approval-dialog"
        role="region"
      />
    </div>
  );
}
