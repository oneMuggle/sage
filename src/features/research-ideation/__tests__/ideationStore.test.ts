/**
 * ideationStore 测试：maxTurns 透传与 extend 轮次扩展。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchIdeationApi } from '../../../shared/api/researchIdeationApi';
import { useIdeationStore } from '../ideationStore';
import type { IdeationSession } from '../types';

vi.mock('../../../shared/api/researchIdeationApi', () => ({
  researchIdeationApi: {
    start: vi.fn(),
    turn: vi.fn(),
    finalize: vi.fn(),
    extend: vi.fn(),
    getSession: vi.fn(),
  },
}));

const mockApi = vi.mocked(researchIdeationApi);

function makeSession(overrides: Partial<IdeationSession> = {}): IdeationSession {
  return {
    id: 's1',
    workspace_id: 'p1',
    status: 'exploring',
    initial_direction: '方向',
    turns: [],
    brief: null,
    max_turns: 10,
    max_turns_ceiling: 40,
    created_at: '',
    updated_at: '',
    ...overrides,
  };
}

describe('ideationStore 轮次扩展', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useIdeationStore.setState({ sessionId: null, maxTurns: 10, error: null, isLoading: false });
  });

  it('start 透传 maxTurns 并应用服务端返回值', async () => {
    mockApi.start.mockResolvedValue(makeSession({ max_turns: 20 }));
    await useIdeationStore.getState().start('方向', 'p1', 20);
    expect(mockApi.start).toHaveBeenCalledWith('方向', 'p1', 20);
    expect(useIdeationStore.getState().maxTurns).toBe(20);
    expect(useIdeationStore.getState().maxTurnsCeiling).toBe(40);
  });

  it('extend 更新 maxTurns', async () => {
    useIdeationStore.setState({ sessionId: 's1' });
    mockApi.extend.mockResolvedValue(makeSession({ max_turns: 15 }));
    await useIdeationStore.getState().extend(5);
    expect(mockApi.extend).toHaveBeenCalledWith('s1', 5);
    expect(useIdeationStore.getState().maxTurns).toBe(15);
  });

  it('extend 失败写 error', async () => {
    useIdeationStore.setState({ sessionId: 's1' });
    mockApi.extend.mockRejectedValue(new Error('已达上限'));
    await useIdeationStore.getState().extend(5);
    expect(useIdeationStore.getState().error).toBe('已达上限');
  });

  it('isLoading 期间 extend 重入被忽略', async () => {
    useIdeationStore.setState({ sessionId: 's1', isLoading: true });
    await useIdeationStore.getState().extend(5);
    expect(mockApi.extend).not.toHaveBeenCalled();
  });
});
