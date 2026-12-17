/**
 * Peer review IPC command routes.
 *
 * 三个命令对应 backend/peer_review/router.py 的端点：
 * - run: 启动 4-agent 模拟审稿
 * - roles: 获取可用审稿角色列表
 * - calibrate: gold set 校准（逐例审稿对照裁决决策测 FNR/FPR）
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
  peer_review_calibrate: {
    method: 'POST',
    path: () => '/api/v1/peer-review/calibrate',
    body: (a) => ({
      cases: a.cases ?? [],
      venue: a.venue ?? '',
    }),
  },
};
