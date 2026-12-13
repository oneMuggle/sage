/**
 * P2: MemoryBrowser 已归档（软失效）只读视图测试。
 *
 * 归档行来自独立只读端点 getArchivedMemories，不参与召回/删除；
 * 从 MemoryBrowser.test.tsx 拆出以保持架构行数红线（≤800 行）。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getMemoriesMock = vi.fn();
const getArchivedMemoriesMock = vi.fn();
const restoreArchivedMemoryMock = vi.fn();
const getSessionSummariesMock = vi.fn();
const getRecentSummarySessionsMock = vi.fn();
const getQualityCandidatesMock = vi.fn();
const agentsListMock = vi.fn();

vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>();
  return { ...actual, useNavigate: () => vi.fn() };
});

vi.mock('../../../shared/api', () => ({
  memoryApi: {
    getMemories: (...args: unknown[]) => getMemoriesMock(...args),
    getArchivedMemories: (...args: unknown[]) => getArchivedMemoriesMock(...args),
    restoreArchivedMemory: (...args: unknown[]) => restoreArchivedMemoryMock(...args),
    getSessionSummaries: (...args: unknown[]) => getSessionSummariesMock(...args),
    getRecentSummarySessions: (...args: unknown[]) => getRecentSummarySessionsMock(...args),
    getQualityCandidates: (...args: unknown[]) => getQualityCandidatesMock(...args),
  },
  sessionApi: {
    get: () => Promise.reject(new Error('session not found')),
  },
}));

vi.mock('../../../shared/api/agentsApi', () => ({
  agentsApi: {
    list: () => agentsListMock(),
  },
}));

vi.mock('sonner', () => ({
  toast: { info: vi.fn(), success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

import { MemoryBrowser } from '../../../widgets/memory/MemoryBrowser';
import { clearSessionInfoCache } from '../useSessionInfo';

const BREAKDOWN = { episodic: 1, semantic: 1, working: 1, session_summary: 0 };

function renderBrowser(props: Record<string, unknown> = {}) {
  return render(
    <>
      <MemoryBrowser {...props} />
    </>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  clearSessionInfoCache();
  getMemoriesMock.mockResolvedValue({
    items: [
      {
        id: 'm1',
        content: '记忆内容A',
        source: 'episodic',
        scope: 'user',
        created_at_ms: 1700000000000,
        importance: 8,
        access_count: 2,
      },
    ],
    source_breakdown: BREAKDOWN,
    total: 1,
  });
  getSessionSummariesMock.mockResolvedValue({ items: [], source_breakdown: BREAKDOWN, total: 0 });
  getRecentSummarySessionsMock.mockResolvedValue({
    items: [],
    totalSessions: 0,
    totalSummaries: 0,
  });
  getArchivedMemoriesMock.mockResolvedValue({
    items: [],
    total: 0,
    page: 1,
    pageSize: 100,
    offset: 0,
  });
  getQualityCandidatesMock.mockResolvedValue({ items: [], total: 0 });
  restoreArchivedMemoryMock.mockResolvedValue({ restored: true });
  agentsListMock.mockResolvedValue([]);
});

describe('MemoryBrowser 已归档视图（P2）', () => {
  it('点击已归档加载只读归档列表', async () => {
    getArchivedMemoriesMock.mockResolvedValue({
      items: [
        {
          id: 'a1',
          memoryType: 'episodic',
          content: '被归档的记忆',
          importance: 2,
          createdAtMs: 1000,
          archivedAtMs: 2000,
          agentId: null,
        },
      ],
      total: 1,
      page: 1,
      pageSize: 100,
      offset: 0,
    });
    renderBrowser();
    fireEvent.click(screen.getByText('已归档'));
    await waitFor(() =>
      expect(getArchivedMemoriesMock).toHaveBeenCalledWith(
        1,
        100,
        expect.objectContaining({ signal: expect.anything() }),
      ),
    );
    expect(await screen.findByTestId('memory-title-a1')).toBeInTheDocument();
    // 只读语义：归档行无删除入口，归档视图无选择模式入口（semantic 硬删防线）。
    expect(screen.queryByTestId('memory-delete-a1')).toBeNull();
    expect(screen.queryByTestId('memory-select-mode-toggle')).toBeNull();
    // P3: 归档行提供恢复入口（软失效 → active）。
    expect(screen.getByTestId('memory-restore-a1')).toBeInTheDocument();
  }, 20000);

  it('点击恢复调用 restoreArchivedMemory 并刷新归档列表', async () => {
    getArchivedMemoriesMock.mockResolvedValue({
      items: [
        {
          id: 'a1',
          memoryType: 'episodic',
          content: '被归档的记忆',
          importance: 2,
          createdAtMs: 1000,
          archivedAtMs: 2000,
          agentId: null,
        },
      ],
      total: 1,
      page: 1,
      pageSize: 100,
      offset: 0,
    });
    renderBrowser();
    fireEvent.click(screen.getByText('已归档'));
    const restoreBtn = await screen.findByTestId('memory-restore-a1');
    getArchivedMemoriesMock.mockClear();
    getArchivedMemoriesMock.mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      pageSize: 100,
      offset: 0,
    });
    fireEvent.click(restoreBtn);
    await waitFor(() => expect(restoreArchivedMemoryMock).toHaveBeenCalledWith('episodic', 'a1'));
    // 恢复成功后重新拉取归档列表（该行已从归档态移除）。
    await waitFor(() => expect(getArchivedMemoriesMock).toHaveBeenCalled());
  }, 20000);
});
