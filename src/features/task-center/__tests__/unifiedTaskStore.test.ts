import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../entities/autonomous-goals/goalApi', () => ({
  listGoals: vi.fn(),
}));
vi.mock('../../../shared/api/todoClient', () => ({
  todoClient: { list: vi.fn() },
}));
vi.mock('../../../shared/api/scheduledClient', () => ({
  scheduledClient: { list: vi.fn() },
}));
vi.mock('../../../shared/api/offPeakApi', () => ({
  offPeakApi: { listAll: vi.fn() },
}));
vi.mock('../../../shared/api/jobsApi', () => ({
  jobsApi: { list: vi.fn() },
}));

import { listGoals } from '../../../entities/autonomous-goals/goalApi';
import { jobsApi } from '../../../shared/api/jobsApi';
import { offPeakApi } from '../../../shared/api/offPeakApi';
import { scheduledClient } from '../../../shared/api/scheduledClient';
import { todoClient } from '../../../shared/api/todoClient';
import { resetUnifiedTaskStore, useUnifiedTaskStore } from '../unifiedTaskStore';

const goal = { id: 'g1', name: 'g', status: 'pending' } as never;
const todo = { id: 1, title: 't', status: 'pending' } as never;
const task = { id: 's1', name: 's', last_status: 'never' } as never;
const offPeak = { task_id: 'o1', title: 'o', status: 'queued' } as never;
const job = { job_id: 'j1', label: 'j', status: 'running' } as never;

describe('unifiedTaskStore', () => {
  beforeEach(() => {
    resetUnifiedTaskStore();
    vi.resetAllMocks();
    vi.mocked(offPeakApi.listAll).mockResolvedValue([] as never);
    vi.mocked(jobsApi.list).mockResolvedValue([] as never);
  });

  it('refresh 同时拉五源并解包两种返回形状', async () => {
    vi.mocked(listGoals).mockResolvedValue({
      items: [goal],
      total: 1,
      limit: 200,
      offset: 0,
    } as never);
    vi.mocked(todoClient.list).mockResolvedValue({
      items: [todo],
      total: 1,
      limit: 200,
      offset: 0,
    } as never);
    vi.mocked(scheduledClient.list).mockResolvedValue([task] as never);
    vi.mocked(offPeakApi.listAll).mockResolvedValue([offPeak] as never);
    vi.mocked(jobsApi.list).mockResolvedValue([job] as never);

    await useUnifiedTaskStore.getState().refresh();

    const s = useUnifiedTaskStore.getState();
    expect(s.goals).toEqual([goal]);
    expect(s.todos).toEqual([todo]);
    expect(s.scheduledTasks).toEqual([task]);
    expect(s.offPeakTasks).toEqual([offPeak]);
    expect(s.jobs).toEqual([job]);
    expect(s.loading).toBe(false);
    expect(s.error).toBeNull();
    expect(s.lastFetchedAt).toBeTypeOf('number');
  });

  it('显式传 limit=200 与 include_completed=true（不依赖默认 limit=50）', async () => {
    vi.mocked(listGoals).mockResolvedValue({ items: [], total: 0, limit: 200, offset: 0 } as never);
    vi.mocked(todoClient.list).mockResolvedValue({
      items: [],
      total: 0,
      limit: 200,
      offset: 0,
    } as never);
    vi.mocked(scheduledClient.list).mockResolvedValue([] as never);

    await useUnifiedTaskStore.getState().refresh();

    expect(listGoals).toHaveBeenCalledWith(undefined, 200, 0);
    expect(todoClient.list).toHaveBeenCalledWith({
      limit: 200,
      offset: 0,
      include_completed: true,
    });
    expect(offPeakApi.listAll).toHaveBeenCalledWith({ limit: 200 });
    expect(jobsApi.list).toHaveBeenCalledWith();
  });

  it('单源失败不阻断其余源（部分失败语义）', async () => {
    vi.mocked(listGoals).mockRejectedValue(new Error('goal down'));
    vi.mocked(todoClient.list).mockResolvedValue({
      items: [todo],
      total: 1,
      limit: 200,
      offset: 0,
    } as never);
    vi.mocked(scheduledClient.list).mockResolvedValue([task] as never);

    await useUnifiedTaskStore.getState().refresh();

    const s = useUnifiedTaskStore.getState();
    expect(s.goals).toEqual([]);
    expect(s.todos).toEqual([todo]);
    expect(s.scheduledTasks).toEqual([task]);
    expect(s.error).toBe('goal down');
  });

  it('并发 refresh 只发一轮请求', async () => {
    let resolveGoals: (v: unknown) => void = () => {};
    vi.mocked(listGoals).mockReturnValue(
      new Promise((resolve) => {
        resolveGoals = resolve;
      }) as never,
    );
    vi.mocked(todoClient.list).mockResolvedValue({
      items: [],
      total: 0,
      limit: 200,
      offset: 0,
    } as never);
    vi.mocked(scheduledClient.list).mockResolvedValue([] as never);

    const first = useUnifiedTaskStore.getState().refresh();
    const second = useUnifiedTaskStore.getState().refresh();
    resolveGoals({ items: [], total: 0, limit: 200, offset: 0 });
    await Promise.all([first, second]);

    expect(listGoals).toHaveBeenCalledTimes(1);
  });
});
