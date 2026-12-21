/**
 * 单环节工具：事实核查（fact-check 模式）。
 *
 * 逐条 claim 对照项目文献池（papers + claims + 全文）给出
 * supported / partially_supported / unsupported / unverifiable 判定、
 * 依据与修正建议。
 */

import { useState } from 'react';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import type { FactCheckResult } from '../types';

import { StandaloneDraftInput } from './StandaloneDraftInput';

const VERDICT_LABELS: Record<string, string> = {
  supported: '支持',
  partially_supported: '部分支持',
  unsupported: '不支持',
  unverifiable: '无法判定',
};

const VERDICT_CLASS: Record<string, string> = {
  supported: 'text-success',
  partially_supported: 'text-warning',
  unsupported: 'text-error',
  unverifiable: 'text-text-muted',
};

export function FactCheckTool({ projectId }: { projectId: string | null }) {
  const [draft, setDraft] = useState('');
  const [result, setResult] = useState<FactCheckResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!draft.trim() || running) return;
    setRunning(true);
    setError(null);
    try {
      setResult(await researchPipelineApi.standaloneFactCheck(draft, { projectId }));
    } catch (err) {
      setError(err instanceof Error ? err.message : '事实核查失败');
    } finally {
      setRunning(false);
    }
  };

  const summary = result?.summary;

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">事实核查</h2>
          <p className="mt-0.5 text-xs text-text-muted">
            把稿件切分为逐条论断（claim），对照项目文献池（摘要 / claims /
            全文）给出判定、依据与修正建议。未关联项目时无法判定。
          </p>
        </div>
        <button
          className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void run()}
          disabled={!draft.trim() || running}
        >
          {running ? '核查中...' : result ? '重新核查' : '运行核查'}
        </button>
      </div>
      <StandaloneDraftInput value={draft} onChange={setDraft} disabled={running} />
      {error && (
        <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">{error}</p>
      )}
      {result ? (
        <div className="flex flex-col gap-3">
          <p className="text-xs text-text-muted">
            共 {summary?.total ?? 0} 条论断 · 支持 {summary?.supported ?? 0} · 部分支持{' '}
            {summary?.partially_supported ?? 0} · 不支持 {summary?.unsupported ?? 0} · 无法判定{' '}
            {summary?.unverifiable ?? 0} · 文献池 {result.paper_count} 篇
          </p>
          {result.audit && (
            <div
              className={`rounded border p-2 text-xs ${
                result.audit.blocks_export
                  ? 'border-error/30 bg-error/5 text-error'
                  : 'border-border bg-surface text-text-muted'
              }`}
            >
              <p>
                claim 审计：
                {result.audit.high_warn_count > 0
                  ? `${result.audit.high_warn_count} 条高等级告警（建议阻断导出前修正）`
                  : '无高等级告警'}
                {' · '}
                未引断言 {result.audit.uncited_assertions.length} 条
              </p>
              {result.audit.findings.length > 0 && (
                <ul className="mt-1 space-y-0.5">
                  {result.audit.findings.map((finding, index) => (
                    <li key={index}>
                      · [{String(finding.severity ?? '')}] {String(finding.warn_kind ?? '')}：
                      {String(finding.claim ?? '')}
                    </li>
                  ))}
                </ul>
              )}
              {result.audit.uncited_assertions.length > 0 && (
                <ul className="mt-1 space-y-0.5">
                  {result.audit.uncited_assertions.map((item, index) => (
                    <li key={index}>
                      · 未引断言（{item.trigger}）：{item.claim}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <ul className="space-y-2">
            {result.claims.map((claim, index) => (
              <li key={index} className="rounded border border-border bg-surface p-3 text-xs">
                <div className="flex items-center gap-2">
                  <span
                    className={`shrink-0 font-medium ${
                      VERDICT_CLASS[claim.verdict] ?? 'text-text-muted'
                    }`}
                  >
                    {VERDICT_LABELS[claim.verdict] ?? claim.verdict}
                  </span>
                  <span className="min-w-0 flex-1 text-text">{claim.claim}</span>
                </div>
                {claim.basis && <p className="mt-1 text-text-muted">依据：{claim.basis}</p>}
                {claim.correction && <p className="mt-1 text-text">修正建议：{claim.correction}</p>}
                {claim.sources.length > 0 && (
                  <p className="mt-1 text-text-muted">来源：{claim.sources.join(', ')}</p>
                )}
              </li>
            ))}
          </ul>
        </div>
      ) : !running ? (
        <p className="py-4 text-center text-sm text-text-muted">粘贴稿件后点击「运行核查」开始。</p>
      ) : null}
    </div>
  );
}
