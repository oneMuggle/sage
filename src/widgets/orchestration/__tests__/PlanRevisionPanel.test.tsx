// src/widgets/orchestration/__tests__/PlanRevisionPanel.test.tsx
//
// M3（2026-12-06）：计划修订历史面板 —— 懒加载 / 空态 / 列表 / 错误重试。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/orchRunClient', () => ({
  orchRunClient: { getPlanRevisions: vi.fn() },
}));

import { orchRunClient } from '../../../shared/api/orchRunClient';
import { I18nProvider } from '../../../shared/lib/i18n';
import { PlanRevisionPanel } from '../PlanRevisionPanel';

const getPlanRevisionsMock = orchRunClient.getPlanRevisions as unknown as ReturnType<typeof vi.fn>;

function renderPanel(runId?: string) {
  return render(
    <I18nProvider>
      <PlanRevisionPanel runId={runId} />
    </I18nProvider>,
  );
}

const revisions = [
  {
    revision_id: 'rev-1',
    run_id: 'run-1',
    revision: 1,
    plan: { tasks: [{ task_id: 't1', goal: 'A' }] },
    reason: 'initial',
    created_at: 1760000000000,
  },
  {
    revision_id: 'rev-2',
    run_id: 'run-1',
    revision: 2,
    plan: {
      tasks: [
        { task_id: 't1', goal: 'A' },
        { task_id: 't2', goal: 'B' },
      ],
    },
    reason: 'llm_add:t2',
    created_at: 1760000060000,
  },
];

beforeEach(() => {
  getPlanRevisionsMock.mockReset();
});

describe('PlanRevisionPanel', () => {
  it('renders nothing without a run id and never calls the client', () => {
    const { container } = renderPanel(undefined);
    expect(container.querySelector('[data-testid="plan-revision-panel"]')).toBeNull();
    expect(getPlanRevisionsMock).not.toHaveBeenCalled();
  });

  it('lists revisions and shows the task diff against the previous one', async () => {
    getPlanRevisionsMock.mockResolvedValue({ run_id: 'run-1', revisions });
    renderPanel('run-1');

    const rev2 = await screen.findByTestId('plan-revision-2');
    expect(getPlanRevisionsMock).toHaveBeenCalledWith('run-1');
    expect(rev2.textContent).toContain('llm_add:t2');
    // 首版渲染为「初始快照」而非全量 +（rev1 未必是初始计划）
    expect(
      within(screen.getByTestId('plan-revision-1')).getByTestId('plan-revision-initial'),
    ).toBeTruthy();
    // rev2 相对 rev1 新增 t2
    expect(rev2.textContent).toContain('t2');

    const diff = within(rev2).getByTestId('plan-revision-diff');
    expect(diff.textContent).toContain('t2');
  });

  it('shows the empty state when no revisions exist', async () => {
    getPlanRevisionsMock.mockResolvedValue({ run_id: 'run-1', revisions: [] });
    renderPanel('run-1');

    expect(await screen.findByTestId('plan-revision-empty')).toBeTruthy();
  });

  it('shows an error and retries loading', async () => {
    getPlanRevisionsMock
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce({ run_id: 'run-1', revisions: [] });
    renderPanel('run-1');

    expect(await screen.findByTestId('plan-revision-error')).toBeTruthy();
    fireEvent.click(screen.getByTestId('plan-revision-retry'));

    await waitFor(() => {
      expect(screen.getByTestId('plan-revision-empty')).toBeTruthy();
    });
    expect(getPlanRevisionsMock).toHaveBeenCalledTimes(2);
  });
});
