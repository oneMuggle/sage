/**
 * Revision Coach API client.
 *
 * 封装 5 个 IPC 命令对应 backend/revision_coach/router.py 端点。
 */

import type { RevisionSession } from '../../features/research-workspace/types';

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

export const revisionCoachApi = {
  async start(
    projectId: string,
    paperTitle = '',
    roadmap: string[] = [],
  ): Promise<RevisionSession> {
    try {
      return await invoke<RevisionSession>('revision_coach_start', {
        project_id: projectId,
        paper_title: paperTitle,
        roadmap,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async turn(sessionId: string, message: string): Promise<RevisionSession> {
    try {
      return await invoke<RevisionSession>('revision_coach_turn', {
        session_id: sessionId,
        message,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async completeRound(sessionId: string, addressedTitles: string[] = []): Promise<RevisionSession> {
    try {
      return await invoke<RevisionSession>('revision_coach_complete_round', {
        session_id: sessionId,
        addressed_titles: addressedTitles,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async nextRound(sessionId: string): Promise<RevisionSession> {
    try {
      return await invoke<RevisionSession>('revision_coach_next_round', {
        session_id: sessionId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async getSession(sessionId: string): Promise<RevisionSession> {
    try {
      return await invoke<RevisionSession>('revision_coach_get', {
        session_id: sessionId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },
};
