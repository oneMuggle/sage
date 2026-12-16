import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';

import {
  projectApi,
  type ProjectListResult,
  type ProjectStatus,
  type ProjectSummary,
} from '../../shared/api';
import type { Session } from '../../shared/lib/store';

export const PROJECT_PAGE_SIZE = 50;
export const PROJECT_SESSION_PAGE_SIZE = 20;

export const projectQueryKeys = {
  all: ['projects'] as const,
  lists: ['projects', 'list'] as const,
  list: (status: ProjectStatus | 'all') => ['projects', 'list', status] as const,
  detail: (projectId: string) => ['projects', 'detail', projectId] as const,
  sessions: (projectId: string, query: string) =>
    ['projects', 'sessions', projectId, query] as const,
};

/** 项目清单（服务端 status + offset 分页；累计页拼接后可直接过滤/排序）。 */
export function useProjectListQuery(status: ProjectStatus | 'all' = 'active') {
  return useInfiniteQuery({
    queryKey: projectQueryKeys.list(status),
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      projectApi.listPage({
        status,
        limit: PROJECT_PAGE_SIZE,
        offset: pageParam,
      }),
    getNextPageParam: (lastPage, allPages) =>
      lastPage.hasMore
        ? allPages.reduce((count, page) => count + page.projects.length, 0)
        : undefined,
    staleTime: 30_000,
  });
}

export function flattenProjectPages(
  data: { pages: ProjectListResult[] } | undefined,
): ProjectSummary[] {
  return data?.pages.flatMap((page) => page.projects) ?? [];
}

export function useProjectDetailQuery(projectId: string | undefined) {
  return useQuery({
    queryKey: projectQueryKeys.detail(projectId ?? ''),
    queryFn: () => projectApi.get(projectId as string),
    enabled: Boolean(projectId),
    staleTime: 30_000,
  });
}

/** 项目会话页（标题搜索 + offset 分页）。 */
export function useProjectSessionsQuery(projectId: string, query: string) {
  return useInfiniteQuery({
    queryKey: projectQueryKeys.sessions(projectId, query),
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      projectApi.listSessionsPage(projectId, {
        q: query || undefined,
        limit: PROJECT_SESSION_PAGE_SIZE,
        offset: pageParam,
      }),
    getNextPageParam: (lastPage, allPages) =>
      lastPage.hasMore
        ? allPages.reduce((count, page) => count + page.sessions.length, 0)
        : undefined,
    enabled: Boolean(projectId),
    staleTime: 15_000,
  });
}

export function flattenSessionPages(
  data: { pages: Array<{ sessions: Session[] }> } | undefined,
): Session[] {
  return data?.pages.flatMap((page) => page.sessions) ?? [];
}

/** 项目域 mutation 之后的统一缓存失效入口。 */
export function useInvalidateProjects(): () => Promise<void> {
  const queryClient = useQueryClient();
  return useCallback(
    () => queryClient.invalidateQueries({ queryKey: projectQueryKeys.all }),
    [queryClient],
  );
}
