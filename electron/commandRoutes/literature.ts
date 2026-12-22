/**
 * Literature runs IPC command routes.
 *
 * 13 个命令对应 backend/literature/router.py 的 13 个端点
 * （创建 / 列表 / 状态 / 导航 / 范围确认 / prepare / record / run / validate / passport
 *  + PRISMA 筛查 screen / get / decisions）。
 */
import type { CommandRoute } from '../commands';

function runPath(a: Record<string, unknown>): string {
  return `/api/v1/literature-runs/${encodeURIComponent(String(a.run_id))}`;
}

function workspaceQuery(a: Record<string, unknown>): string {
  return new URLSearchParams({
    workspace_path: String(a.workspace_path ?? ''),
  }).toString();
}

export const literatureRoutes: Record<string, CommandRoute> = {
  literature_site_list: {
    method: 'GET',
    path: () => '/api/v1/literature-sites',
  },
  literature_run_create: {
    method: 'POST',
    path: () => '/api/v1/literature-runs',
    body: (a) => ({
      workspace_path: a.workspace_path,
      topic: a.topic,
      site_id: a.site_id ?? null,
    }),
  },
  literature_run_list: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams({
        workspace_path: String(a.workspace_path ?? ''),
      });
      if (a.limit != null) params.set('limit', String(a.limit));
      return `/api/v1/literature-runs?${params.toString()}`;
    },
  },
  literature_run_get: {
    method: 'GET',
    path: (a) => `${runPath(a)}?${workspaceQuery(a)}`,
  },
  literature_run_next: {
    method: 'GET',
    path: (a) => `${runPath(a)}/next?${workspaceQuery(a)}`,
  },
  literature_run_scope: {
    method: 'POST',
    path: (a) => `${runPath(a)}/scope`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      answer: a.answer,
    }),
  },
  literature_run_prepare: {
    method: 'POST',
    path: (a) => `${runPath(a)}/prepare`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      stage: a.stage,
    }),
  },
  literature_run_record: {
    method: 'POST',
    path: (a) => `${runPath(a)}/record`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      stage: a.stage,
      result: a.result,
    }),
  },
  literature_run_run: {
    method: 'POST',
    path: (a) => `${runPath(a)}/run`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      stage: a.stage,
    }),
  },
  literature_run_auto: {
    method: 'POST',
    path: (a) => `${runPath(a)}/auto`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      max_steps: a.max_steps ?? 1,
    }),
  },
  literature_run_validate: {
    method: 'POST',
    path: (a) => `${runPath(a)}/validate`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      stage: a.stage,
    }),
  },
  literature_run_passport: {
    method: 'POST',
    path: (a) => `${runPath(a)}/passport`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      make_zip: a.make_zip ?? true,
    }),
  },
  literature_run_prisma_screen: {
    method: 'POST',
    path: (a) => `${runPath(a)}/prisma/screen`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      criteria: a.criteria ?? {},
      overrides: a.overrides ?? [],
    }),
  },
  literature_run_prisma_get: {
    method: 'GET',
    path: (a) => `${runPath(a)}/prisma?${workspaceQuery(a)}`,
  },
  literature_run_prisma_decide: {
    method: 'POST',
    path: (a) => `${runPath(a)}/prisma/decisions`,
    body: (a) => ({
      workspace_path: a.workspace_path,
      decisions: a.decisions ?? [],
    }),
  },
};
