// src/features/send-message/planProgress.ts
import type {
  ImpactBriefMeta,
  PlanProgressItem,
  PlanProgressStage,
  ScoutFact,
  ScoutFactSection,
} from '../../shared/api/types/chatAndEventTypes';

export interface PlanStageLine {
  kind: PlanProgressItem['kind'];
  text: string;
}

export interface PlanStageState {
  stage: PlanProgressStage;
  status: PlanProgressItem['status'];
  lines: PlanStageLine[];
  elapsedMs?: number;
  /**
   * 2026-11-27: scout 阶段解析出的结构化事实清单（实时下发）。
   * 渲染职责在「事实侦察」折叠块（FactReconBlock）；这里只做形状校验
   * 与容量兜底 —— 事实正文**不截断**，用户要能核对内容是否完整。
   */
  facts?: ScoutFact[];
  /** 后端因条数超上限而截断了事实清单时为 true */
  factsTruncated?: boolean;
  /** P1-4（2026-12-10）：结构化侦察小节（相关文件/关键事实/架构/起点）。 */
  sections?: ScoutFactSection[];
  /** P2-Y（2026-12-17）：scout 产出的结构化影响简报（后端 detail.impact_brief）。 */
  impactBrief?: ImpactBriefMeta;
  /** 2026-12-18：未检查负证据（UNKNOWN_NOT_CHECKED，后端 detail.unchecked）。 */
  unchecked?: ScoutFact[];
}

export const PLAN_STAGE_ORDER: PlanProgressStage[] = [
  'mode_classify',
  'complexity_classify',
  'clarify',
  'scout',
  'scout_deep',
  'decompose',
];

const DEFAULT_MAX_LINES_PER_STAGE = 20;
const DEFAULT_MAX_TEXT_LENGTH = 240;
// scout 的过程行整体移交「侦察过程」二级折叠展示 —— 上限放宽，避免丢过程。
const SCOUT_MAX_LINES_PER_STAGE = 60;
const SCOUT_MAX_TEXT_LENGTH = 500;
/** 事实条数兜底（后端 scout 上限 12 条，这里只是防御）。 */
const MAX_FACTS_PER_STAGE = 60;
/** 与后端 SCOUT_FACT_MAX_CHARS 对齐（= 上游 raw 上限，生产路径永不触发；
 *  仅作畸形载荷兜底）。 */
const MAX_FACT_TEXT_LENGTH = 4000;
/** 与后端 SCOUT_SOURCE_MAX_CHARS 对齐。 */
const MAX_FACT_SOURCE_LENGTH = 120;

function limitsFor(stage: PlanProgressStage): { maxLines: number; maxText: number } {
  return stage === 'scout'
    ? { maxLines: SCOUT_MAX_LINES_PER_STAGE, maxText: SCOUT_MAX_TEXT_LENGTH }
    : { maxLines: DEFAULT_MAX_LINES_PER_STAGE, maxText: DEFAULT_MAX_TEXT_LENGTH };
}

function trimText(text: string, maxLength: number): string {
  const trimmed = text.trim();
  return trimmed.length > maxLength ? `${trimmed.slice(0, maxLength)}…` : trimmed;
}

/** 单条事实的形状校验 + 防御性截断（正文不按长度硬剪，只兜底畸形载荷）。 */
function sanitizeFact(entry: unknown): ScoutFact | null {
  if (!entry || typeof entry !== 'object') return null;
  const record = entry as { text?: unknown; source?: unknown };
  if (typeof record.text !== 'string') return null;
  const text = record.text.trim();
  if (!text) return null;
  const source = typeof record.source === 'string' ? record.source.trim() : '';
  return {
    text: text.length > MAX_FACT_TEXT_LENGTH ? `${text.slice(0, MAX_FACT_TEXT_LENGTH)}…` : text,
    source:
      source.length > MAX_FACT_SOURCE_LENGTH ? source.slice(0, MAX_FACT_SOURCE_LENGTH) : source,
  };
}

/**
 * 从 plan_progress 事件的 detail 里解析结构化事实清单。
 *
 * 保守策略（与后端 parser 同取向）：只认数组 + 逐项 `text` 为字符串，
 * 非法项直接丢弃；**不截断正文** —— 用户的诉求正是核对事实是否完整。
 */
export function parseScoutFacts(detail: Record<string, unknown> | undefined): ScoutFact[] {
  const raw = detail?.facts;
  if (!Array.isArray(raw)) return [];
  const facts: ScoutFact[] = [];
  for (const entry of raw) {
    if (facts.length >= MAX_FACTS_PER_STAGE) break;
    const fact = sanitizeFact(entry);
    if (fact) facts.push(fact);
  }
  return facts;
}

/** P1-4：解析结构化小节（相关文件/关键事实/架构与结构/建议起点）。 */
export function parseScoutSections(
  detail: Record<string, unknown> | undefined,
): ScoutFactSection[] {
  const raw = detail?.sections;
  if (!Array.isArray(raw)) return [];
  const sections: ScoutFactSection[] = [];
  for (const entry of raw) {
    if (sections.length >= 6) break;
    if (!entry || typeof entry !== 'object') continue;
    const record = entry as { title?: unknown; items?: unknown };
    const title = typeof record.title === 'string' ? record.title.trim() : '';
    if (!title) continue;
    if (!Array.isArray(record.items)) continue;
    const items: ScoutFact[] = [];
    for (const item of record.items) {
      if (items.length >= MAX_FACTS_PER_STAGE) break;
      const fact = sanitizeFact(item);
      if (fact) items.push(fact);
    }
    if (items.length > 0) {
      sections.push({ title: title.slice(0, 40), items });
    }
  }
  return sections;
}

/** 影响简报键白名单（与后端 impact_brief.parse_impact_brief 规范化键对齐）。 */
const IMPACT_BRIEF_KEYS = [
  'change_layer',
  'objective',
  'scope',
  'out_of_scope',
  'state_owners',
  'commit_sinks',
  'invariants',
  'affected_files',
  'affected_tests',
  'acceptance_criteria',
  'unresolved_questions',
  'notes',
] as const;
/** 与后端 IMPACT_BRIEF_MAX_ITEMS_PER_FIELD 对齐。 */
const MAX_BRIEF_ITEMS_PER_FIELD = 10;
/** 与后端 IMPACT_BRIEF_MAX_ITEM_CHARS 对齐。 */
const MAX_BRIEF_ITEM_LENGTH = 240;

/**
 * P2-Y：从 plan_progress 事件的 detail 里解析结构化影响简报。
 *
 * 保守策略：只认白名单键 + 字符串数组；非法项丢弃；无有效字段 → undefined。
 */
export function parseImpactBrief(
  detail: Record<string, unknown> | undefined,
): ImpactBriefMeta | undefined {
  const raw = detail?.impact_brief;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const record = raw as Record<string, unknown>;
  const fields: Record<string, string[]> = {};
  let found = false;
  for (const key of IMPACT_BRIEF_KEYS) {
    const value = record[key];
    if (!Array.isArray(value)) continue;
    const items: string[] = [];
    for (const entry of value) {
      if (items.length >= MAX_BRIEF_ITEMS_PER_FIELD) break;
      if (typeof entry !== 'string') continue;
      const text = entry.trim();
      if (!text) continue;
      items.push(
        text.length > MAX_BRIEF_ITEM_LENGTH ? `${text.slice(0, MAX_BRIEF_ITEM_LENGTH)}…` : text,
      );
    }
    if (items.length > 0) {
      fields[key] = items;
      found = true;
    }
  }
  return found ? (fields as ImpactBriefMeta) : undefined;
}

/** 2026-12-18：解析未检查负证据（UNKNOWN_NOT_CHECKED）—— 保守白名单校验。 */
export function parseUnchecked(detail: Record<string, unknown> | undefined): ScoutFact[] {
  const raw = detail?.unchecked;
  if (!Array.isArray(raw)) return [];
  const items: ScoutFact[] = [];
  for (const entry of raw) {
    if (items.length >= MAX_FACTS_PER_STAGE) break;
    const fact = sanitizeFact(entry);
    if (fact) items.push(fact);
  }
  return items;
}

export function reducePlanProgress(
  prev: PlanStageState[] | null,
  item: PlanProgressItem,
): PlanStageState[] {
  const current = prev ?? [];
  const index = current.findIndex((stage) => stage.stage === item.stage);
  const base: PlanStageState =
    index >= 0 ? current[index] : { stage: item.stage, status: 'started', lines: [] };

  const { maxLines, maxText } = limitsFor(item.stage);
  const text = item.text ? trimText(item.text, maxText) : '';
  const lastLine = base.lines[base.lines.length - 1];
  const shouldAppend = text.length > 0 && item.kind !== 'heartbeat' && lastLine?.text !== text;

  const lines = shouldAppend
    ? [...base.lines, { kind: item.kind, text }].slice(-maxLines)
    : base.lines;

  const detailFacts =
    item.stage === 'scout' && item.detail ? parseScoutFacts(item.detail) : undefined;
  // P1-4：结构化小节（缺省时沿用上一版，避免后续事件把已收到的小节抹掉）。
  const detailSections =
    item.stage === 'scout' && item.detail ? parseScoutSections(item.detail) : undefined;
  // P2-Y：影响简报（缺省时沿用上一版，避免后续事件把已收到的影响简报抹掉）。
  const detailBrief =
    item.stage === 'scout' && item.detail ? parseImpactBrief(item.detail) : undefined;
  // 2026-12-18：未检查负证据（缺省时沿用上一版）。
  const detailUnchecked =
    item.stage === 'scout' && item.detail ? parseUnchecked(item.detail) : undefined;

  const next: PlanStageState = {
    stage: base.stage,
    status: item.status,
    lines,
    // 同一阶段再次 started（如 code 零事实 explore 回退重试）时重置 elapsedMs，
    // 避免沿用上一次尝试的旧耗时。
    elapsedMs: item.elapsed_ms ?? (item.status === 'started' ? undefined : base.elapsedMs),
    ...(detailFacts && detailFacts.length > 0
      ? {
          facts: detailFacts,
          // 单调合并：后续事件缺 truncated 字段时不得把已置位的 true 抹掉。
          factsTruncated: base.factsTruncated === true || item.detail?.truncated === true,
        }
      : base.facts
        ? { facts: base.facts, factsTruncated: base.factsTruncated }
        : {}),
    ...(detailSections && detailSections.length > 0
      ? { sections: detailSections }
      : base.sections
        ? { sections: base.sections }
        : {}),
    ...(detailBrief
      ? { impactBrief: detailBrief }
      : base.impactBrief
        ? { impactBrief: base.impactBrief }
        : {}),
    ...(detailUnchecked && detailUnchecked.length > 0
      ? { unchecked: detailUnchecked }
      : base.unchecked
        ? { unchecked: base.unchecked }
        : {}),
  };

  const merged =
    index >= 0 ? current.map((stage, i) => (i === index ? next : stage)) : [...current, next];

  return [...merged].sort(
    (a, b) => PLAN_STAGE_ORDER.indexOf(a.stage) - PLAN_STAGE_ORDER.indexOf(b.stage),
  );
}

export function isPlanningActive(stages: PlanStageState[] | null): boolean {
  if (!stages || stages.length === 0) return false;
  return stages.some((stage) => stage.status === 'started' || stage.status === 'progress');
}
