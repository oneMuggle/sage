/**
 * Peer Review API client.
 *
 * 封装 2 个 IPC 命令对应 backend/peer_review/router.py 端点。
 */

import type { PeerReviewReport } from '../../features/research-workspace/types';

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

export const peerReviewApi = {
  async run(
    projectId: string,
    paperContent: string,
    paperTitle = '',
    roles?: string[],
    venue = '',
  ): Promise<PeerReviewReport> {
    try {
      return await invoke<PeerReviewReport>('peer_review_run', {
        project_id: projectId,
        paper_title: paperTitle,
        paper_content: paperContent,
        roles: roles ?? null,
        venue,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async roles(): Promise<string[]> {
    try {
      const result = await invoke<{ roles: string[] }>('peer_review_roles', {});
      return result.roles;
    } catch (error) {
      throw handleApiError(error);
    }
  },
};
