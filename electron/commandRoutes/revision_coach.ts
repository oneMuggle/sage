/**
 * Revision coach IPC command routes.
 *
 * 七个命令对应 backend/revision_coach/router.py 的端点：
 * - start: 启动修订教练会话
 * - turn: 发送一轮修订对话
 * - complete_round: 完成当前修订轮次
 * - next_round: 开始下一修订轮次
 * - get: 获取修订会话状态
 * - propose_patch: 提议一条修订补丁（P1-3）
 * - apply_patch: 把补丁应用到稿件
 * - rr_matrix: 构建 R&R 追溯矩阵（路线图项 → 补丁 → 复验状态）
 */
import type { CommandRoute } from '../commands';

export const revisionCoachRoutes: Record<string, CommandRoute> = {
  revision_coach_start: {
    method: 'POST',
    path: () => '/api/v1/revision-coach/start',
  },
  revision_coach_turn: {
    method: 'POST',
    path: () => '/api/v1/revision-coach/turn',
  },
  revision_coach_complete_round: {
    method: 'POST',
    path: () => '/api/v1/revision-coach/complete-round',
  },
  revision_coach_next_round: {
    method: 'POST',
    path: () => '/api/v1/revision-coach/next-round',
  },
  revision_coach_get: {
    method: 'GET',
    path: (args) => `/api/v1/revision-coach/${encodeURIComponent(String(args.session_id))}`,
  },
  revision_coach_propose_patch: {
    method: 'POST',
    path: () => '/api/v1/revision-coach/patches',
  },
  revision_coach_apply_patch: {
    method: 'POST',
    path: (args) =>
      `/api/v1/revision-coach/patches/${encodeURIComponent(String(args.patch_id))}/apply`,
  },
  revision_coach_rr_matrix: {
    method: 'POST',
    path: (args) =>
      `/api/v1/revision-coach/${encodeURIComponent(String(args.session_id))}/rr-matrix`,
  },
  revision_coach_drift_check: {
    method: 'POST',
    path: () => '/api/v1/revision-coach/drift-check',
  },
};
