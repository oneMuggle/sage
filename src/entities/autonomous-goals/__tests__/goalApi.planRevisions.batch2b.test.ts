/**
 * 批次 2B（G10）—— 目标计划版本端点的请求契约。
 *
 * 只断言"前端打的是什么 URL"：路径、method、limit 参数。
 * 返回体的形状由后端 `GET /api/v1/goals/{goal_id}/plan/revisions` 保证。
 */
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/backendRequest', () => ({
  backendRequest: vi.fn(),
}));

import { backendRequest } from '../../../shared/api/backendRequest';
import { listGoalPlanRevisions } from '../goalApi';

describe('listGoalPlanRevisions（G10）', () => {
  it('默认按 limit=50 请求计划版本端点', async () => {
    vi.mocked(backendRequest).mockResolvedValue({
      goal_id: 'g1',
      revisions: [],
      count: 0,
    } as never);

    await listGoalPlanRevisions('g1');

    expect(backendRequest).toHaveBeenCalledWith({
      method: 'GET',
      path: '/api/v1/goals/g1/plan/revisions?limit=50',
    });
  });

  it('支持自定义 limit', async () => {
    vi.mocked(backendRequest).mockResolvedValue({
      goal_id: 'g1',
      revisions: [],
      count: 0,
    } as never);

    await listGoalPlanRevisions('g1', 5);

    expect(backendRequest).toHaveBeenCalledWith({
      method: 'GET',
      path: '/api/v1/goals/g1/plan/revisions?limit=5',
    });
  });

  it('原样返回后端的版本列表', async () => {
    const revisions = [
      {
        goal_id: 'g1',
        revision: 2,
        plan: [{ task_id: 't1', description: '写文档' }],
        reason: 'round 2',
        created_at: '2026-12-07T03:15:22.123456+00:00',
      },
    ];
    vi.mocked(backendRequest).mockResolvedValue({
      goal_id: 'g1',
      revisions,
      count: 1,
    } as never);

    const result = await listGoalPlanRevisions('g1');

    expect(result.count).toBe(1);
    expect(result.revisions[0].revision).toBe(2);
    expect(result.revisions[0].plan[0].description).toBe('写文档');
  });
});
