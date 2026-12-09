import { invoke } from './desktopInvoke';

export type OffPeakStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';

export interface OffPeakTask {
  task_id: string;
  session_id: string;
  title: string;
  /** 列表端点已截断到 200 字符。 */
  prompt: string;
  status: OffPeakStatus;
  idle_level_required: string;
  /** ISO-8601 */
  created_at: string;
  started_at?: string | null;
  completed_at?: string | null;
  error?: string | null;
  resume_session: boolean;
  retry_count: number;
  max_retries: number;
  next_retry_at?: string | null;
  result_session_id?: string | null;
  /** O9：等待原因（queued/backoff/idle_required/resource）。 */
  wait_reason?: string | null;
  /** O9：全局队列位次（1-based）。 */
  queue_position?: number | null;
  /** O9：最早可运行时间（退避中）。 */
  next_eligible_at?: string | null;
  /** O12：失败分类（permanent = 重试无意义；dead_letter = 重试耗尽）。 */
  failure_kind?: 'permanent' | 'dead_letter' | null;
}

export const offPeakApi = {
  async listAll(params?: { status?: string; limit?: number }): Promise<OffPeakTask[]> {
    const resp = await invoke<{ tasks?: OffPeakTask[] }>('off_peak_list_all', params ?? {});
    return Array.isArray(resp?.tasks) ? resp.tasks : [];
  },

  async cancel(taskId: string): Promise<void> {
    await invoke<void>('off_peak_cancel', { id: taskId });
  },
};
