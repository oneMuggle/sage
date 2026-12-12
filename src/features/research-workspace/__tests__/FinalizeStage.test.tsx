/**
 * FinalizeStage 测试：空稿件提示、统计信息、Markdown/PDF 导出与 DOCX 禁用。
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { FinalizeStage } from '../stages/FinalizeStage';

describe('FinalizeStage', () => {
  beforeEach(() => {
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-abcdef12-3456',
      draft: '',
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('稿件为空时提示先去写作阶段', () => {
    render(<FinalizeStage />);

    expect(screen.getByText(/稿件为空，请先在「论文写作」阶段撰写内容/)).toBeInTheDocument();
    expect(screen.queryByText(/导出 Markdown/)).toBeNull();
  });

  it('有稿件时展示统计与导出按钮，DOCX 保持禁用', () => {
    useResearchWorkspaceStore.setState({ draft: 'Hello world' });
    render(<FinalizeStage />);

    expect(screen.getByText(/当前稿件 11 字符，约 2 词/)).toBeInTheDocument();
    expect(screen.getByText(/导出 Markdown/)).toBeInTheDocument();
    expect(screen.getByText(/导出 PDF/)).toBeInTheDocument();
    expect(screen.getByText(/导出 DOCX/).closest('button')).toBeDisabled();
  });

  it('点击导出 Markdown 生成并释放下载 blob', () => {
    useResearchWorkspaceStore.setState({ draft: '# 标题\n正文' });
    const createObjectURL = vi.fn(() => 'blob:mock');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    render(<FinalizeStage />);
    fireEvent.click(screen.getByText(/导出 Markdown/));

    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock');
  });

  it('点击导出 PDF 打开打印窗口', () => {
    useResearchWorkspaceStore.setState({ draft: '# 标题' });
    const write = vi.fn();
    const print = vi.fn();
    vi.spyOn(window, 'open').mockReturnValue({
      document: { write, close: vi.fn() },
      focus: vi.fn(),
      print,
    } as unknown as Window);

    render(<FinalizeStage />);
    fireEvent.click(screen.getByText(/导出 PDF/));

    expect(write).toHaveBeenCalledWith(expect.stringContaining('<pre># 标题</pre>'));
    expect(print).toHaveBeenCalled();
  });
});
