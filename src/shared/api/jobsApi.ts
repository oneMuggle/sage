import { invoke } from './desktopInvoke';

export type JobStatus = 'pending' | 'running' | 'completed' | 'failed' | 'killed';

export interface JobSnapshot {
  job_id: string;
  kind: string;
  label: string;
  owner_session_id: string;
  status: JobStatus;
  /** ISO-8601 */
  started_at: string;
  elapsed_ms: number;
  result_summary?: string | null;
}

export const jobsApi = {
  async list(owner?: string): Promise<JobSnapshot[]> {
    const resp = await invoke<{ jobs?: JobSnapshot[] }>(
      'jobs_list',
      owner ? { owner } : {},
    );
    return Array.isArray(resp?.jobs) ? resp.jobs : [];
  },

  async cancel(jobId: string): Promise<void> {
    await invoke<void>('jobs_cancel', { id: jobId });
  },
};
