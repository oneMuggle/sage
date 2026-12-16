/**
 * Revision Coach API client.
 *
 * 封装 7 个 IPC 命令对应 backend/revision_coach/router.py 端点
 * （含 P1-3 的补丁提议与应用）。
 */

import type { RevisionSession, RrMatrixView } from '../../features/research-workspace/types';

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

export interface ApplyPatchResult {
  session: RevisionSession;
  draft: string;
}

export interface RrFindingPayload {
  role?: string;
  severity?: string;
  title?: string;
  evidence?: string;
  evidence_ok?: boolean;
}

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

  async proposePatch(
    sessionId: string,
    oldText: string,
    newText: string,
    roadmapItem = '',
    rationale = '',
  ): Promise<RevisionSession> {
    try {
      return await invoke<RevisionSession>('revision_coach_propose_patch', {
        session_id: sessionId,
        old_text: oldText,
        new_text: newText,
        roadmap_item: roadmapItem,
        rationale,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async applyPatch(sessionId: string, patchId: string, draft: string): Promise<ApplyPatchResult> {
    try {
      return await invoke<ApplyPatchResult>('revision_coach_apply_patch', {
        session_id: sessionId,
        patch_id: patchId,
        draft,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** R&R 追溯矩阵：路线图项 → 补丁 → 复验状态（确定性，无 LLM）。 */
  async rrMatrix(
    sessionId: string,
    payload: { draft: string; findings?: RrFindingPayload[] },
  ): Promise<RrMatrixView> {
    try {
      return await invoke<RrMatrixView>('revision_coach_rr_matrix', {
        session_id: sessionId,
        draft: payload.draft,
        findings: payload.findings ?? [],
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },
};
