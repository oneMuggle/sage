/**
 * 研究构思 Zustand store。
 *
 * 管理一次选题对话的状态：session 生命周期、对话历史、RQ Brief。
 * 与 backend/research_ideation/agent.py 的 session 状态机对应。
 */

import { create } from 'zustand';

import { researchIdeationApi } from '../../shared/api/researchIdeationApi';

import type { IdeationSession, IdeationStatus, IdeationTurn, RQBrief } from './types';

interface IdeationState {
  sessionId: string | null;
  status: IdeationStatus;
  turns: IdeationTurn[];
  brief: RQBrief | null;
  maxTurns: number;
  maxTurnsCeiling: number;
  isLoading: boolean;
  error: string | null;

  start: (direction: string, workspaceId?: string, maxTurns?: number) => Promise<void>;
  sendTurn: (message: string) => Promise<void>;
  extend: (additionalTurns: number) => Promise<void>;
  finalize: () => Promise<void>;
  reset: () => void;
  loadSession: (session: IdeationSession) => void;
}

const INITIAL_STATE = {
  sessionId: null as string | null,
  status: 'idle' as IdeationStatus,
  turns: [] as IdeationTurn[],
  brief: null as RQBrief | null,
  maxTurns: 10,
  maxTurnsCeiling: 40,
  isLoading: false,
  error: null as string | null,
};

function applySession(session: IdeationSession): Partial<IdeationState> {
  return {
    sessionId: session.id,
    status: session.status as IdeationStatus,
    turns: session.turns,
    brief: session.brief,
    maxTurns: session.max_turns,
    maxTurnsCeiling: session.max_turns_ceiling,
    error: null,
  };
}

export const useIdeationStore = create<IdeationState>((set, get) => ({
  ...INITIAL_STATE,

  async start(direction: string, workspaceId?: string, maxTurns?: number) {
    set({ isLoading: true, error: null });
    try {
      const session = await researchIdeationApi.start(direction, workspaceId, maxTurns);
      set({ ...applySession(session), isLoading: false });
    } catch (error) {
      set({
        isLoading: false,
        error: error instanceof Error ? error.message : '启动失败',
      });
    }
  },

  async sendTurn(message: string) {
    const { sessionId } = get();
    if (!sessionId) return;
    set({ isLoading: true, error: null });
    try {
      const session = await researchIdeationApi.turn(sessionId, message);
      set({ ...applySession(session), isLoading: false });
    } catch (error) {
      set({
        isLoading: false,
        error: error instanceof Error ? error.message : '发送失败',
      });
    }
  },

  async extend(additionalTurns: number) {
    const { sessionId, isLoading } = get();
    if (!sessionId || isLoading) return;
    set({ isLoading: true, error: null });
    try {
      const session = await researchIdeationApi.extend(sessionId, additionalTurns);
      set({ ...applySession(session), isLoading: false });
    } catch (error) {
      set({
        isLoading: false,
        error: error instanceof Error ? error.message : '扩展轮次失败',
      });
    }
  },

  async finalize() {
    const { sessionId } = get();
    if (!sessionId) return;
    set({ isLoading: true, error: null });
    try {
      const session = await researchIdeationApi.finalize(sessionId);
      set({ ...applySession(session), isLoading: false });
    } catch (error) {
      set({
        isLoading: false,
        error: error instanceof Error ? error.message : '生成失败',
      });
    }
  },

  reset() {
    set({ ...INITIAL_STATE });
  },

  loadSession(session: IdeationSession) {
    set({ ...applySession(session) });
  },
}));
