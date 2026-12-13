/**
 * 事实账本（Fact Ledger）REST 客户端。
 *
 * 后端契约见 `backend/api/orchestration_facts_router.py`。
 * 通过 `backendRequest` 走 Electron main relay 或 web 模式同源 fetch，
 * 不新增任何 Electron IPC 命令 —— 规避 `electron/commands.ts` 的
 * ipc-manifest + knip 棘轮。
 */
import { backendRequest } from './backendRequest';

export type FactStatus = 'active' | 'superseded' | 'contested' | 'retracted';

export interface Fact {
  fact_id: string;
  scope: string;
  subject: string;
  predicate: string;
  value: string;
  source: string | null;
  confidence: number;
  status: FactStatus;
  valid_from: number;
  valid_to: number | null;
  superseded_by: string | null;
  created_at: number;
}

export interface FactListResponse {
  items: Fact[];
  total: number;
  limit: number;
  offset: number;
}

export interface FactStats {
  scope: string | null;
  total: number;
  active: number;
  superseded: number;
  contested: number;
  retracted: number;
}

export type IngestDecision = 'create' | 'idempotent' | 'supersede' | 'contest';

export interface IngestFactResponse {
  decision: IngestDecision;
  fact: Fact;
  conflict_ids: string[];
  stored: Fact;
}

export interface ListFactsOptions {
  scope?: string;
  subject?: string;
  status?: FactStatus;
  limit?: number;
  offset?: number;
}

function buildQuery(opts: ListFactsOptions): string {
  const params = new URLSearchParams();
  if (opts.scope) params.set('scope', opts.scope);
  if (opts.subject) params.set('subject', opts.subject);
  if (opts.status) params.set('status', opts.status);
  if (opts.limit !== undefined) params.set('limit', String(opts.limit));
  if (opts.offset !== undefined) params.set('offset', String(opts.offset));
  const qs = params.toString();
  return qs ? `?${qs}` : '';
}

export function listFacts(opts: ListFactsOptions = {}): Promise<FactListResponse> {
  return backendRequest<FactListResponse>({
    path: `/api/v1/orchestration/facts${buildQuery(opts)}`,
  });
}

export function getFact(factId: string): Promise<Fact> {
  return backendRequest<Fact>({
    path: `/api/v1/orchestration/facts/${encodeURIComponent(factId)}`,
  });
}

export function factsStats(scope?: string): Promise<FactStats> {
  const qs = scope ? `?scope=${encodeURIComponent(scope)}` : '';
  return backendRequest<FactStats>({
    path: `/api/v1/orchestration/facts/stats${qs}`,
  });
}

export function ingestFact(input: {
  scope: string;
  text: string;
  source?: string;
  confidence?: number;
}): Promise<IngestFactResponse> {
  return backendRequest<IngestFactResponse>({
    path: '/api/v1/orchestration/facts',
    method: 'POST',
    body: input,
  });
}

export function retractFact(factId: string): Promise<Fact> {
  return backendRequest<Fact>({
    path: `/api/v1/orchestration/facts/${encodeURIComponent(factId)}`,
    method: 'DELETE',
  });
}
