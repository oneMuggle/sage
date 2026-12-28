/**
 * Research Workspace 前端类型定义。
 *
 * 与后端 DTO 对齐：
 * - PipelineStateDTO → PipelineStateView
 * - IntegrityCheckResponse → IntegrityCheckResult
 * - PeerReviewReportDTO → PeerReviewReport
 * - RevisionSessionDTO → RevisionSession
 */

export const PIPELINE_STAGES = [
  'ideation',
  'literature',
  'planning',
  'writing',
  'pre_integrity',
  'review',
  'revision',
  'post_integrity',
  'finalize',
] as const;

export type PipelineStageValue = (typeof PIPELINE_STAGES)[number];

export type PipelineStatusValue = 'active' | 'paused' | 'completed' | 'failed';

export type CheckpointStatusValue = 'pending' | 'confirmed' | 'skipped';

export type ModeVerdictValue = 'PASS' | 'FAIL' | 'SUSPECTED' | 'INSUFFICIENT_EVIDENCE';

export interface CheckpointView {
  id: string;
  project_id: string;
  stage: string;
  status: CheckpointStatusValue;
  created_at: string;
  confirmed_at: string | null;
  user_decision: string | null;
  revision_round: number;
  note: string | null;
}

export interface PipelineStateView {
  project_id: string;
  current_stage: PipelineStageValue;
  status: PipelineStatusValue;
  revision_round: number;
  /** 修订轮次上限（后端 1–5，默认 2）；旧测试夹具可缺省，消费方按 2 兜底。 */
  max_revision_rounds?: number;
  /** 信任模式：非强制阶段推进时自动确认（连续 4 次后插回显式确认）。 */
  auto_advance?: boolean;
  /** 信任模式连续自动确认计数（awareness guard 用）。 */
  auto_advance_streak?: number;
  checkpoints: CheckpointView[];
  created_at: string;
  updated_at: string;
  next_stage_hint: string | null;
}

export interface EntryMaterialView {
  kind: string;
  label: string;
  detail: string;
}

export interface EntryGapView {
  code: string;
  message: string;
  backfill_stage: string | null;
}

/** 入口建议（GET /{project_id}/entry-suggestion，素材探测 Mid-Entry）。 */
export interface EntrySuggestionView {
  project_id: string;
  initialized: boolean;
  recommended_stage: PipelineStageValue;
  materials: EntryMaterialView[];
  gaps: EntryGapView[];
}

export interface ModeVerdictView {
  mode: string;
  verdict: ModeVerdictValue;
  reasoning: string;
  checked_at: string;
}

export interface IntegrityGroundingView {
  checked: boolean;
  paper_count: number;
  unknown_keys: string[];
}

export interface IntegrityOverrideView {
  mode: string;
  action: string;
  reason: string;
  decided_at: string;
}

export interface IntegrityCheckResult {
  passed: boolean;
  has_suspected: boolean;
  failure_count: number;
  suspected_count: number;
  results: ModeVerdictView[];
  grounding?: IntegrityGroundingView | null;
  report_id?: string;
  strict?: boolean;
  pending_count?: number;
  insufficient_count?: number;
  overrides?: IntegrityOverrideView[];
}

/** 单环节引用检查结果（POST /research-pipeline/standalone/citation-check）。 */
export interface CitationCheckResult {
  checked: boolean;
  style: string;
  paper_count: number;
  citation_count: number;
  cited_keys: string[];
  unknown_keys: string[];
  uncited_keys: string[];
  references: string[];
}

/** 单环节事实核查（POST /research-pipeline/standalone/fact-check）。 */
export interface FactCheckClaimView {
  claim: string;
  verdict: string;
  basis: string;
  correction: string;
  sources: string[];
  defect_stage?: string;
  retrieval_method?: string;
  severity?: string;
  warn_kind?: string;
}

export interface FactCheckSummaryView {
  total: number;
  supported: number;
  partially_supported: number;
  unsupported: number;
  unverifiable: number;
}

export interface FactCheckAuditView {
  high_warn_count: number;
  blocks_export: boolean;
  findings: Array<Record<string, unknown>>;
  uncited_assertions: Array<{ claim: string; trigger: string }>;
}

export interface FactCheckResult {
  claims: FactCheckClaimView[];
  summary: FactCheckSummaryView;
  audit?: FactCheckAuditView;
  paper_count: number;
  generated_at: string;
}

export interface ReviewFinding {
  role: string;
  severity: string;
  title: string;
  detail: string;
  suggestion: string;
  location: string;
  /** 稿件逐字证据片段（P1-2 证据绑定）。 */
  evidence?: string;
  /** 证据是否通过确定性校验（逐字存在 + cite key 可解析）。 */
  evidence_ok?: boolean;
}

export interface ReviewerReport {
  role: string;
  summary: string;
  rebuttal_strength: number;
  bound_count?: number;
  unbound_count?: number;
  findings: ReviewFinding[];
}

export interface ReviewGroundingView {
  checked: boolean;
  paper_count: number;
  unbound_count: number;
}

export interface RoadmapItem {
  priority: number;
  description: string;
}

export interface PeerReviewReport {
  project_id: string;
  paper_title: string;
  decision: string;
  rationale: string;
  roadmap: RoadmapItem[];
  reviewer_reports: ReviewerReport[];
  created_at: string;
  grounding?: ReviewGroundingView | null;
}

export interface RevisionTurn {
  role: string;
  content: string;
  turn_number: number;
  created_at: string;
}

export interface RevisionRound {
  round_number: number;
  started_at: string;
  ended_at: string | null;
  addressed_titles: string[];
  delta_summary: string;
}

export interface RevisionPatchView {
  id: string;
  round_number: number;
  roadmap_item: string;
  old_text: string;
  new_text: string;
  rationale: string;
  applied: boolean;
  created_at: string;
  applied_at: string | null;
}

export interface RevisionSession {
  id: string;
  project_id: string;
  paper_title: string;
  status: string;
  current_round: number;
  max_rounds: number;
  roadmap: string[];
  turns: RevisionTurn[];
  rounds: RevisionRound[];
  patches?: RevisionPatchView[];
  created_at: string;
  updated_at: string;
}

/** R&R 追溯矩阵单行（POST /revision-coach/{id}/rr-matrix）。 */
export interface RrMatrixItemView {
  item: string;
  priority: number;
  patches_total: number;
  patches_applied: number;
  rounds: number[];
  status: string;
  verified: boolean | null;
  detail: string;
}

export interface RrMatrixFindingsCheckView {
  checked: number;
  resolved: number;
  still_present: number;
  unverifiable: number;
}

/** 修订防漂移发现（断言强度/hedge/caveat）。 */
export interface DriftFindingView {
  kind: string;
  old_text: string;
  new_text: string;
  old_strength: number;
  new_strength: number;
  detail: string;
}

export interface DriftAssessmentView {
  status: string;
  findings: DriftFindingView[];
  pending: DriftFindingView[];
  pending_count: number;
  /** 数字/引用 token 发生变化且尚无 token_change 处置确认。 */
  token_pending?: boolean;
  token_conservation: {
    ok: boolean;
    numbers: { added: string[]; removed: string[] };
    citations: { added: string[]; removed: string[] };
  };
}

export interface RrMatrixView {
  items: RrMatrixItemView[];
  summary: Record<string, number>;
  findings_check: RrMatrixFindingsCheckView | null;
  drift?: DriftAssessmentView | null;
}

/** 护照导出响应（POST /passport/export）。 */
export interface PassportExportView {
  hash: string;
  path: string;
  stage: string;
  next_stage: string | null;
  reset_tag: string;
  generated_at: string;
  artifact_count: number;
}

/** 账本条目（GET /passport/boundaries）。 */
export interface PassportBoundaryView {
  seq: number;
  kind: 'boundary' | 'resume';
  hash: string | null;
  consumes_hash: string | null;
  stage: string | null;
  next: string | null;
  generated_at: string | null;
  awaiting_resume: boolean;
}

export type ArtifactVerificationStatus = 'verified' | 'stale' | 'unverified';

/** 产物文件核验结论（advisory，不阻塞续接）。 */
export interface ArtifactVerificationView {
  status: ArtifactVerificationStatus;
  artifact_count: number;
  checked: number;
  unverified: string[];
  missing: string[];
  mismatched: string[];
}

/** 护照续接响应（POST /passport/resume）。 */
export interface PassportResumeView {
  hash: string;
  restored_stage: string;
  previous_stage: string | null;
  ledger_seq: number;
  verification: ArtifactVerificationView;
}

/** 审稿校准（gold set）输入单例。 */
export type ReviewCalibrationDecision = 'accept' | 'minor' | 'major' | 'reject';

export interface ReviewCalibrationCaseInput {
  paperTitle: string;
  paperContent: string;
  expectedDecision: ReviewCalibrationDecision;
}

export interface ReviewCalibrationCaseResult {
  index: number;
  paper_title: string;
  expected: string;
  predicted: string;
  direction: string;
}

export interface ReviewCalibrationMetrics {
  n: number;
  exact_agreement: number;
  exact_agreement_rate: number | null;
  acceptable_gold_n: number;
  reject_gold_n: number;
  sensitivity: number | null;
  specificity: number | null;
  fnr: number | null;
  fpr: number | null;
  balanced_accuracy: number | null;
  minor_major_boundary: Record<string, number> | null;
  passed: boolean | null;
  missing_sides: string[];
  thresholds: { fnr: number; fpr: number };
}

export interface ReviewCalibrationResult {
  n: number;
  cases: ReviewCalibrationCaseResult[];
  metrics: ReviewCalibrationMetrics;
  venue: string;
  generated_at: string;
}

/** 规划阶段章节大纲条目（GET/PUT /research-pipeline/{project_id}/planning-outline）。 */
export interface PlanningOutlineItemView {
  id: string;
  title: string;
  level: 1 | 2 | 3;
}

export interface PlanningOutlineView {
  project_id: string;
  items: PlanningOutlineItemView[];
  updated_at: string | null;
}

/** 过程记录（GET/POST /research-pipeline/{project_id}/process-record）。 */
export interface ProcessRecordStatisticsView {
  stages_visited: number;
  checkpoints_total: number;
  checkpoints_confirmed: number;
  checkpoints_skipped: number;
  checkpoints_pending: number;
  rework_checkpoints: number;
  skips: Array<{ stage: string; note: string }>;
  revision_round: number;
  review_reports: number;
  review_decisions: string[];
  integrity_reports: number;
  artifact_counts: Record<string, number>;
  artifacts_total: number;
}

export interface ProcessRecordReflectionView {
  behavior_summary: string;
  what_ai_did_well: string[];
  what_ai_got_wrong: string[];
  suggestions: string[];
}

export interface ProcessRecordView {
  project_id: string;
  generated_at: string;
  pipeline: {
    current_stage: string;
    status: string;
    revision_round: number;
    created_at: string;
    updated_at: string;
  };
  stages: Array<{
    stage: string;
    order: number;
    artifact_count: number;
    checkpoints: Array<{
      status: string;
      user_decision: string | null;
      note: string | null;
      revision_round: number;
      created_at: string;
      confirmed_at: string | null;
    }>;
  }>;
  timeline: Array<{ at: string; kind: string; stage: string; summary: string }>;
  artifacts: Array<{
    stage: string;
    kind: string;
    path: string | null;
    metadata: Record<string, unknown>;
    created_at: string;
  }>;
  statistics: ProcessRecordStatisticsView;
  reflection: ProcessRecordReflectionView | null;
  markdown: string;
}
