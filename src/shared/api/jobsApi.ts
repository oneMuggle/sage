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

/** 批次 2E: /jobs/{id}/output 响应（行数组 + 字节游标）。 */
export interface JobOutputChunk {
  job_id?: string;
  status: JobStatus;
  lines: string[];
  next_offset: number;
  lossy?: boolean;
  /** 不传 offset 的内存环尾部模式恒为 true；offset 模式表示已追上文件末尾。 */
  eof: boolean;
}

export interface JobOutputOptions {
  /** 不传 offset 时返回内存环尾部的最新行数（1-200）。 */
  lines?: number;
  /** 按字节偏移增量读取输出文件。 */
  offset?: number;
  /** 单次读取的最大字节数（后端上限 1MB）。 */
  maxBytes?: number;
}

/** 批次 3C-J11: /jobs 列表过滤选项。 */
export interface JobListOptions {
  /** 仅返回进度式卡死（stalled）的作业。 */
  stalled?: boolean;
}

export const jobsApi = {
  async list(owner?: string, opts: JobListOptions = {}): Promise<JobSnapshot[]> {
    const args: Record<string, unknown> = {};
    if (owner) args.owner = owner;
    if (opts.stalled === true) args.stalled = true;
    const resp = await invoke<{ jobs?: JobSnapshot[] }>('jobs_list', args);
    return Array.isArray(resp?.jobs) ? resp.jobs : [];
  },

  async cancel(jobId: string): Promise<void> {
    await invoke<void>('jobs_cancel', { id: jobId });
  },

  /** 批次 2E: 读取后台作业输出。query string 参数不做 camelCase 转换，用 snake_case。 */
  async output(jobId: string, opts: JobOutputOptions = {}): Promise<JobOutputChunk> {
    const args: Record<string, unknown> = { id: jobId };
    if (opts.lines != null) args.lines = opts.lines;
    if (opts.offset != null) args.offset = opts.offset;
    if (opts.maxBytes != null) args.max_bytes = opts.maxBytes;
    return invoke<JobOutputChunk>('jobs_output', args);
  },
};
