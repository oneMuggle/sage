import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
}

vi.mock('../../../shared/api/projectApi', async () => {
  const actual = await vi.importActual<typeof import('../../../shared/api/projectApi')>(
    '../../../shared/api/projectApi',
  );
  return {
    ...actual,
    projectApi: {
      ...actual.projectApi,
      listTemplates: vi.fn().mockResolvedValue([]),
    },
  };
});

import { AddProjectDialog } from './AddProjectDialog';

describe('AddProjectDialog', () => {
  it('submits a virtual project with name and type', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(
      <I18nProvider>
        <AddProjectDialog isOpen onClose={vi.fn()} onSubmit={onSubmit} />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('add-project-virtual-toggle'));
    fireEvent.change(screen.getByTestId('add-project-virtual-name'), {
      target: { value: '虚拟研究项目' },
    });
    fireEvent.change(screen.getByTestId('add-project-virtual-type'), {
      target: { value: 'research' },
    });
    fireEvent.click(screen.getByTestId('add-project-confirm'));

    await waitFor(() =>
      expect(onSubmit).toHaveBeenCalledWith({
        path: null,
        name: '虚拟研究项目',
        projectType: 'research',
      }),
    );
  });
});
