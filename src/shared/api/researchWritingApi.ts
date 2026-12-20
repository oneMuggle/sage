/**
 * Research Writing API client.
 *
 * 封装 9 个 IPC 命令，对应 backend/research_writing/router.py 的
 * /api/v1/research-writing 端点（模板 / 会话 / 大纲 / 分节 / 汇编）。
 */

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

export interface WritingSectionTemplateView {
  id: string;
  title: string;
  order: number;
  guidance: string;
  target_words: { min: number; max: number };
  requires_citations: boolean;
  min_sources: number;
}

export interface WritingTemplateView {
  id: string;
  name: string;
  description: string;
  sections: WritingSectionTemplateView[];
}

export interface WritingQualityIssueView {
  kind: string;
  severity: string;
  paragraph: number;
  snippet: string;
  suggestion: string;
}

export interface WritingQualityView {
  issues: WritingQualityIssueView[];
  counts: Record<string, number>;
  citation_count: number;
  word_count: number;
  clean: boolean;
}

export interface WritingSectionStateView {
  section_id: string;
  position: number;
  status: string;
  content: string;
  word_count: number;
  verification: Record<string, unknown> | null;
  quality: WritingQualityView | null;
  updated_at: string;
}

export interface WritingOutlineSectionView {
  id: string;
  title: string;
  summary: string;
  source_keys: string[];
  order: number;
}

export interface WritingOutlineView {
  title: string;
  sections: WritingOutlineSectionView[];
  rejected_keys: string[];
}

export interface WritingSessionView {
  id: string;
  workspace_id: string | null;
  ideation_session_id: string | null;
  passport_dir: string | null;
  template_id: string | null;
  title: string;
  status: string;
  outline: WritingOutlineView | null;
  sections: WritingSectionStateView[];
  draft: string;
  /** 风格校准画像（确定性统计；null/缺省 = 未校准）。 */
  style_profile?: WritingStyleProfileView | null;
  /** 双语摘要（独立撰写中英文两版 + 关键词；null/缺省 = 未生成）。 */
  bilingual_abstract?: BilingualAbstractView | null;
  /** 汇编稿 / 导入稿中残留的 [MATERIAL GAP] 材料缺口（读时派生）。 */
  material_gaps?: WritingMaterialGapView[];
  created_at: string;
  updated_at: string;
}

export interface StyleTermCountView {
  term: string;
  count: number;
}

export interface WritingStyleProfileView {
  sample_count: number;
  sentence_count: number;
  paragraph_count: number;
  avg_sentence_words: number;
  sentence_length_std: number;
  avg_sentences_per_paragraph: number;
  hedging_terms: StyleTermCountView[];
  transition_terms: StyleTermCountView[];
  reporting_verbs: StyleTermCountView[];
}

export interface BilingualAbstractVersionView {
  abstract: string;
  keywords: string[];
}

export interface BilingualAbstractView {
  language_pair: string;
  zh: BilingualAbstractVersionView;
  en: BilingualAbstractVersionView;
}

export interface WritingMaterialGapView {
  note: string;
  snippet: string;
  paragraph: number;
}

export type CitationStyle = 'apa' | 'ieee';
export type ExportFormat = 'docx' | 'markdown';

export interface WritingExportResult {
  filename: string;
  mime: string;
  content_base64: string;
  style: CitationStyle;
  format: ExportFormat;
  reference_count: number;
  unknown_keys: string[];
}

/** 定稿演示文稿生成结果（POST /research-writing/sessions/{id}/presentation）。 */
export interface WritingPresentationResult {
  filename: string;
  mime: string;
  content_base64: string;
  slide_count: number;
  kind: 'talk' | 'poster';
  title: string;
}

/** 单环节大纲生成结果（POST /research-writing/standalone/outline）。 */
export interface StandaloneOutlineResult {
  title: string;
  template_id: string;
  paper_count: number;
  sections: WritingOutlineSectionView[];
  rejected_keys: string[];
}

/** AI 使用声明 venue 选项（GET /research-writing/ai-disclosure/venues）。 */
export interface AIDisclosureVenue {
  key: string;
  name: string;
  language: string;
  placement: string;
}

export interface AIDisclosureUse {
  key: string;
  label: string;
}

/** 定稿 AI 使用声明渲染结果（POST /research-writing/sessions/{id}/ai-disclosure）。 */
export interface AIDisclosureResult {
  venue: string;
  venue_name: string;
  language: string;
  placement: string;
  statement: string;
  uses: AIDisclosureUse[];
  required_elements: string[];
  authorship_rule: string;
  policy_note: string;
  source_url: string;
  access_date: string;
}

export const researchWritingApi = {
  async listTemplates(): Promise<WritingTemplateView[]> {
    try {
      return await invoke('research_writing_list_templates');
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async listSessions(workspacePath: string, limit = 50): Promise<WritingSessionView[]> {
    try {
      return await invoke('research_writing_list_sessions', {
        workspace_path: workspacePath,
        limit,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async getSession(sessionId: string): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_get_session', { session_id: sessionId });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async createSession(payload: {
    ideationSessionId: string;
    passportDir: string;
    workspacePath: string;
    workspaceId?: string;
    templateId?: string;
  }): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_create_session', {
        ideation_session_id: payload.ideationSessionId,
        passport_dir: payload.passportDir,
        workspace_path: payload.workspacePath,
        workspace_id: payload.workspaceId ?? null,
        template_id: payload.templateId ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async generateOutline(sessionId: string, templateId?: string): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_generate_outline', {
        session_id: sessionId,
        template_id: templateId ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async confirmOutline(sessionId: string, title?: string): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_confirm_outline', {
        session_id: sessionId,
        title: title ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async generateSection(sessionId: string, sectionId: string): Promise<WritingSectionStateView> {
    try {
      return await invoke('research_writing_generate_section', {
        session_id: sessionId,
        section_id: sectionId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async saveSection(
    sessionId: string,
    sectionId: string,
    content: string,
  ): Promise<WritingSectionStateView> {
    try {
      return await invoke('research_writing_save_section', {
        session_id: sessionId,
        section_id: sectionId,
        content,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async confirmSection(sessionId: string, sectionId: string): Promise<WritingSectionStateView> {
    try {
      return await invoke('research_writing_confirm_section', {
        session_id: sessionId,
        section_id: sectionId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async assemble(sessionId: string): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_assemble', { session_id: sessionId });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async exportSession(
    sessionId: string,
    options: { style?: CitationStyle; format?: ExportFormat } = {},
  ): Promise<WritingExportResult> {
    try {
      return await invoke('research_writing_export_session', {
        session_id: sessionId,
        style: options.style ?? 'apa',
        format: options.format ?? 'docx',
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async importDraft(payload: {
    workspacePath: string;
    workspaceId?: string;
    title?: string;
    draft: string;
    passportDir?: string;
  }): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_import_draft', {
        workspace_path: payload.workspacePath,
        workspace_id: payload.workspaceId ?? null,
        title: payload.title ?? null,
        draft: payload.draft,
        passport_dir: payload.passportDir ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 单环节大纲：不依赖 ideation 会话 / 写作会话；可选项目文献池。 */
  async standaloneOutline(payload: {
    researchQuestion: string;
    templateId?: string | null;
    projectId?: string | null;
  }): Promise<StandaloneOutlineResult> {
    try {
      return await invoke<StandaloneOutlineResult>('research_writing_standalone_outline', {
        research_question: payload.researchQuestion,
        template_id: payload.templateId ?? null,
        project_id: payload.projectId ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 风格校准：从历史稿件样本提取确定性风格画像并存到会话。 */
  async setStyleProfile(sessionId: string, samples: string[]): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_set_style_profile', {
        session_id: sessionId,
        samples,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 清除会话上的风格校准画像。 */
  async clearStyleProfile(sessionId: string): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_clear_style_profile', {
        session_id: sessionId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 从已汇编草稿生成双语摘要（独立撰写中英文两版 + 关键词）。 */
  async generateBilingualAbstract(
    sessionId: string,
    languagePair = 'zh-en',
  ): Promise<WritingSessionView> {
    try {
      return await invoke('research_writing_bilingual_abstract', {
        session_id: sessionId,
        language_pair: languagePair,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 单环节双语摘要：粘贴稿件直接生成（不落库）。 */
  async standaloneBilingualAbstract(payload: {
    draft: string;
    languagePair?: string;
  }): Promise<BilingualAbstractView> {
    try {
      return await invoke<BilingualAbstractView>('research_writing_standalone_bilingual_abstract', {
        draft: payload.draft,
        language_pair: payload.languagePair ?? 'zh-en',
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 从已汇编稿件生成演示文稿（talk 汇报 PPT / poster 海报 PPT，base64 信封）。 */
  async generatePresentation(
    sessionId: string,
    kind: 'talk' | 'poster' = 'talk',
  ): Promise<WritingPresentationResult> {
    try {
      return await invoke<WritingPresentationResult>('research_writing_generate_presentation', {
        session_id: sessionId,
        kind,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 列出 AI 使用声明的 venue 披露政策（常用清单）。 */
  async listAIDisclosureVenues(): Promise<AIDisclosureVenue[]> {
    try {
      return await invoke<AIDisclosureVenue[]>('research_writing_ai_disclosure_venues');
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 按 venue 政策生成 AI 使用声明草稿（确定性，不调 LLM）。 */
  async generateAIDisclosure(
    sessionId: string,
    venue = 'generic',
    toolName?: string,
  ): Promise<AIDisclosureResult> {
    try {
      const payload: Record<string, unknown> = { session_id: sessionId, venue };
      if (toolName?.trim()) {
        payload.tool_name = toolName.trim();
      }
      return await invoke<AIDisclosureResult>('research_writing_generate_ai_disclosure', payload);
    } catch (error) {
      throw handleApiError(error);
    }
  },
};

function base64ToArrayBuffer(base64: string): ArrayBuffer {
  const binary = atob(base64);
  const buffer = new ArrayBuffer(binary.length);
  const bytes = new Uint8Array(buffer);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return buffer;
}

/** 把后端返回的 base64 信封内容作为文件下载（Electron / 浏览器回退模式通用）。 */
export function downloadBase64File(base64: string, filename: string, mime: string): void {
  const blob = new Blob([base64ToArrayBuffer(base64)], { type: mime });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}
