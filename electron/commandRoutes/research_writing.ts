/**
 * Research Writing IPC command routes.
 *
 * 20 个命令对应 backend/research_writing/router.py 的端点
 * （模板 / 会话 / 大纲 / 分节 / 汇编 / 导出 / 导入已有稿件 / 风格校准 / 双语摘要 /
 * 定稿演示文稿 / AI 使用声明）。
 */
import type { CommandRoute } from '../commands';

function sessionPath(a: Record<string, unknown>): string {
  return `/api/v1/research-writing/sessions/${encodeURIComponent(String(a.session_id))}`;
}

function sectionPath(a: Record<string, unknown>): string {
  return `${sessionPath(a)}/sections/${encodeURIComponent(String(a.section_id))}`;
}

export const researchWritingRoutes: Record<string, CommandRoute> = {
  research_writing_list_templates: {
    method: 'GET',
    path: () => '/api/v1/research-writing/templates',
  },
  research_writing_list_sessions: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams({
        workspace_path: String(a.workspace_path ?? ''),
      });
      if (a.limit != null) params.set('limit', String(a.limit));
      return `/api/v1/research-writing/sessions?${params.toString()}`;
    },
  },
  research_writing_get_session: {
    method: 'GET',
    path: (a) => sessionPath(a),
  },
  research_writing_create_session: {
    method: 'POST',
    path: () => '/api/v1/research-writing/sessions',
    body: (a) => ({
      ideation_session_id: a.ideation_session_id,
      passport_dir: a.passport_dir,
      workspace_path: a.workspace_path,
      workspace_id: a.workspace_id ?? null,
      template_id: a.template_id ?? null,
    }),
  },
  research_writing_generate_outline: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/outline`,
    body: (a) => ({ template_id: a.template_id ?? null }),
  },
  research_writing_confirm_outline: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/outline/confirm`,
    body: (a) => ({ title: a.title ?? null }),
  },
  research_writing_generate_section: {
    method: 'POST',
    path: (a) => `${sectionPath(a)}/generate`,
    body: () => ({}),
  },
  research_writing_save_section: {
    method: 'PUT',
    path: (a) => sectionPath(a),
    body: (a) => ({ content: a.content }),
  },
  research_writing_confirm_section: {
    method: 'POST',
    path: (a) => `${sectionPath(a)}/confirm`,
    body: () => ({}),
  },
  research_writing_assemble: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/assemble`,
    body: () => ({}),
  },
  research_writing_export_session: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/export`,
    body: (a) => ({
      style: a.style ?? 'apa',
      format: a.format ?? 'docx',
    }),
  },
  research_writing_import_draft: {
    method: 'POST',
    path: () => '/api/v1/research-writing/sessions/import',
    body: (a) => ({
      workspace_path: a.workspace_path,
      workspace_id: a.workspace_id ?? null,
      title: a.title ?? null,
      draft: a.draft,
      passport_dir: a.passport_dir ?? null,
    }),
  },
  research_writing_standalone_outline: {
    method: 'POST',
    path: () => '/api/v1/research-writing/standalone/outline',
    body: (a) => ({
      research_question: a.research_question,
      template_id: a.template_id ?? null,
      project_id: a.project_id ?? null,
    }),
  },
  research_writing_set_style_profile: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/style-profile`,
    body: (a) => ({ samples: a.samples ?? [] }),
  },
  research_writing_clear_style_profile: {
    method: 'DELETE',
    path: (a) => `${sessionPath(a)}/style-profile`,
  },
  research_writing_bilingual_abstract: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/bilingual-abstract`,
    body: (a) => ({ language_pair: a.language_pair ?? 'zh-en' }),
  },
  research_writing_standalone_bilingual_abstract: {
    method: 'POST',
    path: () => '/api/v1/research-writing/standalone/bilingual-abstract',
    body: (a) => ({
      draft: a.draft,
      language_pair: a.language_pair ?? 'zh-en',
    }),
  },
  research_writing_generate_presentation: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/presentation`,
    body: (a) => ({ kind: a.kind ?? 'talk' }),
  },
  research_writing_ai_disclosure_venues: {
    method: 'GET',
    path: () => '/api/v1/research-writing/ai-disclosure/venues',
  },
  research_writing_generate_ai_disclosure: {
    method: 'POST',
    path: (a) => `${sessionPath(a)}/ai-disclosure`,
    body: (a) => {
      const payload: Record<string, unknown> = { venue: a.venue ?? 'generic' };
      if (a.tool_name != null) payload.tool_name = a.tool_name;
      return payload;
    },
  },
};
