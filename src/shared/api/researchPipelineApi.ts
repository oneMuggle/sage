/**
 * Research Pipeline API client.
 *
 * 封装 6 个 IPC 命令对应 backend/research_pipeline/router.py 端点。
 */

import type {
  IntegrityCheckResult,
  PipelineStateView,
} from '../../features/research-workspace/types';

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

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
};
