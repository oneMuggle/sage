/**
 * Peer review IPC command routes.
 *
 * 两个命令对应 backend/peer_review/router.py 的端点：
 * - run: 启动 4-agent 模拟审稿
 * - roles: 获取可用审稿角色列表
 */
import type { CommandRoute } from '../commands';

export const peerReviewRoutes: Record<string, CommandRoute> = {
  peer_review_run: {
    method: 'POST',
    path: () => '/api/v1/peer-review/run',
  },
  peer_review_roles: {
    method: 'GET',
    path: () => '/api/v1/peer-review/roles',
  },
};
