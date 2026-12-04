/**
 * M8（2026-12-04）：计划生命周期 IPC 路由 —— 修订历史 + markdown 导出。
 *
 * 独立成文件而非塞进 commands.test.ts —— 后者已达 architecture-baseline.json
 * 上限（1455 行），新增行会触发架构棘轮红线。
 */
import { describe, expect, it } from 'vitest';

import { COMMAND_ROUTES } from '../commands';

describe('M8 plan lifecycle IPC routes', () => {
  it('orchestration_get_plan_revisions is GET /api/v1/orch/runs/{run_id}/plan/revisions', () => {
    const route = COMMAND_ROUTES['orchestration_get_plan_revisions'];
    expect(route.method).toBe('GET');
    expect(route.path({ run_id: 'orch-abc' })).toBe(
      '/api/v1/orch/runs/orch-abc/plan/revisions',
    );
  });

  it('orchestration_get_plan_revisions accepts camelCase runId', () => {
    const route = COMMAND_ROUTES['orchestration_get_plan_revisions'];
    expect(route.path({ runId: 'orch-abc' })).toBe(
      '/api/v1/orch/runs/orch-abc/plan/revisions',
    );
  });

  it('orchestration_export_plan_markdown is POST /api/v1/orch/runs/{run_id}/plan/markdown', () => {
    const route = COMMAND_ROUTES['orchestration_export_plan_markdown'];
    expect(route.method).toBe('POST');
    expect(route.path({ run_id: 'orch-abc' })).toBe(
      '/api/v1/orch/runs/orch-abc/plan/markdown',
    );
  });

  it('orchestration_export_plan_markdown accepts camelCase runId', () => {
    const route = COMMAND_ROUTES['orchestration_export_plan_markdown'];
    expect(route.path({ runId: 'orch-abc' })).toBe(
      '/api/v1/orch/runs/orch-abc/plan/markdown',
    );
  });

  it('revision and markdown routes stay siblings of the update_plan route', () => {
    const updatePlan = COMMAND_ROUTES['orchestration_update_plan'];
    const revisions = COMMAND_ROUTES['orchestration_get_plan_revisions'];
    const markdown = COMMAND_ROUTES['orchestration_export_plan_markdown'];
    const base = updatePlan.path({ run_id: 'r1' });
    expect(revisions.path({ run_id: 'r1' })).toBe(`${base}/revisions`);
    expect(markdown.path({ run_id: 'r1' })).toBe(`${base}/markdown`);
  });

  it('run_id is URL-encoded to prevent path traversal', () => {
    const route = COMMAND_ROUTES['orchestration_get_plan_revisions'];
    expect(route.path({ run_id: 'a/b' })).toBe('/api/v1/orch/runs/a%2Fb/plan/revisions');
  });
});
