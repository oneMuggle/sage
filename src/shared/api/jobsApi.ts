import { invoke } from './desktopInvoke';

export type JobStatus =
  | 'pending'
  | 'running'
  | 'stopping'
  | 'completed'
  | 'failed'
  | 'killed'
  | 'lost';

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
  /** v36：距最近一次进度信号的秒数；终态为 null。 */
  progress_age_s?: number | null;
  /** v36：进度式卡死派生标志。 */
  stalled?: boolean;
  /** v36：卡死细分（no_progress / transport_dead）。 */
  stall_reason?: string | null;
  /** v36：终态原因（caller/teardown/timeout/normal/error/restart）。 */
  cause?: string | null;
  /** v36：输出文件字节偏移。 */
  output_offset?: number;
  /** v36：输出是否发生过截断。 */
  output_lossy?: boolean;
}

export const jobsApi = {
  async list(owner?: string): Promise<JobSnapshot[]> {
    const resp = await invoke<{ jobs?: JobSnapshot[] }>('jobs_list', owner ? { owner } : {});
    return Array.isArray(resp?.jobs) ? resp.jobs : [];
  },

  async cancel(jobId: string): Promise<void> {
    await invoke<void>('jobs_cancel', { id: jobId });
  },
};
