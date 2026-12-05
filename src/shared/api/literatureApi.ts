/**
 * Literature Runs API client.
 *
 * 封装 10 个 IPC 命令，对应 backend/literature/router.py 的
 * /api/v1/literature-runs 端点（文献调研流水线内核的 HTTP 面）。
 */

import { invoke } from './desktopInvoke';
import { handleApiError } from './utils';

export interface LiteratureRunSummary {
  run_id: string;
  topic: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface LiteratureRunStatus {
  run_id: string;
  topic: string;
  site_id: string;
  status: string;
  queries: number;
  papers: number;
  evidence: number;
  claims: number;
  has_outline: boolean;
  has_draft: boolean;
  has_verification: boolean;
  has_claims: boolean;
  has_metadata_verification: boolean;
  has_ledger: boolean;
  has_verification_report: boolean;
  has_rubric_review: boolean;
  recovery: Record<string, unknown>;
}

export type LiteratureStepKind = 'command' | 'llm_step' | 'user_step' | 'terminal';

export interface LiteratureFinding {
  code: string;
  message: string;
  paths: string[];
}

export interface LiteratureStep {
  step_id: string;
  kind: LiteratureStepKind;
  stage: string;
  title: string;
  prompt_path: string | null;
  input_paths: string[];
  output_path: string | null;
  routing_signal: string | null;
  question_spec: Record<string, unknown> | null;
  answer_path: string | null;
  command: Record<string, unknown> | null;
  terminal_state: string | null;
  needs_work: LiteratureFinding[];
  recovery_budget: number;
  recovery_used: number;
}

export interface LiteratureCommandResult {
  stage: string;
  ok: boolean;
  artifacts: string[];
  errors: string[];
  warnings: string[];
  degraded: boolean;
}

export interface LiteratureRecordOutcome {
  ok: boolean;
  code: string;
  findings: LiteratureFinding[];
  published: string[];
  receipt_path: string | null;
}

export interface LiteraturePassportManifest {
  schema_version: string;
  run_id: string;
  topic: string;
  counts: {
    papers: number;
    evidence: number;
    claims: number;
    queries: number;
  };
  paths: { dir?: string; zip?: string };
  files: { path: string; sha256: string; bytes: number }[];
}

export interface LiteratureSite {
  id: string;
  name: string;
}

export const literatureApi = {
  async listSites(): Promise<{ sites: LiteratureSite[] }> {
    try {
      return await invoke('literature_site_list');
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async createRun(
    workspacePath: string,
    topic: string,
    siteId?: string,
  ): Promise<{ run_id: string; topic: string; site_id: string; workspace_path: string }> {
    try {
      return await invoke('literature_run_create', {
        workspace_path: workspacePath,
        topic,
        site_id: siteId ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async listRuns(
    workspacePath: string,
    limit?: number,
  ): Promise<{ runs: LiteratureRunSummary[]; skipped: number }> {
    try {
      return await invoke('literature_run_list', {
        workspace_path: workspacePath,
        limit: limit ?? null,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async getRun(workspacePath: string, runId: string): Promise<LiteratureRunStatus> {
    try {
      return await invoke('literature_run_get', {
        workspace_path: workspacePath,
        run_id: runId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async nextStep(workspacePath: string, runId: string): Promise<LiteratureStep> {
    try {
      return await invoke('literature_run_next', {
        workspace_path: workspacePath,
        run_id: runId,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async confirmScope(
    workspacePath: string,
    runId: string,
    answer: string,
  ): Promise<{ step: LiteratureStep }> {
    try {
      return await invoke('literature_run_scope', {
        workspace_path: workspacePath,
        run_id: runId,
        answer,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async prepare(
    workspacePath: string,
    runId: string,
    stage: string,
  ): Promise<Record<string, unknown>> {
    try {
      return await invoke('literature_run_prepare', {
        workspace_path: workspacePath,
        run_id: runId,
        stage,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async record(
    workspacePath: string,
    runId: string,
    stage: string,
    result: Record<string, unknown>,
  ): Promise<LiteratureRecordOutcome> {
    try {
      return await invoke('literature_run_record', {
        workspace_path: workspacePath,
        run_id: runId,
        stage,
        result,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async runStage(
    workspacePath: string,
    runId: string,
    stage: string,
  ): Promise<LiteratureCommandResult> {
    try {
      return await invoke('literature_run_run', {
        workspace_path: workspacePath,
        run_id: runId,
        stage,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async validate(
    workspacePath: string,
    runId: string,
    stage: string,
  ): Promise<Record<string, unknown>> {
    try {
      return await invoke('literature_run_validate', {
        workspace_path: workspacePath,
        run_id: runId,
        stage,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async exportPassport(
    workspacePath: string,
    runId: string,
    makeZip = true,
  ): Promise<LiteraturePassportManifest> {
    try {
      return await invoke('literature_run_passport', {
        workspace_path: workspacePath,
        run_id: runId,
        make_zip: makeZip,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },
};
