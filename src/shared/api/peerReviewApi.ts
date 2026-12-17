/**
 * Peer Review API client.
 *
 * 封装 3 个 IPC 命令对应 backend/peer_review/router.py 端点
 * （run / roles / calibrate）。
 */

import type {
  PeerReviewReport,
  ReviewCalibrationCaseInput,
  ReviewCalibrationResult,
} from '../../features/research-workspace/types';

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

  /** gold set 校准：逐例运行审稿面板并对照裁决决策测 FNR/FPR。 */
  async calibrate(
    cases: ReviewCalibrationCaseInput[],
    venue = '',
  ): Promise<ReviewCalibrationResult> {
    try {
      return await invoke<ReviewCalibrationResult>('peer_review_calibrate', {
        cases: cases.map((item) => ({
          paperTitle: item.paperTitle,
          paperContent: item.paperContent,
          expectedDecision: item.expectedDecision,
        })),
        venue,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },
};
