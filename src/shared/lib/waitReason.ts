/**
 * 等待原因（WaitReason）→ 中文标签（P1-3，2026-12-10）。
 *
 * 与后端 `backend/domain/orch_events.py::WaitReason` 同步：等待事件
 * （task.waiting_input / task.waiting_approval）的 payload.wait_reason
 * 由后端下发，前端统一用本模块渲染「在等谁」文案；旧后端/旧数据缺省时
 * 返回 null（调用方回退到状态文案）。
 */

export type WaitReason =
  | 'approval'
  | 'questionnaire'
  | 'plan_confirm'
  | 'dependency'
  | 'owner_stop'
  | 'verification'
  | 'infra'
  | 'unknown';

const LABELS: Record<WaitReason, string> = {
  approval: '等待审批',
  questionnaire: '等待用户回答',
  plan_confirm: '等待计划确认',
  dependency: '等待依赖',
  owner_stop: '已暂停（用户停止）',
  verification: '等待验证',
  infra: '等待基础设施恢复',
  unknown: '等待中',
};

/** 归一化未知值：字符串且为已知枚举 → 原值；未知字符串 → unknown；其余 → undefined。 */
export function normalizeWaitReason(raw: unknown): WaitReason | undefined {
  if (typeof raw !== 'string' || raw.length === 0) return undefined;
  return Object.prototype.hasOwnProperty.call(LABELS, raw) ? (raw as WaitReason) : 'unknown';
}

/** 等待原因 → 中文标签；缺失/非法输入返回 null（调用方回退状态文案）。 */
export function waitReasonLabel(raw: unknown): string | null {
  const reason = normalizeWaitReason(raw);
  return reason ? LABELS[reason] : null;
}
