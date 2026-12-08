// src/shared/api/tasksHealthApi.ts
//
// 批次 2E-X3: 任务系统健康聚合视图（GET /api/v1/tasks/health）。
// 后端每个域独立降级：不可用域返回 { available: false, error }，
// 端点本身永不 500 —— 前端也按域容错渲染。
import { invoke } from './desktopInvoke';

export interface UnavailableSection {
  available: false;
  error: string;
}

export interface StalledJobEntry {
  job_id: string;
  label: string;
  progress_age_s?: number | null;
  stall_reason?: string | null;
}

export interface JobsHealthSection {
  available: true;
  total: number;
  counts_by_status: Record<string, number>;
  running: number;
  queued: number;
  stalled: number;
  lost: number;
  stalled_jobs: StalledJobEntry[];
}

export interface OffPeakHealthSection {
  available: true;
  total: number;
  counts_by_status: Record<string, number>;
  running: number;
  queued: number;
  waiting_by_reason: Record<string, number>;
}

export interface ActiveGoalEntry {
  goal_id: string;
  name: string;
  status: string;
  current_round: number;
  revision: number;
  status_reason?: unknown;
  wait_on?: unknown;
}

export interface GoalsHealthSection {
  available: true;
  total: number;
  counts_by_status: Record<string, number>;
  active: ActiveGoalEntry[];
}

export interface LeaderLeaseSnapshot {
  lease_name?: string;
  holder_id?: string;
  is_holder?: boolean;
  is_expired?: boolean;
  expires_at?: string | null;
}

export interface ScheduledHealthSection {
  available: boolean;
  error?: string | null;
  total_tasks: number;
  enabled_tasks: number;
  missed: number;
  expired: number;
  occurrences: Record<string, number>;
  leader: LeaderLeaseSnapshot | null;
}

export interface NotificationsHealthSection {
  available: true;
  pending_total: number;
  counts_by_kind: Record<string, number>;
}

export interface TasksHealthSnapshot {
  generated_at: string;
  jobs: JobsHealthSection | UnavailableSection;
  off_peak: OffPeakHealthSection | UnavailableSection;
  goals: GoalsHealthSection | UnavailableSection;
  scheduled: ScheduledHealthSection;
  notifications: NotificationsHealthSection | UnavailableSection;
}

export const tasksHealthApi = {
  async get(): Promise<TasksHealthSnapshot> {
    return invoke<TasksHealthSnapshot>('tasks_health');
  },
};
