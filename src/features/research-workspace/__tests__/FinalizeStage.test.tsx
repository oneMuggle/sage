/**
 * FinalizeStage 测试：后端会话导出（引文样式 / Word / Markdown / 打印）
 * + 本地草稿回退 + 未知引用提示。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import {
  downloadBase64File,
  researchWritingApi,
  type WritingExportResult,
  type WritingSessionView,
} from '../../../shared/api/researchWritingApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { FinalizeStage } from '../stages/FinalizeStage';
import type { ProcessRecordView } from '../types';

vi.mock('../../../shared/api/projectApi', () => ({
  projectApi: {
    getLocation: vi.fn(),
  },
}));

vi.mock('../../../shared/api/researchPipelineApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/researchPipelineApi')>();
  return {
    ...actual,
    researchPipelineApi: {
      ...actual.researchPipelineApi,
      getProcessRecord: vi.fn(),
      generateProcessRecord: vi.fn(),
      recordArtifact: vi.fn(),
    },
  };
});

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
      generatePresentation: vi.fn(),
      listAIDisclosureVenues: vi.fn(),
      generateAIDisclosure: vi.fn(),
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

function makeProcessRecord(): ProcessRecordView {
  return {
    project_id: 'project-12345678',
    generated_at: '2026-12-18T00:00:00+00:00',
    pipeline: {
      current_stage: 'finalize',
      status: 'completed',
      revision_round: 1,
      created_at: '2026-12-01T00:00:00+00:00',
      updated_at: '2026-12-18T00:00:00+00:00',
    },
    stages: [],
    timeline: [],
    artifacts: [],
    statistics: {
      stages_visited: 5,
      checkpoints_total: 4,
      checkpoints_confirmed: 2,
      checkpoints_skipped: 1,
      checkpoints_pending: 1,
      rework_checkpoints: 1,
      skips: [],
      revision_round: 1,
      review_reports: 2,
      review_decisions: ['minor', 'accept'],
      integrity_reports: 1,
      artifact_counts: { review_report: 2 },
      artifacts_total: 4,
    },
    reflection: null,
    markdown: '# 论文创建过程记录\n\n（内容）',
  };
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
    mockWriting.listAIDisclosureVenues.mockResolvedValue([]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('稿件为空（无会话无本地稿）时提示先去写作阶段', async () => {
    render(<FinalizeStage />);

    expect(await screen.findByText(/稿件为空，请先在「论文写作」阶段撰写内容/)).toBeInTheDocument();
    expect(screen.queryByText(/导出 Markdown/)).toBeNull();
    // 过程记录不依赖稿件文本：无稿时仍可生成
    expect(screen.getByText('生成过程记录')).toBeInTheDocument();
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

  it('过程记录面板：生成记录、生成 AI 自省摘要并登记产物', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    const baseRecord = makeProcessRecord();
    vi.mocked(researchPipelineApi.getProcessRecord).mockResolvedValue(baseRecord);
    vi.mocked(researchPipelineApi.generateProcessRecord).mockResolvedValue({
      ...baseRecord,
      reflection: {
        behavior_summary: '流程平稳。',
        what_ai_did_well: [],
        what_ai_got_wrong: [],
        suggestions: [],
      },
      markdown: '# 论文创建过程记录\n\n**行为概述**：流程平稳。',
    });
    vi.mocked(researchPipelineApi.recordArtifact).mockResolvedValue({} as never);

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);

    fireEvent.click(screen.getByText('生成过程记录'));
    await waitFor(() =>
      expect(researchPipelineApi.getProcessRecord).toHaveBeenCalledWith('project-12345678'),
    );
    expect(
      await screen.findByText(/已生成 · checkpoint 4 · 审稿报告 2 · 产物 4/),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByText('生成 AI 自省摘要'));
    await waitFor(() =>
      expect(researchPipelineApi.generateProcessRecord).toHaveBeenCalledWith(
        'project-12345678',
        true,
      ),
    );
    expect(await screen.findByText('已含 AI 自省摘要')).toBeInTheDocument();
    expect(researchPipelineApi.recordArtifact).toHaveBeenCalledWith('project-12345678', {
      stage: 'finalize',
      kind: 'process_record',
      metadata: {
        with_reflection: true,
        generated_at: '2026-12-18T00:00:00+00:00',
        stages_visited: 5,
        checkpoints_total: 4,
      },
    });
  });

  it('过程记录加载失败时显示错误且不保留旧记录', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    vi.mocked(researchPipelineApi.getProcessRecord).mockRejectedValue(new Error('未初始化'));
    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);

    fireEvent.click(screen.getByText('生成过程记录'));

    expect(await screen.findByText('未初始化')).toBeInTheDocument();
    expect(screen.queryByText(/已生成 · checkpoint/)).toBeNull();
  });

  it('切换项目后过程记录面板重置（不显示旧项目记录）', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    vi.mocked(researchPipelineApi.getProcessRecord).mockResolvedValue(makeProcessRecord());
    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);

    fireEvent.click(screen.getByText('生成过程记录'));
    expect(await screen.findByText(/已生成 · checkpoint 4/)).toBeInTheDocument();

    act(() => {
      useResearchWorkspaceStore.setState({ activeProjectId: 'project-other' });
    });

    expect(await screen.findByText('生成过程记录')).toBeInTheDocument();
    expect(screen.queryByText(/已生成 · checkpoint 4/)).toBeNull();
  });

  it('生成汇报/海报 PPT：调用 API、下载并登记 presentation 产物', async () => {
    const mime = 'application/vnd.openxmlformats-officedocument.presentationml.presentation';
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    vi.mocked(researchPipelineApi.recordArtifact).mockResolvedValue({} as never);
    mockWriting.generatePresentation.mockResolvedValue({
      filename: '论文标题-slides.pptx',
      mime,
      content_base64: 'UEsDBA==',
      slide_count: 6,
      kind: 'talk',
      title: '汇报标题',
    });

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);

    fireEvent.click(screen.getByText('生成汇报 PPT（.pptx）'));

    await waitFor(() =>
      expect(mockWriting.generatePresentation).toHaveBeenCalledWith('s1', 'talk'),
    );
    expect(mockDownload).toHaveBeenCalledWith('UEsDBA==', '论文标题-slides.pptx', mime);
    expect(researchPipelineApi.recordArtifact).toHaveBeenCalledWith('project-12345678', {
      stage: 'finalize',
      kind: 'presentation',
      metadata: { kind: 'talk', slide_count: 6 },
    });

    mockWriting.generatePresentation.mockResolvedValue({
      filename: '论文标题-poster.pptx',
      mime,
      content_base64: 'UEsDBA==',
      slide_count: 1,
      kind: 'poster',
      title: '海报标题',
    });
    mockDownload.mockClear();
    vi.mocked(researchPipelineApi.recordArtifact).mockClear();
    fireEvent.click(screen.getByText('生成海报 PPT（单页 .pptx）'));
    await waitFor(() =>
      expect(mockWriting.generatePresentation).toHaveBeenCalledWith('s1', 'poster'),
    );
    await waitFor(() =>
      expect(mockDownload).toHaveBeenCalledWith('UEsDBA==', '论文标题-poster.pptx', mime),
    );
    await waitFor(() =>
      expect(researchPipelineApi.recordArtifact).toHaveBeenCalledWith('project-12345678', {
        stage: 'finalize',
        kind: 'presentation',
        metadata: { kind: 'poster', slide_count: 1 },
      }),
    );
  });

  it('生成 PPT 失败时显示错误并恢复按钮', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.generatePresentation.mockRejectedValue(new Error('未配置可用的 LLM 模型'));

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);
    fireEvent.click(screen.getByText('生成汇报 PPT（.pptx）'));

    expect(await screen.findByText('未配置可用的 LLM 模型')).toBeInTheDocument();
    expect(screen.getByText('生成汇报 PPT（.pptx）')).toBeInTheDocument();
  });

  it('AI 使用声明面板：选择 venue 并生成声明', async () => {
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.listAIDisclosureVenues.mockResolvedValue([
      { key: 'generic', name: '通用（未指定期刊）', language: 'en', placement: '' },
      { key: 'nature', name: 'Nature 系刊（Nature Portfolio）', language: 'en', placement: '' },
    ]);
    mockWriting.generateAIDisclosure.mockResolvedValue({
      venue: 'nature',
      venue_name: 'Nature 系刊（Nature Portfolio）',
      language: 'en',
      placement: 'Methods 小节（推荐）或致谢',
      statement: 'AI use disclosure: The authors used Sage for outline generation.',
      uses: [{ key: 'outline', label: 'outline generation' }],
      required_elements: ['工具名称'],
      authorship_rule: 'AI 工具不得列为作者',
      policy_note: '',
      source_url: '',
      access_date: '2026-04-09',
    });

    render(<FinalizeStage />);
    await screen.findByText(/会话稿件/);

    fireEvent.change(await screen.findByLabelText('目标期刊 / 会议'), {
      target: { value: 'nature' },
    });
    fireEvent.click(screen.getByText('生成 AI 使用声明'));

    await waitFor(() =>
      expect(mockWriting.generateAIDisclosure).toHaveBeenCalledWith('s1', 'nature'),
    );
    expect(await screen.findByText(/The authors used Sage/)).toBeInTheDocument();
  });
});
