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
  created_at: string;
  updated_at: string;
}

export type IdeationStatus = 'idle' | 'exploring' | 'converging' | 'brief_ready';
