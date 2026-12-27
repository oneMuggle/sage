/**
 * Research Pipeline API client.
 *
 * 封装 6 个 IPC 命令对应 backend/research_pipeline/router.py 端点。
 */

import type {
  CitationCheckResult,
  EntrySuggestionView,
  FactCheckResult,
  IntegrityCheckResult,
  PassportBoundaryView,
  PassportExportView,
  PassportResumeView,
  PipelineStateView,
  PlanningOutlineItemView,
  PlanningOutlineView,
  ProcessRecordView,
} from '../../features/research-workspace/types';

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

export interface PipelineArtifactView {
  id: string;
  project_id: string;
  stage: string;
  kind: string;
  path: string | null;
  sha256: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export const researchPipelineApi = {
  async init(projectId: string, startStage?: string): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_init', {
        project_id: projectId,
        start_stage: startStage ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async get(projectId: string): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_get', {
        project_id: projectId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async advance(
    projectId: string,
    options?: { targetStage?: string; decision?: string; integrityPassed?: boolean },
  ): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_advance', {
        project_id: projectId,
        target_stage: options?.targetStage ?? null,
        decision: options?.decision ?? null,
        integrity_passed: options?.integrityPassed ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async reopen(
    projectId: string,
    targetStage: string,
    reason?: string,
  ): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_reopen', {
        project_id: projectId,
        target_stage: targetStage,
        reason: reason ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 向前跳转（换入口继续）：中间非强制阶段自动记为已跳过，强制阶段落点钳制。 */
  async jump(projectId: string, targetStage: string, reason?: string): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_jump', {
        project_id: projectId,
        target_stage: targetStage,
        reason: reason ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 阶段性收尾：任意阶段置 completed（幂等；reopen 可重新激活）。 */
  async complete(projectId: string): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_complete', {
        project_id: projectId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 阶段收尾开关：信任模式（非强制阶段自动确认；连续 4 次后插回显式确认）。 */
  async autoAdvance(projectId: string, enabled: boolean): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_auto_advance', {
        project_id: projectId,
        enabled,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 入口建议：按项目已有素材推荐起始阶段（未初始化也可调用）。 */
  async entrySuggestion(projectId: string): Promise<EntrySuggestionView> {
    try {
      return await invoke<EntrySuggestionView>('research_pipeline_entry_suggestion', {
        project_id: projectId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async reset(projectId: string, startStage?: string): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_reset', {
        project_id: projectId,
        start_stage: startStage ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async confirmCheckpoint(
    projectId: string,
    checkpointId: string,
    options?: { decision?: string; note?: string },
  ): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_confirm_checkpoint', {
        project_id: projectId,
        checkpoint_id: checkpointId,
        decision: options?.decision ?? null,
        note: options?.note ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async skipCheckpoint(
    projectId: string,
    checkpointId: string,
    reason: string,
  ): Promise<PipelineStateView> {
    try {
      return await invoke<PipelineStateView>('research_pipeline_skip_checkpoint', {
        project_id: projectId,
        checkpoint_id: checkpointId,
        reason,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async integrityCheck(
    projectId: string,
    paperContent: string,
    stage?: string,
  ): Promise<IntegrityCheckResult> {
    try {
      return await invoke<IntegrityCheckResult>('research_pipeline_integrity_check', {
        project_id: projectId,
        paper_content: paperContent,
        stage: stage ?? '',
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 记录完整性人工裁定（override）：清除阻塞项需提供非空理由。 */
  async overrideIntegrityCheck(
    projectId: string,
    reportId: string,
    mode: string,
    action: 'fix' | 'override_with_reason' | 'accept_insufficient',
    reason: string,
  ): Promise<IntegrityCheckResult> {
    try {
      return await invoke<IntegrityCheckResult>('research_pipeline_integrity_override', {
        project_id: projectId,
        report_id: reportId,
        mode,
        action,
        reason,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 单环节：7 模式完整性检查（不要求流水线已初始化）。 */
  async standaloneIntegrityCheck(
    paperContent: string,
    options?: { stage?: string; projectId?: string | null; groundWithPassport?: boolean },
  ): Promise<IntegrityCheckResult> {
    try {
      return await invoke<IntegrityCheckResult>('research_pipeline_standalone_integrity_check', {
        paper_content: paperContent,
        stage: options?.stage ?? '',
        project_id: options?.projectId ?? null,
        ground_with_passport: options?.groundWithPassport ?? true,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 单环节：引用检查（确定性，无 LLM）。 */
  async citationCheck(
    draft: string,
    options?: { projectId?: string | null; style?: 'apa' | 'ieee' },
  ): Promise<CitationCheckResult> {
    try {
      return await invoke<CitationCheckResult>('research_pipeline_standalone_citation_check', {
        draft,
        project_id: options?.projectId ?? null,
        style: options?.style ?? 'apa',
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 单环节：事实核查（逐条 claim 对照文献池给出 verdict）。 */
  async standaloneFactCheck(
    draft: string,
    options?: { projectId?: string | null; maxClaims?: number },
  ): Promise<FactCheckResult> {
    try {
      return await invoke<FactCheckResult>('research_pipeline_standalone_fact_check', {
        draft,
        project_id: options?.projectId ?? null,
        max_claims: options?.maxClaims ?? 20,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async recordArtifact(
    projectId: string,
    artifact: {
      stage: string;
      kind: string;
      path?: string;
      sha256?: string;
      metadata?: Record<string, unknown>;
    },
  ): Promise<PipelineArtifactView> {
    try {
      return await invoke<PipelineArtifactView>('research_pipeline_record_artifact', {
        project_id: projectId,
        stage: artifact.stage,
        kind: artifact.kind,
        path: artifact.path ?? null,
        sha256: artifact.sha256 ?? null,
        metadata: artifact.metadata ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async listArtifacts(
    projectId: string,
    stage?: string,
  ): Promise<{ artifacts: PipelineArtifactView[] }> {
    try {
      return await invoke<{ artifacts: PipelineArtifactView[] }>(
        'research_pipeline_list_artifacts',
        {
          project_id: projectId,
          stage: stage ?? null,
        },
      );
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async exportPassport(
    projectId: string,
    options?: { exportDir?: string },
  ): Promise<PassportExportView> {
    try {
      return await invoke<PassportExportView>('research_pipeline_passport_export', {
        project_id: projectId,
        export_dir: options?.exportDir ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async listBoundaries(projectId: string): Promise<{ entries: PassportBoundaryView[] }> {
    try {
      return await invoke<{ entries: PassportBoundaryView[] }>(
        'research_pipeline_passport_boundaries',
        {
          project_id: projectId,
        },
      );
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async resumePassport(
    projectId: string,
    options: { hash?: string; passportPath?: string; force?: boolean; note?: string },
  ): Promise<PassportResumeView> {
    try {
      return await invoke<PassportResumeView>('research_pipeline_passport_resume', {
        project_id: projectId,
        hash: options.hash ?? null,
        passport_path: options.passportPath ?? null,
        force: options.force ?? false,
        note: options.note ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 读取规划阶段章节大纲（持久化；无记录时 items=[]、updated_at=null）。 */
  async getPlanningOutline(projectId: string): Promise<PlanningOutlineView> {
    try {
      return await invoke<PlanningOutlineView>('research_pipeline_get_planning_outline', {
        project_id: projectId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 读取过程记录（确定性：过程日志 + 修订/审稿轨迹 + Markdown；reflection=null）。 */
  async getProcessRecord(projectId: string): Promise<ProcessRecordView> {
    try {
      return await invoke<ProcessRecordView>('research_pipeline_get_process_record', {
        project_id: projectId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 生成过程记录；withReflection=true 时调 LLM 生成 AI 自省摘要。 */
  async generateProcessRecord(
    projectId: string,
    withReflection = true,
  ): Promise<ProcessRecordView> {
    try {
      return await invoke<ProcessRecordView>('research_pipeline_generate_process_record', {
        project_id: projectId,
        with_reflection: withReflection,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 保存规划阶段章节大纲（覆盖写；返回保存后的条目与 updated_at）。 */
  async savePlanningOutline(
    projectId: string,
    items: PlanningOutlineItemView[],
  ): Promise<PlanningOutlineView> {
    try {
      return await invoke<PlanningOutlineView>('research_pipeline_save_planning_outline', {
        project_id: projectId,
        items,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },
};
