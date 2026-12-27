// src/entities/question/questionState.ts
import { create } from 'zustand';

import type { UserQuestion } from '../../shared/api';

/**
 * 用户提问状态 — M2 part B: AskUserQuestion。
 *
 * 后端 agent 循环在 ask_user_question 工具调用前发出
 * `state: 'ask_user_question'` 流事件（携带 UserQuestion 载荷），然后阻塞
 * 等待（最长 300s；超时 = 空应答，agent 带"用户未回答"软结果继续）。
 * 本 store 持有「当前待应答提问」，驱动 QuestionDialog 模态框的显示/隐藏。
 *
 * 状态转移:
 *   null ──setFromEvent()──▶ UserQuestion (对话框弹出)
 *     ▲                          │
 *     └──────── resolve() ───────┘ (提交/流结束/流错误)
 *
 * 与 permissionState 同构：同一时刻至多一个待应答提问（后端单 agent 循环
 * 串行卡点）；重复 setFromEvent 直接替换（后到者覆盖）。
 *
 * S4 (2026-09-06) 多会话并行：请求记录归属会话（session_id），侧边栏
 * 据此按会话聚合"待应答"注意力点；resolve(sessionId) 定向清除 ——
 * 会话 A 的流结束不能误关会话 B 的提问对话框。无参 resolve() 保留
 * QuestionDialog 等旧调用方的全清语义。
 */
export type PendingUserQuestion = UserQuestion & { /** 事件来源会话（S4） */ session_id?: string };

export interface QuestionState {
  /** 按会话归档的挂起请求 (2026-09 修复: 并行会话互不覆盖) */
  pendingBySession: Record<string, PendingUserQuestion>;
  /** 当前待待应答提问；null 表示无挂起提问（对话框隐藏） */
  currentQuestion: PendingUserQuestion | null;
  /**
   * 2026-12-26：按会话积累的同批（澄清问卷）提问，按 batch_index 排序。
   * 仅 batch_total>1 的载荷进入；Dock/Dialog 在批次长度 >1 时渲染
   * QuestionnairePanel（一次问卷 stepper）。
   */
  batchBySession: Record<string, PendingUserQuestion[]>;
  /**
   * 2026-12-26：Chat 页 QuestionDock 当前挂载的会话 —— 全局浮动
   * QuestionDialog 据此让位（该会话的提问由 composer Dock 渲染，避免双显）。
   * null 表示无 Dock 挂载（非 Chat 页面 → 浮动卡兜底）。
   */
  dockSessionId: string | null;
  /** 流事件到达 → 弹出对话框（不可变替换，不 mutate 旧对象）；sessionId 记录归属 */
  setFromEvent: (payload: UserQuestion, sessionId?: string) => void;
  /** 应答完成 / 流结束 / 流错误 → 关闭对话框；传 sessionId 时仅清除该会话的提问 */
  resolve: (sessionId?: string) => void;
  /**
   * P2-X：流结束时的会话清理 —— 定时提问仍在迟到回答窗口内则**保留**对话框
   * （后端 gate 仍可接受迟到补答），其余照 resolve(sessionId) 语义清除。
   */
  resolveOnStreamEnd: (sessionId: string) => void;
  /** P2-X：按 request_id 精确关闭一条提问（不动其它会话的待答提问） */
  resolveRequest: (requestId: string) => void;
  /** 2026-12-26：QuestionDock 挂载/卸载时登记（null=无 Dock） */
  setDockSession: (sessionId: string | null) => void;
  /**
   * 2026-12-27（ZCode snooze 语义）：已 snooze（用户首次有效操作 → 暂缓自动
   * 超时）的 request_id 集合。snoozed 的提问不再展示自动继续倒计时/过期 banner。
   */
  snoozedIds: Record<string, true>;
  /** 2026-12-27：标记某提问已 snooze（幂等；乐观标记防重复请求） */
  markSnoozed: (requestId: string) => void;
}

/** 2026-12-27（ZCode hiddenGrace）：提问到达后的「隐藏宽限」秒数 ——
 * 宽限期内不显示自动继续倒计时（仅静态等待提示）；过后才出现倒计时。 */
export const QUESTION_HIDDEN_GRACE_S = 60;

/**
 * 2026-12-26：取指定会话的挂起提问（Dock 用；区别于 currentQuestion 的
 * "首个待答"语义 —— 并发会话时 Dock 只显示自己会话的提问）。
 */
export function questionForSession(
  state: Pick<QuestionState, 'pendingBySession'>,
  sessionId: string | null | undefined,
): PendingUserQuestion | null {
  return state.pendingBySession[sessionId ?? '__global__'] ?? null;
}

/** 2026-12-26：取指定会话的同批提问（澄清问卷，已按 batch_index 排序）；无批次返回 null。 */
export function batchForSession(
  state: Pick<QuestionState, 'batchBySession'>,
  sessionId: string | null | undefined,
): PendingUserQuestion[] | null {
  const list = state.batchBySession[sessionId ?? '__global__'];
  return list && list.length > 0 ? list : null;
}

/** P2-X：后端默认迟到回答窗口（秒，与 question_gate.LATE_ANSWER_TTL_S 一致）。 */
export const DEFAULT_LATE_WINDOW_S = 300;

/** 非 timed 提问的默认等待秒数（与 question_gate.DEFAULT_QUESTION_TIMEOUT_S 一致）。 */
export const DEFAULT_QUESTION_TIMEOUT_S = 300;

/**
 * P2-X（2026-12-26 泛化）：该提问在流结束后是否仍可迟到补答（保留对话框）。
 *
 * 等待**已到期**（此时后端超时分支已原子登记 late handler）且仍在迟到
 * 窗口内才保留；未到期即流结束说明 run 被取消/出错，后端未登记 late，
 * 保留对话框只会误导用户。
 * timed 提问用载荷 expires_at / late_expires_at；非 timed 提问按
 * created_at + 默认 300s 推导超时点（+300s 迟到窗口）—— 后端 2026-12-26
 * 起对所有提问超时都登记 late handler。
 */
export function isKeptForLateAnswer(q: PendingUserQuestion, nowMs: number = Date.now()): boolean {
  const expiresAtS =
    typeof q.expires_at === 'number' ? q.expires_at : q.created_at + DEFAULT_QUESTION_TIMEOUT_S;
  if (nowMs < expiresAtS * 1000) return false;
  const lateExpiresAtS =
    typeof q.late_expires_at === 'number' ? q.late_expires_at : expiresAtS + DEFAULT_LATE_WINDOW_S;
  return nowMs < lateExpiresAtS * 1000;
}

function pickDisplayedQuestion(
  pending: Record<string, PendingUserQuestion>,
): PendingUserQuestion | null {
  const list = Object.values(pending);
  return list.length > 0 ? list[0] : null;
}

/** 2026-12-26：该载荷是否属于多题批次（batch_total>1 才进 batchBySession）。 */
function isBatchPayload(q: PendingUserQuestion): boolean {
  return (
    typeof q.batch_index === 'number' && typeof q.batch_total === 'number' && q.batch_total > 1
  );
}

function dropBatchForSession(
  batch: Record<string, PendingUserQuestion[]>,
  sessionId: string,
): Record<string, PendingUserQuestion[]> {
  const next: Record<string, PendingUserQuestion[]> = {};
  for (const [k, list] of Object.entries(batch)) {
    if (list.some((q) => (q.session_id ?? null) === sessionId)) continue;
    next[k] = list;
  }
  return next;
}

function filterBatchByRequest(
  batch: Record<string, PendingUserQuestion[]>,
  requestId: string,
): Record<string, PendingUserQuestion[]> {
  const next: Record<string, PendingUserQuestion[]> = {};
  for (const [k, list] of Object.entries(batch)) {
    const kept = list.filter((q) => q.request_id !== requestId);
    if (kept.length > 0) next[k] = kept;
  }
  return next;
}

function filterBatchOnStreamEnd(
  batch: Record<string, PendingUserQuestion[]>,
  sessionId: string,
  nowMs: number,
): Record<string, PendingUserQuestion[]> {
  const next: Record<string, PendingUserQuestion[]> = {};
  for (const [k, list] of Object.entries(batch)) {
    const kept = list.filter(
      (q) => (q.session_id ?? null) !== sessionId || isKeptForLateAnswer(q, nowMs),
    );
    if (kept.length > 0) next[k] = kept;
  }
  return next;
}

/** 2026-12-27：从 snoozedIds 中移除已结算的 request_id（无变化时返回原引用）。 */
function withoutSnoozed(
  snoozed: Record<string, true>,
  removeIds: readonly string[],
): Record<string, true> {
  if (removeIds.length === 0) return snoozed;
  let changed = false;
  const next: Record<string, true> = { ...snoozed };
  for (const id of removeIds) {
    if (next[id]) {
      delete next[id];
      changed = true;
    }
  }
  return changed ? next : snoozed;
}

export const useQuestionState = create<QuestionState>((set) => ({
  currentQuestion: null,
  pendingBySession: {},
  batchBySession: {},
  dockSessionId: null,
  snoozedIds: {},
  // 浅拷贝载荷：流事件对象来自 IPC 反序列化，复制一份避免调用方
  // 后续 mutate 同一引用造成 UI 与 store 不一致。
  setFromEvent: (payload, sessionId) =>
    set((prev) => {
      const question: PendingUserQuestion = { ...payload, session_id: sessionId };
      // 2026-09 修复: 同 permissionState —— 按会话归档, 后到者不顶掉已展示的
      const key = sessionId ?? '__global__';
      const pending = { ...prev.pendingBySession, [key]: question };
      const displayed = prev.currentQuestion;
      // 同会话的后续请求 = 替换已展示的(保留旧语义, 对话框随之重置);
      // 异会话请求不抢夺已展示的 —— 这是 2026-09 修复的核心:
      // A 卡提问时 B 的请求此前会把 A 顶掉且永不恢复。
      const currentQuestion =
        displayed == null || (displayed.session_id ?? null) === (sessionId ?? null)
          ? question
          : displayed;
      if (!isBatchPayload(question)) {
        return { pendingBySession: pending, currentQuestion };
      }
      // 2026-12-26 一次问卷：同批提问按 request_id 去重积累，按 batch_index 排序。
      const existing = (prev.batchBySession[key] ?? []).filter(
        (item) => item.request_id !== question.request_id,
      );
      const merged = [...existing, question].sort(
        (a, b) => (a.batch_index ?? 0) - (b.batch_index ?? 0),
      );
      return {
        pendingBySession: pending,
        currentQuestion,
        batchBySession: { ...prev.batchBySession, [key]: merged },
      };
    }),
  resolve: (sessionId) =>
    set((prev) => {
      // 未指定会话 = 全清（QuestionDialog 提交后调用）
      if (sessionId == null) {
        return { currentQuestion: null, pendingBySession: {}, batchBySession: {}, snoozedIds: {} };
      }
      const pending: Record<string, PendingUserQuestion> = {};
      const removedIds: string[] = [];
      let removedDisplayed = false;
      for (const [k, q] of Object.entries(prev.pendingBySession)) {
        if (q.session_id === sessionId) {
          removedIds.push(q.request_id);
          if (prev.currentQuestion === q) removedDisplayed = true;
          continue;
        }
        pending[k] = q;
      }
      for (const list of Object.values(prev.batchBySession)) {
        for (const q of list) {
          if ((q.session_id ?? null) === sessionId) removedIds.push(q.request_id);
        }
      }
      const batchBySession = dropBatchForSession(prev.batchBySession, sessionId);
      const base = {
        pendingBySession: pending,
        batchBySession,
        snoozedIds: withoutSnoozed(prev.snoozedIds, removedIds),
      };
      if (!removedDisplayed) return base;
      return { ...base, currentQuestion: pickDisplayedQuestion(pending) };
    }),
  resolveOnStreamEnd: (sessionId) =>
    set((prev) => {
      const nowMs = Date.now();
      const pending: Record<string, PendingUserQuestion> = {};
      const removedIds: string[] = [];
      let removedDisplayed = false;
      for (const [k, q] of Object.entries(prev.pendingBySession)) {
        if (q.session_id === sessionId && !isKeptForLateAnswer(q, nowMs)) {
          removedIds.push(q.request_id);
          if (prev.currentQuestion === q) removedDisplayed = true;
          continue;
        }
        pending[k] = q;
      }
      for (const list of Object.values(prev.batchBySession)) {
        for (const q of list) {
          if ((q.session_id ?? null) === sessionId && !isKeptForLateAnswer(q, nowMs)) {
            removedIds.push(q.request_id);
          }
        }
      }
      const batchBySession = filterBatchOnStreamEnd(prev.batchBySession, sessionId, nowMs);
      const base = {
        pendingBySession: pending,
        batchBySession,
        snoozedIds: withoutSnoozed(prev.snoozedIds, removedIds),
      };
      if (!removedDisplayed) return base;
      return { ...base, currentQuestion: pickDisplayedQuestion(pending) };
    }),
  resolveRequest: (requestId) =>
    set((prev) => {
      const pending: Record<string, PendingUserQuestion> = {};
      let removedDisplayed = false;
      for (const [k, q] of Object.entries(prev.pendingBySession)) {
        if (q.request_id === requestId) {
          if (prev.currentQuestion === q) removedDisplayed = true;
          continue;
        }
        pending[k] = q;
      }
      const batchBySession = filterBatchByRequest(prev.batchBySession, requestId);
      const base = {
        pendingBySession: pending,
        batchBySession,
        snoozedIds: withoutSnoozed(prev.snoozedIds, [requestId]),
      };
      if (!removedDisplayed) return base;
      return { ...base, currentQuestion: pickDisplayedQuestion(pending) };
    }),
  setDockSession: (sessionId) => set({ dockSessionId: sessionId }),
  markSnoozed: (requestId) =>
    set((prev) => {
      if (prev.snoozedIds[requestId]) return prev;
      return { snoozedIds: { ...prev.snoozedIds, [requestId]: true } };
    }),
}));

export interface QuestionStateAuditInput {
  pendingCount?: number;
  currentRequestId?: string | null;
  optionCount?: number;
  multiSelect?: boolean;
  currentSessionId?: string | null;
}

export function buildQuestionStateAuditSnapshot(input: QuestionStateAuditInput = {}): string {
  const pendingCount = Math.max(0, input.pendingCount ?? 0);
  const currentRequestId = (input.currentRequestId ?? '').trim() || 'none';
  const optionCount = Math.max(0, input.optionCount ?? 0);
  const multiSelect = Boolean(input.multiSelect);
  const currentSessionId = (input.currentSessionId ?? '').trim() || 'none';
  return `pending:${pendingCount}|req:${currentRequestId}|options:${optionCount}|multi:${multiSelect ? 'yes' : 'no'}|session:${currentSessionId}`;
}

export function buildQuestionStateAuditJson(input: QuestionStateAuditInput = {}): string {
  const pendingCount = Math.max(0, input.pendingCount ?? 0);
  const currentRequestId = (input.currentRequestId ?? '').trim() || 'none';
  const optionCount = Math.max(0, input.optionCount ?? 0);
  const multiSelect = Boolean(input.multiSelect);
  const currentSessionId = (input.currentSessionId ?? '').trim() || 'none';
  return JSON.stringify({
    pendingCount,
    currentRequestId,
    optionCount,
    multiSelect,
    currentSessionId,
    snapshot: buildQuestionStateAuditSnapshot(input),
  });
}

export function auditQuestionStateGovernance(
  state: {
    pendingCount?: number;
    maxQueueDepth?: number;
  } = {},
): {
  module: 'src/entities/question/questionState.ts';
  phase: 'P154';
  pendingCount: number;
  maxQueueDepth: number;
  healthy: boolean;
} {
  const pendingCount =
    typeof state.pendingCount === 'number' && Number.isFinite(state.pendingCount)
      ? Math.max(0, Math.trunc(state.pendingCount))
      : 0;
  const maxQueueDepth =
    typeof state.maxQueueDepth === 'number' && Number.isFinite(state.maxQueueDepth)
      ? Math.max(1, Math.min(200, Math.trunc(state.maxQueueDepth)))
      : 50;
  return {
    module: 'src/entities/question/questionState.ts',
    phase: 'P154',
    pendingCount,
    maxQueueDepth,
    healthy: pendingCount <= maxQueueDepth,
  };
}
