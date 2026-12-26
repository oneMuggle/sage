/**
 * IPC client for scheduled tasks (Phase 8).
 *
 * Translates to backend HTTP via Electron preload:
 *   scheduled_list_tasks   → GET    /api/v1/scheduled/tasks
 *   scheduled_create_task  → POST   /api/v1/scheduled/tasks
 *   scheduled_update_task  → PATCH  /api/v1/scheduled/tasks/{id}
 *   scheduled_delete_task  → DELETE /api/v1/scheduled/tasks/{id}
 *   scheduled_run_task     → POST   /api/v1/scheduled/tasks/{id}/run
 *
 * All methods throw on IPC failure; callers should wrap in try/catch and
 * surface a toast on failure.
 */
import { invoke } from './desktopInvoke';
import type { CreateTaskInput, ScheduledTask, UpdateTaskInput } from './types';

export interface ScheduledOccurrence {
  run_id: string;
  task_id: string;
  /** Planned trigger time (epoch ms). */
  scheduled_at: number;
  status: 'claimed' | 'running' | 'completed' | 'failed' | 'missed' | 'skipped' | 'unknown';
  attempt: number;
  error?: string | null;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
}

export interface ScheduledRunRecord {
  id: string;
  task_kind: string;
  task_name: string;
  state: string;
  started_at: string;
  ended_at?: string | null;
  tokens_used?: number | null;
  seconds_used?: number | null;
  session_id?: string | null;
  created_at?: string | null;
  error?: string | null;
}

export interface ScheduledMisfireEntry {
  task_id: string;
  task_name?: string;
  at: string;
  overdue_ms: number;
  action: string;
}

export interface ScheduledNextFire {
  task_id: string;
  task_name: string;
  next_run: string;
  in_next_5m: boolean;
}

export interface ScheduledIncident {
  task_id: string;
  signature: string;
  count: number;
  state: 'detected' | 'alerted' | 'resolved';
  first_seen_at: string;
  last_seen_at: string;
  last_alert_at?: string | null;
  resolved_at?: string | null;
}

export interface ScheduledDoctorSnapshot {
  scheduler_started: boolean;
  scheduler_error?: string;
  executor_injected: boolean;
  total_tasks: number;
  enabled_tasks: number;
  disabled_tasks: number;
  apscheduler_jobs: number;
  misfire_log: ScheduledMisfireEntry[];
  claim_failures: Array<{ task_id: string; at: string }>;
  next_fires: ScheduledNextFire[];
  consecutive_failures_snapshot: Record<string, number>;
  currently_running: string[];
  recent_occurrences: ScheduledOccurrence[];
  occurrence_status_counts: Record<string, number>;
  incidents?: ScheduledIncident[];
  outbox_pending?: number;
  ledger_recent_runs?: ScheduledRunRecord[];
  [key: string]: unknown;
}

export interface ScheduledLeaderLease {
  lease_name: string;
  holder_id: string;
  heartbeat_at: string;
  expires_at: string;
  is_expired: boolean;
  is_holder: boolean;
  instance_id: string;
}

export interface ScheduledLeaderSnapshot {
  lease: ScheduledLeaderLease | null;
}

export const scheduledClient = {
  async list(): Promise<ScheduledTask[]> {
    return invoke<ScheduledTask[]>('scheduled_list_tasks', {});
  },

  async create(input: CreateTaskInput): Promise<ScheduledTask> {
    return invoke<ScheduledTask>('scheduled_create_task', { input });
  },

  async update(id: string, changes: UpdateTaskInput): Promise<ScheduledTask> {
    return invoke<ScheduledTask>('scheduled_update_task', { id, changes });
  },

  async delete(id: string): Promise<void> {
    await invoke<void>('scheduled_delete_task', { id });
  },

  async runNow(id: string): Promise<ScheduledTask> {
    return invoke<ScheduledTask>('scheduled_run_task', { id });
  },

  /** Phase 1：只读诊断快照（misfire / 槽位账本 / 下次触发）。 */
  async doctor(): Promise<ScheduledDoctorSnapshot> {
    return invoke<ScheduledDoctorSnapshot>('scheduled_doctor', {});
  },

  /** Phase 3：调度 leader 租约状态（只读诊断）。 */
  async leader(): Promise<ScheduledLeaderSnapshot> {
    return invoke<ScheduledLeaderSnapshot>('scheduled_leader', {});
  },

  /** Phase 1：task_run_ledger 最近运行记录。 */
  async runs(params?: {
    limit?: number;
    task_kind?: string;
    state?: string;
<<<<<<< HEAD
  }): Promise<{ runs: ScheduledRunRecord[]; count: number }> {
    return invoke<{ runs: ScheduledRunRecord[]; count: number }>('scheduled_runs', params ?? {});
=======
  }): Promise<{ runs: ScheduledRunRecord[]; count: number }> {    return invoke<{ runs: ScheduledRunRecord[]; count: number }>('scheduled_runs', params ?? {});
>>>>>>> origin/main
  },

  /** Phase 1：定时任务槽位（occurrence）账本。 */
  async occurrences(params?: {
    task_id?: string;
    limit?: number;
  }): Promise<{ occurrences: ScheduledOccurrence[]; count: number }> {
    return invoke<{ occurrences: ScheduledOccurrence[]; count: number }>(
      'scheduled_occurrences',
      params ?? {},
    );
  },
};

export function formatScheduledTaskSummary(
  task: Pick<ScheduledTask, 'id' | 'name' | 'type' | 'enabled'>,
): string {
  return `${task.id} · ${task.name} · ${task.type} · ${task.enabled ? 'enabled' : 'disabled'}`;
}

export function formatScheduledTaskJson(
  task: Pick<ScheduledTask, 'id' | 'name' | 'type' | 'enabled' | 'session_id'>,
): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.scheduled_task.v1',
      id: task.id,
      name: task.name,
      type: task.type,
      enabled: task.enabled,
      sessionId: task.session_id ?? null,
    },
    null,
    2,
  );
}

export function auditScheduledClientGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.api.scheduled_client.governance.v1',
      phase: 'P177',
      methods: ['list', 'create', 'update', 'delete', 'runNow'],
      sampleSummary: formatScheduledTaskSummary({
        id: 't1',
        name: 'Daily Digest',
        type: 'recurring',
        enabled: true,
      }),
    },
    null,
    2,
  );
}
