/**
 * 研究构思（Research Ideation）前端类型定义。
 *
 * 与 backend/research_ideation/router.py 的 DTO 一一对应。
 */

export interface SeedLiterature {
  title: string;
  authors: string[];
  year: number | null;
  url: string | null;
  relevance_note: string;
  /** P2-1：是否已对照 workspace 真实文献池核验。 */
  is_verified?: boolean;
  verified_paper_key?: string | null;
  verified_url?: string | null;
}

export interface RQBrief {
  research_question: string;
  hypotheses: string[];
  key_concepts: string[];
  method_hints: string[];
  seed_literature: SeedLiterature[];
  user_intent: string;
  /** P2-3：可证伪性预测（最小实验 + 指标方向 + 承重变量 + 负控）。 */
  falsification_predictions?: FalsificationPrediction[];
  /** P2-3：naive baseline 审计（最朴素版本 + 为什么已经不行）。 */
  naive_baseline?: NaiveBaseline | null;
  /** P2-3：选题质量三轴评分（A/B/C + 逐字证据）。 */
  idea_quality?: IdeaQuality | null;
  /** P2-3：选题质量门禁报告（后端读时重算的纯函数派生，不落库）。 */
  quality_report?: QualityReport | null;
  /** M2 P1-4：领域瓶颈陈述（失败机制，不写解法）。 */
  bottleneck_statement?: string;
  /** M2 P1-4：方法谱系祖先（旧法重提检测）。 */
  method_lineage?: MethodLineageNode[];
  /** M2 P1-4：用户明示方向 / 排除方向（会话原文逐字摘录）。 */
  user_direction?: string;
  excluded_direction?: string;
  user_direction_disposition?: UserDirectionDisposition | null;
}

/** M2 P1-4：方法谱系节点。 */
export interface MethodLineageNode {
  name: string;
  age_years?: number | null;
  provenance?: string;
}

/** M2 P1-4：用户方向处置（adopted / departed / n_a）。 */
export interface UserDirectionDisposition {
  verdict: string;
  reason: string;
}

/** P2-3：单条可证伪性预测。 */
export interface FalsificationPrediction {
  minimal_experiment: string;
  metric: string;
  expected_direction: string;
  load_bearing_variable: string;
  negative_control: string;
  executed: boolean;
  observed_direction: string;
  observed_note: string;
}

/** P2-3：naive baseline。 */
export interface NaiveBaseline {
  naive_approach: string;
  why_insufficient: string;
}

/** P2-3：单条评分轴。 */
export interface IdeaQualityAxis {
  axis: string;
  score: number;
  evidence: string[];
  rationale: string;
}

/** P2-3：三轴评分汇总（含成对盲评战绩）。 */
export interface IdeaQuality {
  axes: IdeaQualityAxis[];
  pairwise_wins: number;
  pairwise_losses: number;
}

/** P2-3：门禁判定条目。`blocking=true` 表示阻塞阶段推进。 */
export interface GateIssue {
  code: string;
  message: string;
  blocking: boolean;
  subject: string;
}

/** P2-3：单轴得分（供报告展示）。 */
export interface AxisScore {
  axis: string;
  score: number;
}

/** P2-3：选题质量门禁总报告。 */
export interface QualityReport {
  /** blocked / borderline / unrated / advisory / pass */
  verdict: string;
  blocking: boolean;
  issues: GateIssue[];
  scores: AxisScore[];
}

export interface IdeationTurn {
  role: string;
  content: string;
  turn_number: number;
  detected_intent: string | null;
}

export interface IdeationSession {
  id: string;
  workspace_id: string | null;
  status: IdeationStatus;
  initial_direction: string;
  turns: IdeationTurn[];
  brief: RQBrief | null;
  max_turns: number;
  max_turns_ceiling: number;
  created_at: string;
  updated_at: string;
}

export type IdeationStatus = 'idle' | 'exploring' | 'converging' | 'brief_ready';
