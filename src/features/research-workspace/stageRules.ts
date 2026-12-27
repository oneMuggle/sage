/**
 * 阶段规则常量（中立模块，避免 store ↔ StageGateBar 循环依赖）。
 */

import type { PipelineStageValue } from './types';

/** 强制确认阶段（与后端 MANDATORY_STAGES 对齐）：永远显式确认，不受信任模式影响。 */
export const MANDATORY_STAGES: ReadonlySet<PipelineStageValue> = new Set([
  'pre_integrity',
  'review',
  'post_integrity',
]);

/** 信任模式（auto_advance）连续自动确认上限（与后端 AUTO_ADVANCE_AWARENESS_GUARD 对齐）。 */
export const AUTO_ADVANCE_AWARENESS_GUARD = 4;
