// src/features/pending-interaction/usePendingInteractions.ts
//
// 统一 pending interaction 的订阅层（2026-12-18，round5 剩余 P2-2）。
// 只读聚合现有 store（permission / question / chatStreamStore.stepConfirm），
// 不新增任何拉取；与 useAttentionSnapshot 同纪律。
import { useEffect, useMemo, useState } from 'react';
import { useStoreWithEqualityFn } from 'zustand/traditional';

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
  // 用 useStoreWithEqualityFn 而非 create hook 第二参（zustand 4 dev 对后者
  // 打 [DEPRECATED] 警告）；自定义相等避免每条流增量都重渲染。
  const stepEntries = useStoreWithEqualityFn(
    useChatStreamStore,
    (s) => {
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
    },
    stepConfirmEntriesEqual,
  );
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

/**
 * 1s 时钟（仅 active 时启动；unmount/关闭自动清理）—— 供倒计时展示。
 *
 * 返回的 nowMs（评审 M2）：inactive 时返回实时 Date.now()（不保留陈旧的
 * 挂载时刻）；active 由 false→true 的首帧（effect 尚未跑）或计时漂移
 * >3×interval 时同样直接返回 Date.now()，避免陈旧 nowMs 把倒计时闪现成极大值。
 */
export function useInteractionNow(active: boolean, intervalMs = 1000): number {
  const [at, setAt] = useState(0);
  useEffect(() => {
    if (!active) return;
    setAt(Date.now());
    const timer = setInterval(() => setAt(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [active, intervalMs]);
  const fresh = Date.now();
  if (!active || at <= 0 || fresh - at > intervalMs * 3) return fresh;
  return at;
}
