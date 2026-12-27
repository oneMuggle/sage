/**
 * Research Ideation API client.
 *
 * Wraps IPC invoke() for the 4 research-ideation endpoints.
 */

import type { IdeationSession } from '../../features/research-ideation/types';

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

export const researchIdeationApi = {
  async start(
    initialDirection: string,
    workspaceId?: string,
    maxTurns?: number,
  ): Promise<IdeationSession> {
    try {
      return await invoke<IdeationSession>('research_ideation_start', {
        initial_direction: initialDirection,
        workspace_id: workspaceId ?? null,
        max_turns: maxTurns ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async turn(sessionId: string, userMessage: string): Promise<IdeationSession> {
    try {
      return await invoke<IdeationSession>('research_ideation_turn', {
        session_id: sessionId,
        user_message: userMessage,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async extend(sessionId: string, additionalTurns: number): Promise<IdeationSession> {
    try {
      return await invoke<IdeationSession>('research_ideation_extend', {
        session_id: sessionId,
        additional_turns: additionalTurns,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async finalize(sessionId: string): Promise<IdeationSession> {
    try {
      return await invoke<IdeationSession>('research_ideation_finalize', {
        session_id: sessionId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async getSession(sessionId: string): Promise<IdeationSession> {
    try {
      return await invoke<IdeationSession>('research_ideation_get', {
        session_id: sessionId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },
};
