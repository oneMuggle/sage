/**
 * Research pipeline IPC command routes.
 *
 * 四个命令对应 backend/research_pipeline/router.py 的四个端点：
 * - init: 初始化项目流水线
 * - get: 获取项目流水线状态
 * - advance: 推进到下一阶段
 * - integrity_check: 运行完整性门禁
 */
import type { CommandRoute } from '../commands';

export const researchPipelineRoutes: Record<string, CommandRoute> = {
  research_pipeline_init: {
    method: 'POST',
    path: () => '/api/v1/research-pipeline/init',
  },
  research_pipeline_get: {
    method: 'GET',
    path: (args) => `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}`,
  },
  research_pipeline_advance: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/advance`,
    // project_id 走 path，不进 body（后端 AdvanceRequest 无此字段）
    body: (args) => ({
      target_stage: args.target_stage,
      decision: args.decision,
      integrity_passed: args.integrity_passed,
    }),
  },
  research_pipeline_confirm_checkpoint: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/checkpoints/${encodeURIComponent(
        String(args.checkpoint_id),
      )}/confirm`,
    body: (args) => ({
      decision: args.decision,
      note: args.note,
    }),
  },
  research_pipeline_skip_checkpoint: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/checkpoints/${encodeURIComponent(
        String(args.checkpoint_id),
      )}/skip`,
    body: (args) => ({
      reason: args.reason,
    }),
  },
  research_pipeline_integrity_check: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/integrity-check`,
    body: (args) => ({
      paper_content: args.paper_content,
      stage: args.stage,
    }),
  },
  research_pipeline_integrity_override: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/integrity-check/override`,
    body: (args) => ({
      report_id: args.report_id,
      mode: args.mode,
      action: args.action,
      reason: args.reason ?? '',
    }),
  },
  research_pipeline_record_artifact: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/artifacts`,
    body: (args) => ({
      stage: args.stage,
      kind: args.kind,
      path: args.path,
      sha256: args.sha256,
      metadata: args.metadata,
    }),
  },
  research_pipeline_list_artifacts: {
    method: 'GET',
    path: (args) => {
      const base = `/api/v1/research-pipeline/${encodeURIComponent(
        String(args.project_id),
      )}/artifacts`;
      if (args.stage == null) return base;
      return `${base}?stage=${encodeURIComponent(String(args.stage))}`;
    },
  },
  research_pipeline_passport_export: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/passport/export`,
    body: (args) => ({
      export_dir: args.export_dir,
    }),
  },
  research_pipeline_passport_boundaries: {
    method: 'GET',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(
        String(args.project_id),
      )}/passport/boundaries`,
  },
  research_pipeline_passport_resume: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/passport/resume`,
    body: (args) => ({
      hash: args.hash,
      passport_path: args.passport_path,
      force: args.force,
      note: args.note,
    }),
  },
  research_pipeline_reopen: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/reopen`,
    body: (args) => ({
      target_stage: args.target_stage,
      reason: args.reason ?? null,
    }),
  },
  research_pipeline_jump: {
    method: 'POST',
    path: (args) => `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/jump`,
    body: (args) => ({
      target_stage: args.target_stage,
      reason: args.reason ?? null,
    }),
  },
  research_pipeline_complete: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/complete`,
  },
  research_pipeline_entry_suggestion: {
    method: 'GET',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/entry-suggestion`,
  },
  research_pipeline_auto_advance: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/auto-advance`,
    body: (args) => ({
      enabled: args.enabled,
    }),
  },
  research_pipeline_reset: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/reset`,
    body: (args) => ({
      start_stage: args.start_stage ?? null,
    }),
  },
  research_pipeline_standalone_integrity_check: {
    method: 'POST',
    path: () => '/api/v1/research-pipeline/standalone/integrity-check',
    body: (args) => ({
      paper_content: args.paper_content,
      stage: args.stage ?? '',
      project_id: args.project_id ?? null,
      ground_with_passport: args.ground_with_passport ?? true,
    }),
  },
  research_pipeline_standalone_citation_check: {
    method: 'POST',
    path: () => '/api/v1/research-pipeline/standalone/citation-check',
    body: (args) => ({
      draft: args.draft,
      project_id: args.project_id ?? null,
      style: args.style ?? 'apa',
    }),
  },
  research_pipeline_standalone_fact_check: {
    method: 'POST',
    path: () => '/api/v1/research-pipeline/standalone/fact-check',
    body: (args) => ({
      draft: args.draft,
      project_id: args.project_id ?? null,
      max_claims: args.max_claims ?? 20,
    }),
  },
  research_pipeline_get_planning_outline: {
    method: 'GET',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/planning-outline`,
  },
  research_pipeline_save_planning_outline: {
    method: 'PUT',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/planning-outline`,
    // 不默认 []：缺失 items 时让后端 422，避免静默清空已保存大纲
    body: (args) => ({
      items: args.items,
    }),
  },
  research_pipeline_get_process_record: {
    method: 'GET',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/process-record`,
  },
  research_pipeline_generate_process_record: {
    method: 'POST',
    path: (args) =>
      `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/process-record`,
    body: (args) => ({
      with_reflection: args.with_reflection ?? true,
    }),
  },
};
