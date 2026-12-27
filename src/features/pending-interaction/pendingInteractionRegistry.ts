// src/features/pending-interaction/pendingInteractionRegistry.ts
//
// 统一 pending interaction 注册表（2026-12-18，round5 剩余 P2-2）。
//
// 背景：挂起交互散落在三处 store —— usePermissionState.pendingBySession
// （工具审批）、useQuestionState.pendingBySession（向用户提问）、
// useChatStreamStore 每会话 slots.stepConfirm（步骤确认）；会话行只有
// 一个脉冲圆点、无倒计时。本文件是**纯函数**层：把三类来源归一为
// PendingInteraction，提供 waitReason 对齐（后端 WaitReason 枚举）、
// 倒计时推导与格式化、计数摘要，供 hook/组件与单测直接使用。

import type { PendingPermissionRequest } from '../../entities/permission/permissionState';
import {
  QUESTION_HIDDEN_GRACE_S,
  type PendingUserQuestion,
} from '../../entities/question/questionState';
import type { StepConfirmInfo } from '../../shared/api/types/planModeTypes';
import type { TranslationKey } from '../../shared/lib/i18n';

export type PendingInteractionKind = 'approval' | 'question' | 'step_confirm';

/** 与 backend/domain/orch_events.py WaitReason 值对齐。 */
export type PendingInteractionWaitReason = 'approval' | 'questionnaire' | 'plan_confirm';

export interface PendingInteraction {
  kind: PendingInteractionKind;
  /** request_id / step id（展示与 key 用；唯一键 = `${kind}:${id}`） */
  id: string;
  sessionId: string | null;
  /** 展示标题（approval: 原因消息；question: 问题文本；step_confirm: 步骤描述） */
  title: string;
  toolName?: string;
  risk?: string;
  /** 创建时间 epoch 秒（step_confirm 无时间戳 → 0） */
  createdAt: number;
  /** 自动收口时间 epoch 秒（approval: 后端 expires_at；question: timed expires_at） */
  autoResolveAt?: number;
  waitReason: PendingInteractionWaitReason;
}

/** 与后端默认等待超时一致（permission_gate.DEFAULT_APPROVAL_TIMEOUT_S /
 *  question_gate.DEFAULT_QUESTION_TIMEOUT_S）；仅在载荷缺 expires_at 时回退。 */
export const DEFAULT_APPROVAL_TIMEOUT_S = 300;
export const DEFAULT_QUESTION_TIMEOUT_S = 300;

/** kind → 后端 WaitReason 值（「在等谁」的统一枚举）。 */
export function pendingInteractionWaitReason(
  kind: PendingInteractionKind,
): PendingInteractionWaitReason {
  switch (kind) {
    case 'approval':
      return 'approval';
    case 'question':
      return 'questionnaire';
    case 'step_confirm':
      return 'plan_confirm';
  }
}

/** kind → i18n 标签键（zh/en 词条 pendingInteraction.kind.*）。 */
export function pendingInteractionKindLabelKey(kind: PendingInteractionKind): TranslationKey {
  switch (kind) {
    case 'approval':
      return 'pendingInteraction.kind.approval';
    case 'question':
      return 'pendingInteraction.kind.question';
    case 'step_confirm':
      return 'pendingInteraction.kind.step_confirm';
  }
}

export function interactionsFromPermissions(
  pending: Record<string, PendingPermissionRequest>,
): PendingInteraction[] {
  return Object.values(pending).map((req) => ({
    kind: 'approval' as const,
    id: req.request_id,
    sessionId: req.session_id ?? null,
    title: req.message || req.tool_name || 'approval',
    toolName: req.tool_name,
    risk: req.risk,
    createdAt: req.created_at,
    autoResolveAt: typeof req.expires_at === 'number' ? req.expires_at : undefined,
    waitReason: 'approval' as const,
  }));
}

export function interactionsFromQuestions(
  pending: Record<string, PendingUserQuestion>,
): PendingInteraction[] {
  return Object.values(pending).map((q) => ({
    kind: 'question' as const,
    id: q.request_id,
    sessionId: q.session_id ?? null,
    title: q.question,
    createdAt: q.created_at,
    autoResolveAt: typeof q.expires_at === 'number' ? q.expires_at : undefined,
    waitReason: 'questionnaire' as const,
  }));
}

export interface StepConfirmEntry {
  sessionId: string;
  info: StepConfirmInfo;
  runId?: string | null;
}

export function interactionsFromStepConfirms(
  entries: readonly StepConfirmEntry[],
): PendingInteraction[] {
  return entries.map((entry) => ({
    kind: 'step_confirm' as const,
    id: `${entry.runId ?? entry.sessionId}:${entry.info.stepId}`,
    sessionId: entry.sessionId,
    title: entry.info.goal || entry.info.stepId,
    createdAt: 0,
    waitReason: 'plan_confirm' as const,
  }));
}

const KIND_ORDER: Record<PendingInteractionKind, number> = {
  approval: 0,
  question: 1,
  step_confirm: 2,
};

export interface PendingInteractionSources {
  permissions?: Record<string, PendingPermissionRequest>;
  questions?: Record<string, PendingUserQuestion>;
  stepConfirms?: readonly StepConfirmEntry[];
}

/** 汇总三类来源并按 kind 优先级（审批 > 提问 > 步骤确认）→ createdAt → id 排序。 */
export function collectPendingInteractions(
  sources: PendingInteractionSources,
): PendingInteraction[] {
  const all = [
    ...interactionsFromPermissions(sources.permissions ?? {}),
    ...interactionsFromQuestions(sources.questions ?? {}),
    ...interactionsFromStepConfirms(sources.stepConfirms ?? []),
  ];
  return all.sort((a, b) => {
    if (KIND_ORDER[a.kind] !== KIND_ORDER[b.kind]) {
      return KIND_ORDER[a.kind] - KIND_ORDER[b.kind];
    }
    if (a.createdAt !== b.createdAt) return a.createdAt - b.createdAt;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  });
}

function defaultTimeoutSecondsFor(kind: PendingInteractionKind): number | null {
  if (kind === 'approval') return DEFAULT_APPROVAL_TIMEOUT_S;
  if (kind === 'question') return DEFAULT_QUESTION_TIMEOUT_S;
  return null;
}

/**
 * 自动收口时间（epoch ms）。priority: 载荷 autoResolveAt > kind 默认超时
 * 从 createdAt 推导；step_confirm / 未知 createdAt → null（无倒计时）。
 */
export function resolveAutoResolveAtMs(interaction: PendingInteraction): number | null {
  if (typeof interaction.autoResolveAt === 'number' && Number.isFinite(interaction.autoResolveAt)) {
    return interaction.autoResolveAt * 1000;
  }
  const fallback = defaultTimeoutSecondsFor(interaction.kind);
  if (fallback == null || !(interaction.createdAt > 0)) return null;
  return interaction.createdAt * 1000 + fallback * 1000;
}

/** 剩余毫秒（≥0）；无倒计时信息返回 null。 */
export function interactionRemainingMs(
  interaction: PendingInteraction,
  nowMs: number = Date.now(),
): number | null {
  const at = resolveAutoResolveAtMs(interaction);
  if (at == null) return null;
  return Math.max(0, at - nowMs);
}

/**
 * 2026-12-27（ZCode hiddenGrace / snooze）：展示用剩余时间。
 * question 项在宽限期（created_at + 60s 内）或已 snooze 时返回 null ——
 * 不显示倒计时（保留静态等待提示）；其余照常 interactionRemainingMs。
 */
export function displayRemainingMs(
  interaction: PendingInteraction,
  nowMs: number,
  snoozedIds: Readonly<Record<string, true>>,
): number | null {
  if (interaction.kind === 'question') {
    if (snoozedIds[interaction.id]) return null;
    if (
      interaction.createdAt > 0 &&
      nowMs < (interaction.createdAt + QUESTION_HIDDEN_GRACE_S) * 1000
    ) {
      return null;
    }
  }
  return interactionRemainingMs(interaction, nowMs);
}

/** mm:ss 倒计时文本（向上取整到秒；到零显示 0:00，不自动消失 —— 等后端收口）。 */
export function formatInteractionCountdown(remainingMs: number): string {
  const totalSeconds = Math.max(0, Math.ceil(remainingMs / 1000));
  const m = Math.floor(totalSeconds / 60);
  const s = totalSeconds % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

export interface PendingInteractionCounts {
  total: number;
  approval: number;
  question: number;
  step_confirm: number;
}

export function pendingInteractionCounts(
  list: readonly PendingInteraction[],
): PendingInteractionCounts {
  const counts: PendingInteractionCounts = {
    total: list.length,
    approval: 0,
    question: 0,
    step_confirm: 0,
  };
  for (const item of list) counts[item.kind] += 1;
  return counts;
}
