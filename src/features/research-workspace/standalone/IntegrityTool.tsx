/**
 * 单环节工具：7 模式完整性检查（M1-M7）。
 *
 * 直接调用 research-pipeline/standalone/integrity-check（不依赖流水线状态）；
 * 关联项目时用其文献池做引用接地。
 */

import { useState } from 'react';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { IntegrityReport } from '../components/IntegrityReport';
import type { IntegrityCheckResult } from '../types';

import { StandaloneDraftInput } from './StandaloneDraftInput';

export function IntegrityTool({ projectId }: { projectId: string | null }) {
  const [draft, setDraft] = useState('');
  const [result, setResult] = useState<IntegrityCheckResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!draft.trim() || running) return;
    setRunning(true);
    setError(null);
    try {
      setResult(await researchPipelineApi.standaloneIntegrityCheck(draft, { projectId }));
    } catch (err) {
      setError(err instanceof Error ? err.message : '完整性检查失败');
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">完整性检查</h2>
          <p className="mt-0.5 text-xs text-text-muted">
            检查 7 种 AI 科研失败模式（M1-M7）。关联项目时用其文献池校验引用接地。
          </p>
        </div>
        <button
          className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void run()}
          disabled={!draft.trim() || running}
        >
          {running ? '检查中...' : result ? '重新检查' : '运行检查'}
        </button>
      </div>
      <StandaloneDraftInput value={draft} onChange={setDraft} disabled={running} />
      {error && (
        <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">{error}</p>
      )}
      {result ? (
        <>
          <IntegrityReport result={result} />
          {result.grounding ? (
            <p
              className={`text-xs ${
                result.grounding.unknown_keys.length > 0 ? 'text-error' : 'text-text-muted'
              }`}
            >
              {result.grounding.checked
                ? `引用接地：对照文献池 ${result.grounding.paper_count} 篇${
                    result.grounding.unknown_keys.length > 0
                      ? `，未知引用：${result.grounding.unknown_keys.join(', ')}`
                      : '，全部引用可解析'
                  }`
                : '引用接地：未执行'}
            </p>
          ) : null}
        </>
      ) : !running ? (
        <p className="py-4 text-center text-sm text-text-muted">粘贴稿件后点击「运行检查」开始。</p>
      ) : null}
    </div>
  );
}
