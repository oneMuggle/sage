/**
 * 单环节工具：引用检查（确定性，无 LLM）。
 *
 * 扫描稿件中的 [cite:key] 标记；关联项目时对照其最新护照文献池给出
 * 可核验 / 未知 / 未被引 三类结论与参考文献预览。
 */

import { useState } from 'react';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import type { CitationCheckResult } from '../types';

import { StandaloneDraftInput } from './StandaloneDraftInput';

export function CitationTool({ projectId }: { projectId: string | null }) {
  const [draft, setDraft] = useState('');
  const [style, setStyle] = useState<'apa' | 'ieee'>('apa');
  const [result, setResult] = useState<CitationCheckResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!draft.trim() || running) return;
    setRunning(true);
    setError(null);
    try {
      setResult(await researchPipelineApi.citationCheck(draft, { projectId, style }));
    } catch (err) {
      setError(err instanceof Error ? err.message : '引用检查失败');
    } finally {
      setRunning(false);
    }
  };

  const uniqueKeyCount = result ? result.cited_keys.length + result.unknown_keys.length : 0;

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">引用检查</h2>
          <p className="mt-0.5 text-xs text-text-muted">
            扫描稿件的 [cite:key] 标记，对照项目文献池校验引用是否存在（确定性检查，不调用 LLM）。
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <div className="flex overflow-hidden rounded border border-border text-xs">
            {(['apa', 'ieee'] as const).map((value) => (
              <button
                key={value}
                type="button"
                className={`px-2 py-1 ${
                  style === value
                    ? 'bg-primary/15 text-primary'
                    : 'text-text-muted hover:bg-bg-hover'
                }`}
                onClick={() => setStyle(value)}
                disabled={running}
              >
                {value.toUpperCase()}
              </button>
            ))}
          </div>
          <button
            className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
            onClick={() => void run()}
            disabled={!draft.trim() || running}
          >
            {running ? '检查中...' : result ? '重新检查' : '检查引用'}
          </button>
        </div>
      </div>
      <StandaloneDraftInput value={draft} onChange={setDraft} disabled={running} />
      {error && (
        <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">{error}</p>
      )}
      {result ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <span className="text-text">
              共 {result.citation_count} 处引用，{uniqueKeyCount} 个引用键
            </span>
            {result.checked ? (
              <span className={result.unknown_keys.length > 0 ? 'text-error' : 'text-success'}>
                {result.unknown_keys.length > 0
                  ? `${result.unknown_keys.length} 个未知引用`
                  : `全部引用可在文献池（${result.paper_count} 篇）解析`}
              </span>
            ) : (
              <span className="text-text-muted">未关联项目文献池，仅扫描引用标记</span>
            )}
          </div>
          {result.unknown_keys.length > 0 && (
            <p className="rounded border border-error/30 bg-error/5 p-2 text-xs text-error">
              未知引用：{result.unknown_keys.join(', ')}
            </p>
          )}
          {result.checked && result.uncited_keys.length > 0 && (
            <p className="text-xs text-text-muted">
              文献池中未被引用（{result.uncited_keys.length}）：{result.uncited_keys.join(', ')}
            </p>
          )}
          {result.references.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-text-muted">
                参考文献预览（{result.style.toUpperCase()}）
              </h3>
              <ol className="space-y-1">
                {result.references.map((ref, index) => (
                  <li key={index} className="text-xs text-text">
                    {ref}
                  </li>
                ))}
              </ol>
            </section>
          )}
        </div>
      ) : !running ? (
        <p className="py-4 text-center text-sm text-text-muted">粘贴稿件后点击「检查引用」开始。</p>
      ) : null}
    </div>
  );
}
