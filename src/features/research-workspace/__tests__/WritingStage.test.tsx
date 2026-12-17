/**
 * WritingStage 测试：能力探测回退 + 后端分节写作关键路径。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import {
  researchWritingApi,
  type WritingSessionView,
} from '../../../shared/api/researchWritingApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import { WritingStage } from '../stages/WritingStage';

vi.mock('../../../shared/api/researchWritingApi', () => ({
  researchWritingApi: {
    listTemplates: vi.fn(),
    listSessions: vi.fn(),
    getSession: vi.fn(),
    createSession: vi.fn(),
    generateOutline: vi.fn(),
    confirmOutline: vi.fn(),
    generateSection: vi.fn(),
    saveSection: vi.fn(),
    confirmSection: vi.fn(),
    assemble: vi.fn(),
    setStyleProfile: vi.fn(),
    clearStyleProfile: vi.fn(),
    generateBilingualAbstract: vi.fn(),
  },
}));

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    get: vi.fn(),
    init: vi.fn(),
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    integrityCheck: vi.fn(),
    recordArtifact: vi.fn(),
    listArtifacts: vi.fn(),
  },
}));

vi.mock('../../../shared/api/projectApi', () => ({
  projectApi: {
    getLocation: vi.fn(),
    listMaterials: vi.fn().mockResolvedValue([]),
    updateMaterial: vi.fn(),
    addMaterial: vi.fn(),
    removeMaterial: vi.fn(),
  },
}));

const mockWriting = vi.mocked(researchWritingApi);
const mockPipeline = vi.mocked(researchPipelineApi);
const mockProject = vi.mocked(projectApi);

function makeSession(overrides: Partial<WritingSessionView> = {}): WritingSessionView {
  return {
    id: 's1',
    workspace_id: 'project-1',
    ideation_session_id: 'i1',
    passport_dir: '/ws/.sage/literature_runs/run-1/export/passport',
    template_id: 'imrad',
    title: 'LLM 幻觉检测综述',
    status: 'writing',
    outline: {
      title: 'LLM 幻觉检测综述',
      sections: [
        {
          id: 'methodology',
          title: '方法',
          summary: '',
          source_keys: ['p1'],
          order: 0,
        },
      ],
      rejected_keys: [],
    },
    sections: [
      {
        section_id: 'methodology',
        position: 0,
        status: 'drafted',
        content: '方法正文 [cite:p1]。',
        word_count: 10,
        verification: { ok: true, unknown_keys: [], min_sources_ok: true },
        quality: null,
        updated_at: '2026-12-05T08:00:00+00:00',
      },
    ],
    draft: '',
    created_at: '2026-12-05T08:00:00+00:00',
    updated_at: '2026-12-05T08:00:00+00:00',
    ...overrides,
  };
}

describe('WritingStage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-1',
      pipelineState: null,
      loading: false,
      error: null,
      draft: '',
    });
    mockProject.getLocation.mockResolvedValue('/ws');
    mockPipeline.listArtifacts.mockResolvedValue({ artifacts: [] });
  });

  it('后端写作能力不可用时回退本地草稿编辑器', async () => {
    mockWriting.listTemplates.mockRejectedValue(new Error('404'));

    render(<WritingStage />);

    expect(await screen.findByText('本地草稿模式（后端分节写作不可用）')).toBeInTheDocument();
    expect(mockProject.getLocation).not.toHaveBeenCalled();
  });

  it('已有写作会话时展示分节与引用核验并可确认', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.confirmSection.mockResolvedValue(makeSession().sections[0]);
    mockWriting.getSession.mockResolvedValue(
      makeSession({
        sections: [
          {
            ...makeSession().sections[0],
            status: 'reviewed',
          },
        ],
      }),
    );

    render(<WritingStage />);

    expect(await screen.findByText('分节写作中')).toBeInTheDocument();
    expect(screen.getByText('方法')).toBeInTheDocument();
    expect(screen.getByText('引用核验通过')).toBeInTheDocument();
    expect(screen.queryByText(/写作质量提示/)).toBeNull();

    fireEvent.click(screen.getByText('确认本节'));

    await waitFor(() =>
      expect(mockWriting.confirmSection).toHaveBeenCalledWith('s1', 'methodology'),
    );
    await waitFor(() => expect(mockWriting.getSession).toHaveBeenCalledWith('s1'));
  });

  it('章节携带写作质量提示时可展开查看且不影响确认', async () => {
    const base = makeSession();
    const withQuality = makeSession({
      sections: [
        {
          ...base.sections[0],
          quality: {
            issues: [
              {
                kind: 'throat_clearing',
                severity: 'advisory',
                paragraph: 0,
                snippet: '值得注意的是，模型会编造事实。',
                suggestion: '删除铺垫语，直接陈述内容',
              },
              {
                kind: 'uncited_strong_claim',
                severity: 'advisory',
                paragraph: 1,
                snippet: '所有模型都会产生幻觉。',
                suggestion: '补充 [cite:key] 证据或弱化措辞',
              },
            ],
            counts: { throat_clearing: 1, uncited_strong_claim: 1 },
            citation_count: 1,
            word_count: 10,
            clean: false,
          },
        },
      ],
    });
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([withQuality]);

    render(<WritingStage />);

    const toggle = await screen.findByText('写作质量提示（2）');
    expect(toggle).toBeInTheDocument();
    // 默认折叠，不渲染条目
    expect(screen.queryByText(/值得注意的是/)).toBeNull();

    fireEvent.click(toggle);

    expect(await screen.findByText(/值得注意的是/)).toBeInTheDocument();
    expect(screen.getByText(/所有模型都会产生幻觉/)).toBeInTheDocument();
    // 纯提示：引用核验通过后确认按钮仍可用
    expect(screen.getByText('确认本节').closest('button')).not.toBeDisabled();
  });

  it('能力可用但无会话时展示创建入口', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([]);

    render(<WritingStage />);

    expect(await screen.findByRole('button', { name: '创建写作会话' })).toBeInTheDocument();
    expect(screen.getByText(/构思阶段 RQ Brief/)).toBeInTheDocument();
    expect(screen.getByText(/文献阶段生成的护照/)).toBeInTheDocument();
  });

  it('头部可打开导入已有稿件对话框', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([]);

    render(<WritingStage />);
    await screen.findByRole('button', { name: '创建写作会话' });

    fireEvent.click(screen.getByText('导入已有稿件'));

    expect(await screen.findByRole('heading', { name: '导入已有稿件' })).toBeInTheDocument();
  });

  it('加载已汇编会话时把后端稿同步到 store.draft', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([
      makeSession({ status: 'assembled', draft: '# 汇编稿\n\n方法正文 [cite:p1]。' }),
    ]);
    useResearchWorkspaceStore.setState({ draft: '' });

    render(<WritingStage />);

    await waitFor(() =>
      expect(useResearchWorkspaceStore.getState().draft).toBe('# 汇编稿\n\n方法正文 [cite:p1]。'),
    );
  });

  it('汇编成稿后把新稿同步到 store.draft', async () => {
    mockWriting.listTemplates.mockResolvedValue([]);
    const reviewed = makeSession({
      status: 'writing',
      sections: [
        {
          ...makeSession().sections[0],
          status: 'reviewed',
        },
      ],
    });
    mockWriting.listSessions.mockResolvedValue([reviewed]);
    mockWriting.assemble.mockResolvedValue(
      makeSession({ status: 'assembled', draft: '# 新汇编稿\n\n方法正文 [cite:p1]。' }),
    );
    useResearchWorkspaceStore.setState({ draft: '' });

    render(<WritingStage />);

    const assembleBtn = await screen.findByText('汇编成稿');
    expect(assembleBtn.closest('button')).not.toBeDisabled();
    fireEvent.click(assembleBtn);

    await waitFor(() =>
      expect(useResearchWorkspaceStore.getState().draft).toBe('# 新汇编稿\n\n方法正文 [cite:p1]。'),
    );
    expect(mockWriting.assemble).toHaveBeenCalledWith('s1');
  });

  it('风格校准：粘贴样本分析并展示画像，可清除', async () => {
    const profile = {
      sample_count: 2,
      sentence_count: 4,
      paragraph_count: 1,
      avg_sentence_words: 8.5,
      sentence_length_std: 1.2,
      avg_sentences_per_paragraph: 4,
      hedging_terms: [{ term: 'may', count: 2 }],
      transition_terms: [{ term: 'however', count: 1 }],
      reporting_verbs: [],
    };
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([makeSession()]);
    mockWriting.setStyleProfile.mockResolvedValue(makeSession({ style_profile: profile }));

    render(<WritingStage />);

    const editor = await screen.findByPlaceholderText(/生成或手动撰写本节正文/);
    fireEvent.change(editor, { target: { value: '未保存的编辑段落' } });

    fireEvent.click(await screen.findByText(/风格校准（可选）/));
    fireEvent.change(screen.getByLabelText('写作样本'), {
      target: { value: 'However, it may vary.\n---\nThe study may fail.' },
    });
    fireEvent.click(screen.getByText('分析写作风格'));

    await waitFor(() =>
      expect(mockWriting.setStyleProfile).toHaveBeenCalledWith('s1', [
        'However, it may vary.',
        'The study may fail.',
      ]),
    );
    expect(await screen.findByText(/已应用 · 2 篇样本/)).toBeInTheDocument();
    expect(screen.getByText(/平均句长 8.5 词/)).toBeInTheDocument();
    // 风格校准不清空章节编辑框中未保存的草稿
    expect((editor as HTMLTextAreaElement).value).toBe('未保存的编辑段落');

    mockWriting.clearStyleProfile.mockResolvedValue(makeSession({ style_profile: null }));
    fireEvent.click(screen.getByText('清除风格校准'));
    await waitFor(() => expect(mockWriting.clearStyleProfile).toHaveBeenCalledWith('s1'));
  });

  it('汇编视图展示材料缺口提示并可生成双语摘要', async () => {
    const abstract = {
      language_pair: 'zh-en',
      zh: { abstract: '中文摘要正文。', keywords: ['检索增强'] },
      en: { abstract: 'English abstract text.', keywords: ['RAG'] },
    };
    const assembled = makeSession({
      status: 'assembled',
      draft: '# 标题\n\n方法 [MATERIAL GAP: 缺少实验参数] 待补。',
      material_gaps: [
        {
          note: '缺少实验参数',
          snippet: '方法 [MATERIAL GAP: 缺少实验参数] 待补。',
          paragraph: 1,
        },
      ],
    });
    mockWriting.listTemplates.mockResolvedValue([]);
    mockWriting.listSessions.mockResolvedValue([assembled]);
    mockWriting.generateBilingualAbstract.mockResolvedValue({
      ...assembled,
      bilingual_abstract: abstract,
    });

    render(<WritingStage />);

    expect(await screen.findByText(/仍有 1 处材料缺口/)).toBeInTheDocument();
    expect(screen.getByText(/【缺少实验参数】/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('生成双语摘要'));

    await waitFor(() => expect(mockWriting.generateBilingualAbstract).toHaveBeenCalledWith('s1'));
    expect(await screen.findByText('中文摘要正文。')).toBeInTheDocument();
    expect(screen.getByText('English abstract text.')).toBeInTheDocument();
    expect(screen.getByText(/关键词：检索增强/)).toBeInTheDocument();
  });
});
