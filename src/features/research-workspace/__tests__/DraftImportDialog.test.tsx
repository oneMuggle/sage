/**
 * DraftImportDialog 测试：后端持久化导入 / 本地回退 / 失败保持对话框。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi } from '../../../shared/api/projectApi';
import {
  researchWritingApi,
  type WritingSessionView,
} from '../../../shared/api/researchWritingApi';
import { DraftImportDialog } from '../components/DraftImportDialog';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

vi.mock('../../../shared/api/projectApi', () => ({
  projectApi: {
    getLocation: vi.fn(),
  },
}));

vi.mock('../../../shared/api/researchWritingApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/researchWritingApi')>();
  return {
    ...actual,
    researchWritingApi: {
      ...actual.researchWritingApi,
      listTemplates: vi.fn(),
      importDraft: vi.fn(),
    },
  };
});

const mockProject = vi.mocked(projectApi);
const mockWriting = vi.mocked(researchWritingApi);

function makeSession(overrides: Partial<WritingSessionView> = {}): WritingSessionView {
  return {
    id: 's-imported',
    workspace_id: 'p1',
    ideation_session_id: null,
    passport_dir: null,
    template_id: null,
    title: '我的稿件',
    status: 'assembled',
    outline: null,
    sections: [],
    draft: '# 我的稿件\n\n正文 [cite:p1]。',
    created_at: '2026-12-15T00:00:00+00:00',
    updated_at: '2026-12-15T00:00:00+00:00',
    ...overrides,
  };
}

describe('DraftImportDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1', draft: '' });
  });

  it('后端可用：创建已汇编会话并写入当前稿', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockProject.getLocation.mockResolvedValue('/ws');
    mockWriting.importDraft.mockResolvedValue(makeSession());
    const onClose = vi.fn();
    const onImported = vi.fn();

    render(<DraftImportDialog open onClose={onClose} onImported={onImported} />);
    fireEvent.change(screen.getByPlaceholderText(/粘贴 Markdown/), {
      target: { value: '# 我的稿件\n\n正文 [cite:p1]。' },
    });
    fireEvent.change(screen.getByPlaceholderText(/稿件标题/), {
      target: { value: ' 标题A ' },
    });
    fireEvent.click(screen.getByText('导入稿件'));

    await waitFor(() =>
      expect(mockWriting.importDraft).toHaveBeenCalledWith({
        workspacePath: '/ws',
        workspaceId: 'p1',
        title: '标题A',
        draft: '# 我的稿件\n\n正文 [cite:p1]。',
      }),
    );
    expect(useResearchWorkspaceStore.getState().draft).toBe('# 我的稿件\n\n正文 [cite:p1]。');
    expect(onImported).toHaveBeenCalledWith(true);
    expect(onClose).toHaveBeenCalled();
  });

  it('后端不可用：本地回退只写入 store.draft', async () => {
    mockWriting.listTemplates.mockRejectedValue(new Error('404'));
    const onClose = vi.fn();
    const onImported = vi.fn();

    render(<DraftImportDialog open onClose={onClose} onImported={onImported} />);
    fireEvent.change(screen.getByPlaceholderText(/粘贴 Markdown/), {
      target: { value: '本地稿件正文' },
    });
    fireEvent.click(screen.getByText('导入稿件'));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(mockWriting.importDraft).not.toHaveBeenCalled();
    expect(useResearchWorkspaceStore.getState().draft).toBe('本地稿件正文');
    expect(onImported).toHaveBeenCalledWith(false);
  });

  it('导入失败时在对话框内报错且不关闭', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockProject.getLocation.mockResolvedValue('/ws');
    mockWriting.importDraft.mockRejectedValue(new Error('保存失败'));
    const onClose = vi.fn();

    render(<DraftImportDialog open onClose={onClose} />);
    fireEvent.change(screen.getByPlaceholderText(/粘贴 Markdown/), {
      target: { value: '稿件正文' },
    });
    fireEvent.click(screen.getByText('导入稿件'));

    expect(await screen.findByText('保存失败')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    expect(useResearchWorkspaceStore.getState().draft).toBe('');
  });

  it('空内容时导入按钮禁用', () => {
    render(<DraftImportDialog open onClose={vi.fn()} />);

    expect(screen.getByText('导入稿件').closest('button')).toBeDisabled();
  });
});
