/**
 * 单环节工具：双语摘要。
 *
 * 从稿件草稿独立撰写中英文两版摘要 + 关键词（非逐字翻译、结构对齐、摘要不含引用）。
 */

import { useState } from 'react';

import {
  researchWritingApi,
  type BilingualAbstractView,
} from '../../../shared/api/researchWritingApi';
import { BilingualAbstractRenderer } from '../components/writing/BilingualAbstractRenderer';

import { StandaloneDraftInput } from './StandaloneDraftInput';

export function BilingualAbstractTool() {
  const [draft, setDraft] = useState('');
  const [result, setResult] = useState<BilingualAbstractView | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!draft.trim() || running) return;
    setRunning(true);
    setError(null);
    try {
      setResult(await researchWritingApi.standaloneBilingualAbstract({ draft }));
    } catch (err) {
      setError(err instanceof Error ? err.message : '双语摘要生成失败');
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">双语摘要</h2>
          <p className="mt-0.5 text-xs text-text-muted">
            从稿件草稿独立撰写中英文两版摘要与关键词（非逐字翻译，结构对齐，摘要不含引用）。
          </p>
        </div>
        <button
          className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void run()}
          disabled={!draft.trim() || running}
        >
          {running ? '生成中...' : result ? '重新生成' : '生成摘要'}
        </button>
      </div>
      <StandaloneDraftInput value={draft} onChange={setDraft} disabled={running} />
      {error && (
        <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">{error}</p>
      )}
      {result ? (
        <div className="rounded border border-border bg-surface p-3">
          <BilingualAbstractRenderer abstract={result} />
        </div>
      ) : !running ? (
        <p className="py-4 text-center text-sm text-text-muted">粘贴稿件后点击「生成摘要」开始。</p>
      ) : null}
    </div>
  );
}
