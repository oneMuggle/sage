/**
 * Research Pipeline API client.
 *
 * 封装 6 个 IPC 命令对应 backend/research_pipeline/router.py 端点。
 */

import type {
  IntegrityCheckResult,
  PassportBoundaryView,
  PassportExportView,
  PassportResumeView,
  PipelineStateView,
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
};
