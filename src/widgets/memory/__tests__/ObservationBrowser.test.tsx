/**
 * 观察层 UI 测试：综合观察列表 / 徽章 / 展开详情（证据 + 演进史）/ 空态静默。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getObservationsMock = vi.fn();
const getObservationDetailMock = vi.fn();

vi.mock('../../../shared/api', () => ({
  memoryApi: {
    getObservations: (...args: unknown[]) => getObservationsMock(...args),
    getObservationDetail: (...args: unknown[]) => getObservationDetailMock(...args),
  },
}));

import { ObservationBrowser } from '../ObservationBrowser';

const OBS = {
  id: 'obs-1',
  content: '用户偏好用 ruff 做代码格式化',
  title: 'ruff 偏好',
  proofCount: 3,
  sourceMemoryIds: ['e1', 's1', 'e2'],
  tags: [],
  createdAtMs: 1000,
  updatedAtMs: 2000,
  lastEvidenceAtMs: 3000,
  stale: true,
};

describe('ObservationBrowser', () => {
  beforeEach(() => {
    getObservationsMock.mockReset();
    getObservationDetailMock.mockReset();
  });

  it('renders nothing while loading and when empty', async () => {
    getObservationsMock.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 });
    const { container } = render(<ObservationBrowser />);
    await waitFor(() => expect(getObservationsMock).toHaveBeenCalled());
    expect(container.firstChild).toBeNull();
  });

  it('renders observations with proof and stale badges', async () => {
    getObservationsMock.mockResolvedValue({
      items: [OBS],
      total: 1,
      page: 1,
      pageSize: 20,
    });
    render(<ObservationBrowser />);
    expect(await screen.findByTestId('observation-browser')).toBeTruthy();
    expect(screen.getByText('用户偏好用 ruff 做代码格式化')).toBeTruthy();
    expect(screen.getByTestId('observation-proof-obs-1').textContent).toContain('证据×3');
    expect(screen.getByTestId('observation-stale-obs-1').textContent).toContain('待整合');
  });

  it('expands to fetch and show sources + history once (cached)', async () => {
    getObservationsMock.mockResolvedValue({
      items: [OBS],
      total: 1,
      page: 1,
      pageSize: 20,
    });
    getObservationDetailMock.mockResolvedValue({
      observation: OBS,
      sources: [
        { id: 'e1', layer: 'episodic', content: '用户偏好用 ruff', title: '偏好', importance: 6 },
        { id: 'gone-1', layer: null, missing: true },
      ],
      history: [{ content: '旧信念文本', replacedAtMs: 1500 }],
    });
    render(<ObservationBrowser />);
    await screen.findByTestId('observation-browser');

    fireEvent.click(screen.getByTestId('observation-toggle-obs-1'));
    await waitFor(() => expect(getObservationDetailMock).toHaveBeenCalledWith('obs-1'));
    expect(await screen.findByTestId('observation-source-e1')).toBeTruthy();
    expect(screen.getByTestId('observation-source-gone-1').textContent).toContain(
      '来源已删除',
    );
    expect(screen.getByTestId('observation-history-obs-1-0').textContent).toContain(
      '旧信念文本',
    );

    // 收起后再展开：详情已缓存，不再重复请求
    fireEvent.click(screen.getByTestId('observation-toggle-obs-1'));
    expect(screen.queryByTestId('observation-detail-obs-1')).toBeNull();
    fireEvent.click(screen.getByTestId('observation-toggle-obs-1'));
    await waitFor(() =>
      expect(screen.getByTestId('observation-detail-obs-1')).toBeTruthy(),
    );
    expect(getObservationDetailMock).toHaveBeenCalledTimes(1);
  });

  it('shows error message when list request fails', async () => {
    getObservationsMock.mockRejectedValue(new Error('后端不可用'));
    render(<ObservationBrowser />);
    expect((await screen.findByTestId('observation-error')).textContent).toContain(
      '后端不可用',
    );
  });
});
