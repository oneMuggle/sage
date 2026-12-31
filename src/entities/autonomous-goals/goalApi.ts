/**
 * 闲时自主目标执行系统 — API 客户端
 *
 * 通过 Electron IPC relay (backendRequest) 调用后端 REST API。
 */
import { backendRequest } from '../../shared/api/backendRequest';

import type {
  CheckpointInput,
  ConfirmProposalResponse,
  ContinuationStatus,
  CreateGoalInput,
  ExecutionReport,
  GenerateCheckpointsResponse,
  Goal,
  GoalInboxResponse,
  GoalListResponse,
  GoalPlanRevisionsResponse,
  GoalProposal,
  GoalStatus,
  ProposalPreviewInput,
  ProposalPreviewResponse,
  UpdateGoalInput,
} from './types';

const BASE = '/api/v1/goals';

/** 列出目标（可按状态过滤） */
export async function listGoals(
  status?: GoalStatus,
  limit = 50,
  offset = 0,
): Promise<GoalListResponse> {
  const params = new URLSearchParams();
  if (status) params.set('status', status);
  params.set('limit', String(limit));
  params.set('offset', String(offset));

  return backendRequest<GoalListResponse>({
    method: 'GET',
    path: `${BASE}?${params.toString()}`,
  });
}

/** 创建目标 */
export async function createGoal(input: CreateGoalInput): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: BASE,
    body: input,
  });
}

/** 获取目标详情 */
export async function getGoal(goalId: string): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'GET',
    path: `${BASE}/${goalId}`,
  });
}

/** 更新目标 */
export async function updateGoal(goalId: string, input: UpdateGoalInput): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'PUT',
    path: `${BASE}/${goalId}`,
    body: input,
  });
}

/** 删除目标 */
export async function deleteGoal(goalId: string): Promise<void> {
  await backendRequest<void>({
    method: 'DELETE',
    path: `${BASE}/${goalId}`,
  });
}

/** 启动目标执行 */
export async function startGoal(goalId: string): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/start`,
  });
}

/** 暂停目标执行 */
export async function pauseGoal(goalId: string): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/pause`,
  });
}

/** 取消目标执行 */
export async function cancelGoal(goalId: string): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/cancel`,
  });
}

/** 人工阻塞目标（附原因码，不自动续轮） */
export async function blockGoal(
  goalId: string,
  input: { code: string; detail?: string },
): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/block`,
    body: { code: input.code, detail: input.detail ?? '' },
  });
}

/** 恢复被 BLOCKED / DISARMED / PAUSED 的目标到 PENDING */
export async function resumeGoal(goalId: string): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/resume`,
  });
}

/** 获取执行报告 */
export async function getExecutionReport(goalId: string): Promise<ExecutionReport> {
  return backendRequest<ExecutionReport>({
    method: 'GET',
    path: `${BASE}/${goalId}/report`,
  });
}

/** 使用 LLM 生成检查点（v56：目标已有检查点时需显式 overwrite=true） */
export async function generateCheckpoints(
  goalId: string,
  overwrite = false,
): Promise<GenerateCheckpointsResponse> {
  const query = overwrite ? '?overwrite=true' : '';
  return backendRequest<GenerateCheckpointsResponse>({
    method: 'POST',
    path: `${BASE}/${goalId}/generate-checkpoints${query}`,
  });
}

/** v56：验收通过（AWAITING_ACCEPTANCE → completed） */
export async function acceptGoal(goalId: string): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/accept`,
  });
}

/** v56：验收驳回（反馈注入下一轮请求） */
export async function rejectGoal(goalId: string, feedback: string): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/reject`,
    body: { feedback },
  });
}

/** v56：立项预览（Planner 只读计划 + 检查点 + 归一化告警） */
export async function previewGoalProposal(
  input: ProposalPreviewInput,
): Promise<ProposalPreviewResponse> {
  return backendRequest<ProposalPreviewResponse>({
    method: 'POST',
    path: `${BASE}/proposals/preview`,
    body: input,
  });
}

/** v56：查询对话侧立项提案 */
export async function getGoalProposal(proposalId: string): Promise<GoalProposal> {
  return backendRequest<GoalProposal>({
    method: 'GET',
    path: `${BASE}/proposals/${proposalId}`,
  });
}

/** v56：确认提案 → 创建目标（幂等） */
export async function confirmGoalProposal(proposalId: string): Promise<ConfirmProposalResponse> {
  return backendRequest<ConfirmProposalResponse>({
    method: 'POST',
    path: `${BASE}/proposals/${proposalId}/confirm`,
  });
}

/** v56：忽略提案 */
export async function dismissGoalProposal(proposalId: string): Promise<GoalProposal> {
  return backendRequest<GoalProposal>({
    method: 'POST',
    path: `${BASE}/proposals/${proposalId}/dismiss`,
  });
}

/** v57：追加检查点（验收标准可增补，不重置轮次；刷新 approved_digest） */
export async function appendCheckpoints(
  goalId: string,
  checkpoints: CheckpointInput[],
): Promise<Goal> {
  return backendRequest<Goal>({
    method: 'POST',
    path: `${BASE}/${goalId}/checkpoints`,
    body: { checkpoints },
  });
}

/** 授权会话续跑该目标（用户显式 resume） */
export async function continueGoal(goalId: string): Promise<ContinuationStatus> {
  return backendRequest<ContinuationStatus>({
    method: 'POST',
    path: `${BASE}/${goalId}/continue`,
  });
}

/** 撤销会话续跑授权 */
export async function disarmGoal(goalId: string): Promise<ContinuationStatus> {
  return backendRequest<ContinuationStatus>({
    method: 'POST',
    path: `${BASE}/${goalId}/disarm`,
  });
}

/** 查询目标所在会话的续跑状态 */
export async function getContinuation(goalId: string): Promise<ContinuationStatus> {
  return backendRequest<ContinuationStatus>({
    method: 'GET',
    path: `${BASE}/${goalId}/continuation`,
  });
}

/** 列出目标的计划版本（G10）—— 每轮执行落一条，按版本倒序。 */
export async function listGoalPlanRevisions(
  goalId: string,
  limit = 50,
): Promise<GoalPlanRevisionsResponse> {
  const params = new URLSearchParams();
  params.set('limit', String(limit));
  return backendRequest<GoalPlanRevisionsResponse>({
    method: 'GET',
    path: `${BASE}/${goalId}/plan/revisions?${params.toString()}`,
  });
}

/** G21/G23：目标结果收件箱（待验收/需注意/已恢复/最近完成 四桶 + 条目可用动作） */
export async function getGoalInbox(
  recentDays = 7,
  limit = 20,
): Promise<GoalInboxResponse> {
  const params = new URLSearchParams();
  params.set('recent_days', String(recentDays));
  params.set('limit', String(limit));
  return backendRequest<GoalInboxResponse>({
    method: 'GET',
    path: `${BASE}/inbox?${params.toString()}`,
  });
}

export function formatGoalListQuerySummary(status?: GoalStatus, limit = 50, offset = 0): string {
  return `path=${BASE} · status=${status ?? 'all'} · limit=${limit} · offset=${offset}`;
}

export function formatGoalListQueryJson(status?: GoalStatus, limit = 50, offset = 0): string {
  return JSON.stringify(
    {
      basePath: BASE,
      status: status ?? null,
      limit,
      offset,
    },
    null,
    2,
  );
}

export function auditGoalApiGovernance(
  state: {
    endpointCount?: number;
    supportsCheckpoints?: boolean;
  } = {},
): {
  module: 'src/entities/autonomous-goals/goalApi.ts';
  phase: 'P152';
  endpointCount: number;
  supportsCheckpoints: boolean;
  healthy: boolean;
} {
  const endpointCount =
    typeof state.endpointCount === 'number' && Number.isFinite(state.endpointCount)
      ? Math.max(0, Math.trunc(state.endpointCount))
      : 10;
  const supportsCheckpoints = state.supportsCheckpoints !== false;
  return {
    module: 'src/entities/autonomous-goals/goalApi.ts',
    phase: 'P152',
    endpointCount,
    supportsCheckpoints,
    healthy: endpointCount >= 5 && supportsCheckpoints,
  };
}
