/**
 * 计划验证叙事的纯函数（2026-12-06，规划验证语义批次）。
 *
 * 从 `RunSummaryPanel.tsx` 抽出，避免组件文件导出非组件（fast-refresh 规则）：
 * - `normalizeVerification`：新语义 + 旧记录（无 reason）按 verdict+断言数归一化；
 * - `verificationReasonText`：状态 + 原因文案（失败数缺失时用中性措辞）。
 *
 * 2026-12-07（负证据二态）：新增 `not_checked` 原因——「未检查 / 无法核实」的
 * 断言（UNKNOWN_NOT_CHECKED）既不算失败也不算已验证，结论三态落到 PARTIAL。
 */
import type { PlanVerificationPayload } from '../../shared/api/types/chatAndEventTypes';

export type VerificationStatus = 'PASS' | 'PARTIAL' | 'FAIL';

export interface NormalizedVerification {
  status: VerificationStatus;
  reason:
    | 'passed'
    | 'assertions_failed'
    | 'not_checked'
    | 'no_assertions'
    // P1-6（2026-12-11）：确定性门禁原因 —— 任务终态可决定性判负。
    | 'tasks_failed'
    | 'no_deliverables';
  /** 未通过断言数（高置信 NEGATIVE_EVIDENCE）；旧记录缺省为 null。 */
  failedCount: number | null;
  /** 未检查断言数（UNKNOWN_NOT_CHECKED）；旧记录缺省为 null。 */
  notCheckedCount: number | null;
  assertionCount: number;
  evidence: string[];
  /** P1-6：确定性门禁来源标记（"deterministic"；reviewer 记录缺省）。 */
  gate?: string;
}

/**
 * 新语义 + 旧记录归一化。
 *
 * 旧映射持久化的记录没有 reason（fail+断言 → PARTIAL、无断言 → FAIL），
 * 不能按 status 直接解读；有 verdict + assertion_count 时按新语义重建
 * （verdict=pass → PASS；否则有断言 → FAIL；否则 PARTIAL）。
 */
export function normalizeVerification(v: PlanVerificationPayload): NormalizedVerification {
  const assertionCount =
    typeof v.assertion_count === 'number' ? v.assertion_count : (v.evidence?.length ?? 0);
  let reason: NormalizedVerification['reason'];
  if (
    v.reason === 'passed' ||
    v.reason === 'assertions_failed' ||
    v.reason === 'not_checked' ||
    v.reason === 'no_assertions' ||
    v.reason === 'tasks_failed' ||
    v.reason === 'no_deliverables'
  ) {
    reason = v.reason;
  } else if (typeof v.failed_count === 'number' && v.failed_count > 0) {
    // 版本偏斜兜底：带失败计数但缺 reason 的记录按「断言未通过」归一化，
    // 与后端 build_plan_verification 的优先级一致（failed > not_checked > verdict）。
    reason = 'assertions_failed';
  } else if (typeof v.not_checked_count === 'number' && v.not_checked_count > 0) {
    // 未检查 ≠ 失败：绝不能因为缺 reason 就掉进下一条分支误报成失败断言。
    reason = 'not_checked';
  } else if (v.verdict === 'pass' || v.status === 'PASS') {
    reason = 'passed';
  } else if (assertionCount > 0) {
    reason = 'assertions_failed';
  } else {
    reason = 'no_assertions';
  }
  const status: VerificationStatus =
    reason === 'passed'
      ? 'PASS'
      : reason === 'assertions_failed' || reason === 'tasks_failed' || reason === 'no_deliverables'
        ? 'FAIL'
        : 'PARTIAL';
  return {
    status,
    reason,
    failedCount: typeof v.failed_count === 'number' ? v.failed_count : null,
    notCheckedCount: typeof v.not_checked_count === 'number' ? v.not_checked_count : null,
    assertionCount,
    evidence: v.evidence ?? [],
    gate: v.gate,
  };
}

/** 状态 + 原因文案（失败数缺失时用「共 N 条断言」中性措辞）。 */
export function verificationReasonText(normalized: NormalizedVerification): string {
  if (normalized.reason === 'passed') return '全部断言通过';
  if (normalized.reason === 'assertions_failed') {
    return normalized.failedCount !== null && normalized.failedCount > 0
      ? `${normalized.failedCount} 条断言未通过`
      : `判定未通过（共 ${normalized.assertionCount} 条断言）`;
  }
  if (normalized.reason === 'not_checked') {
    return normalized.notCheckedCount !== null && normalized.notCheckedCount > 0
      ? `${normalized.notCheckedCount} 项未检查，结论不完整`
      : '存在未检查项，结论不完整';
  }
  if (normalized.reason === 'tasks_failed') {
    return normalized.failedCount !== null && normalized.failedCount > 0
      ? `${normalized.failedCount} 个任务失败/取消，计划未完成`
      : '存在失败/取消的任务，计划未完成';
  }
  if (normalized.reason === 'no_deliverables') return '任务无有效产出';
  return '未能验证（未产出可解析断言）';
}
