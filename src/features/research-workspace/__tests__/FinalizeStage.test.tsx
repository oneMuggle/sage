/**
 * FinalizeStage 测试：后端会话导出（引文样式 / Word / Markdown / 打印）
 * + 本地草稿回退 + 未知引用提示。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi } from '../../../shared/api/projectApi';
import {
  downloadBase64File,
  researchWritingApi,
  type WritingExportResult,
  type WritingSessionView,
} from '../../../shared/api/researchWritingApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { FinalizeStage } from '../stages/FinalizeStage';

vi.mock('../../../shared/api/projectApi', () => ({
  projectApi: {
    getLocation: vi.fn(),
  },
}));

vi.mock('../../../shared/api/researchWritingApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/researchWritingApi')>();
  return {
    ...actual,
    downloadBase64File: vi.fn(),
    researchWritingApi: {
      ...actual.researchWritingApi,
      listSessions: vi.fn(),
      exportSession: vi.fn(),
      generateBilingualAbstract: vi.fn(),
    },
  };
});

const mockProject = vi.mocked(projectApi);
const mockWriting = vi.mocked(researchWritingApi);
const mockDownload = vi.mocked(downloadBase64File);

function makeSession(overrides: Partial<WritingSessionView> = {}): WritingSessionView {
  return {
    id: 's1',
    workspace_id: 'project-12345678',
    ideation_session_id: 'i1',
    passport_dir: '/ws/.sage/passport',
    template_id: 'imrad',
    title: '论文标题',
    status: 'assembled',
    outline: null,
    sections: [],
    draft: '# 标题\n\n正文 [cite:p1]。',
    created_at: '2026-12-05T08:00:00+00:00',
    updated_at: '2026-12-05T08:00:00+00:00',
    ...overrides,
  };
}

function makeExport(overrides: Partial<WritingExportResult> = {}): WritingExportResult {
  return {
    filename: '论文标题.docx',
    mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    content_base64: 'UEsDBA==',
    style: 'apa',
    format: 'docx',
    reference_count: 1,
    unknown_keys: [],
    ...overrides,
  };
}

function toBase64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  return btoa(Array.from(bytes, (byte) => String.fromCharCode(byte)).join(''));
}

describe('FinalizeStage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-12345678',
      draft: '',
    });
    mockProject.getLocation.mockResolvedValue('/ws');
    mockWriting.listSessions.mockResolvedValue([]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('稿件为空（无会话无本地稿）时提示先去写作阶段', async () => {
    render(<FinalizeStage />);

    expect(await screen.findByText(/稿件为空，请先在「论文写作」阶段撰写内容/)).toBeInTheDocument();
    expect(screen.queryByText(/导出 Markdown/)).toBeNull();
  });

  it('后端会话：默认按 APA 导出 Word 并触发下载', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.exportSession.mockResolvedValue(makeExport());

    render(<FinalizeStage />);

    expect(await screen.findByText(/会话稿件 19 字符/)).toBeInTheDocument();
    expect(screen.getByText('APA（作者-年份）')).toBeInTheDocument();
    expect(screen.getByText('IEEE（数字编号）')).toBeInTheDocument();

    fireEvent.click(screen.getByText('导出 Word（.docx，含参考文献）'));

    await waitFor(() =>
      expect(mockWriting.exportSession).toHaveBeenCalledWith('s1', {
        style: 'apa',
        format: 'docx',
      }),
    );
    expect(mockDownload).toHaveBeenCalledWith(
      'UEsDBA==',
      '论文标题.docx',
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    );
  });

  it('切换 IEEE 后导出 Markdown 使用所选样式', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.exportSession.mockResolvedValue(
      makeExport({
        filename: '论文标题.md',
        mime: 'text/markdown;charset=utf-8',
        style: 'ieee',
        format: 'markdown',
      }),
    );

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);

    fireEvent.click(screen.getByText('IEEE（数字编号）'));
    fireEvent.click(screen.getByText('导出 Markdown（含参考文献）'));

    await waitFor(() =>
      expect(mockWriting.exportSession).toHaveBeenCalledWith('s1', {
        style: 'ieee',
        format: 'markdown',
      }),
    );
    expect(mockDownload).toHaveBeenCalledWith(
      'UEsDBA==',
      '论文标题.md',
      'text/markdown;charset=utf-8',
    );
  });

  it('导出响应含未知引用 key 时显示提示', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.exportSession.mockResolvedValue(makeExport({ unknown_keys: ['ghost', 'phantom'] }));

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);
    fireEvent.click(screen.getByText('导出 Word（.docx，含参考文献）'));

    expect(await screen.findByText(/不在文献池中/)).toHaveTextContent('ghost, phantom');
  });

  it('导出失败时显示错误信息', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.exportSession.mockRejectedValue(new Error('后端导出失败'));

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);
    fireEvent.click(screen.getByText('导出 Word（.docx，含参考文献）'));

    expect(await screen.findByText('后端导出失败')).toBeInTheDocument();
  });

  it('导出 PDF：后端模式先取格式化 Markdown 再打印', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    const formatted = '# 标题\n\n正文 (Zhang, 2020)。\n\n## References\n\nAlice Zhang (2020).';
    mockWriting.exportSession.mockResolvedValue(
      makeExport({
        style: 'apa',
        format: 'markdown',
        content_base64: toBase64(formatted),
      }),
    );
    const write = vi.fn();
    const print = vi.fn();
    vi.spyOn(window, 'open').mockReturnValue({
      document: { write, close: vi.fn() },
      focus: vi.fn(),
      print,
    } as unknown as Window);

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);
    fireEvent.click(screen.getByText('导出 PDF（系统打印对话框）'));

    await waitFor(() =>
      expect(mockWriting.exportSession).toHaveBeenCalledWith('s1', {
        style: 'apa',
        format: 'markdown',
      }),
    );
    await waitFor(() =>
      expect(write).toHaveBeenCalledWith(expect.stringContaining('正文 (Zhang, 2020)。')),
    );
    expect(print).toHaveBeenCalled();
  });

  it('本地草稿模式：无后端会话时保留 Markdown 下载与打印，DOCX 不可用', async () => {
    mockWriting.listSessions.mockResolvedValue([]);
    useResearchWorkspaceStore.setState({ draft: 'Hello world' });
    const createObjectURL = vi.fn(() => 'blob:mock');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    render(<FinalizeStage />);

    expect(await screen.findByText(/本地草稿模式/)).toBeInTheDocument();
    expect(screen.getByText(/当前稿件 11 字符，约 2 词/)).toBeInTheDocument();
    expect(screen.queryByText(/导出 Word/)).toBeNull();

    fireEvent.click(screen.getByText('导出 Markdown（.md）'));
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock');

    const write = vi.fn();
    const print = vi.fn();
    vi.spyOn(window, 'open').mockReturnValue({
      document: { write, close: vi.fn() },
      focus: vi.fn(),
      print,
    } as unknown as Window);
    fireEvent.click(screen.getByText('导出 PDF（系统打印对话框）'));
    expect(write).toHaveBeenCalledWith(expect.stringContaining('<pre>Hello world</pre>'));
    expect(print).toHaveBeenCalled();
  });

  it('材料缺口提示与双语摘要：展示缺口并可生成摘要', async () => {
    const session = makeSession({
      draft: '# 标题\n\n方法 [MATERIAL GAP: 缺少实验参数] 待补。',
      material_gaps: [
        {
          note: '缺少实验参数',
          snippet: '方法 [MATERIAL GAP: 缺少实验参数] 待补。',
          paragraph: 1,
        },
      ],
    });
    mockWriting.listSessions.mockResolvedValue([session]);
    mockWriting.generateBilingualAbstract.mockResolvedValue({
      ...session,
      bilingual_abstract: {
        language_pair: 'zh-en',
        zh: { abstract: '中文摘要正文。', keywords: ['检索增强'] },
        en: { abstract: 'English abstract text.', keywords: ['RAG'] },
      },
    });

    render(<FinalizeStage />);

    expect(await screen.findByText(/仍有 1 处材料缺口/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('生成双语摘要'));

    await waitFor(() => expect(mockWriting.generateBilingualAbstract).toHaveBeenCalledWith('s1'));
    expect(await screen.findByText('中文摘要正文。')).toBeInTheDocument();
    expect(screen.getByText('English abstract text.')).toBeInTheDocument();
  });
});
