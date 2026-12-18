// src/features/pending-interaction/usePendingInteractions.ts
//
// 统一 pending interaction 的订阅层（2026-12-18，round5 剩余 P2-2）。
// 只读聚合现有 store（permission / question / chatStreamStore.stepConfirm），
// 不新增任何拉取；与 useAttentionSnapshot 同纪律。
import { useEffect, useMemo, useState } from 'react';

import { usePermissionState } from '../../entities/permission/permissionState';
import { useQuestionState } from '../../entities/question/questionState';
import { selectSessionSlots, useChatStreamStore } from '../send-message/chatStreamStore';

import {
  collectPendingInteractions,
  type PendingInteraction,
  type StepConfirmEntry,
} from './pendingInteractionRegistry';

function stepConfirmEntriesEqual(
  a: readonly StepConfirmEntry[],
  b: readonly StepConfirmEntry[],
): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (
      a[i].sessionId !== b[i].sessionId ||
      a[i].info.stepId !== b[i].info.stepId ||
      a[i].info.goal !== b[i].info.goal ||
      (a[i].runId ?? null) !== (b[i].runId ?? null)
    ) {
      return false;
    }
  }
  return true;
}

/** 该会话当前所有挂起交互（审批 > 提问 > 步骤确认 排序）；无则空数组。 */
export function useSessionPendingInteractions(
  sessionId: string | null | undefined,
): PendingInteraction[] {
  const permissions = usePermissionState((s) => s.pendingBySession);
  const questions = useQuestionState((s) => s.pendingBySession);
  const stepConfirm = useChatStreamStore((s) =>
    sessionId ? selectSessionSlots(s, sessionId).stepConfirm : null,
  );
  const runId = useChatStreamStore((s) =>
    sessionId ? (selectSessionSlots(s, sessionId).taskBoard?.runId ?? null) : null,
  );
  return useMemo(() => {
    if (!sessionId) return [];
    const steps: StepConfirmEntry[] = stepConfirm ? [{ sessionId, info: stepConfirm, runId }] : [];
    return collectPendingInteractions({
      permissions,
      questions,
      stepConfirms: steps,
    }).filter((item) => item.sessionId === sessionId);
  }, [permissions, questions, stepConfirm, runId, sessionId]);
}

/** 全局挂起交互（所有会话；供汇总与测试）。 */
export function useAllPendingInteractions(): PendingInteraction[] {
  const permissions = usePermissionState((s) => s.pendingBySession);
  const questions = useQuestionState((s) => s.pendingBySession);
  const stepEntries = useChatStreamStore((s) => {
    const out: StepConfirmEntry[] = [];
    for (const [sessionId, slots] of Object.entries(s.sessions)) {
      if (slots.stepConfirm) {
        out.push({
          sessionId,
          info: slots.stepConfirm,
          runId: slots.taskBoard?.runId ?? null,
        });
      }
    }
    return out;
  }, stepConfirmEntriesEqual);
  return useMemo(
    () =>
      collectPendingInteractions({
        permissions,
        questions,
        stepConfirms: stepEntries,
      }),
    [permissions, questions, stepEntries],
  );
}

/** 1s 时钟（仅 active 时启动；unmount/关闭自动清理）—— 供倒计时展示。 */
export function useInteractionNow(active: boolean, intervalMs = 1000): number {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNowMs(Date.now());
    const timer = setInterval(() => setNowMs(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [active, intervalMs]);
  return nowMs;
}
