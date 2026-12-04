/**
 * 完整性检查结果展示（7 种失败模式 M1-M7），供预检与终检阶段复用。
 */

import type { IntegrityCheckResult, ModeVerdictValue } from '../types';

const MODE_LABELS: Record<string, string> = {
  M1: '实现 bug 通过自审',
  M2: '引用幻觉',
  M3: '结果幻觉',
  M4: '捷径依赖',
  M5: 'bug 包装为洞察',
  M6: '方法论捏造',
  M7: '框架锁定',
};

const VERDICT_LABEL: Record<ModeVerdictValue, string> = {
  PASS: '通过',
  FAIL: '失败',
  SUSPECTED: '存疑',
};

const VERDICT_CLASS: Record<ModeVerdictValue, string> = {
  PASS: 'text-success',
  FAIL: 'text-error',
  SUSPECTED: 'text-primary',
};

export function IntegrityReport({ result }: { result: IntegrityCheckResult }) {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-3 text-sm">
        <span className={result.passed ? 'text-success' : 'text-error'}>
          {result.passed ? '检查通过' : `发现 ${result.failure_count} 项失败`}
        </span>
        {result.suspected_count > 0 && (
          <span className="text-primary">{result.suspected_count} 项存疑</span>
        )}
      </div>

      <ul className="space-y-2">
        {result.results.map((item) => (
          <li key={item.mode} className="rounded border border-border bg-surface p-3">
            <div className="flex items-center gap-2">
              <span className="rounded bg-bg px-1.5 py-0.5 text-xs font-mono text-text-muted">
                {item.mode}
              </span>
              <span className="text-sm font-medium text-text">
                {MODE_LABELS[item.mode] ?? item.mode}
              </span>
              <span className={`ml-auto text-xs font-medium ${VERDICT_CLASS[item.verdict]}`}>
                {VERDICT_LABEL[item.verdict]}
              </span>
            </div>
            {item.reasoning && (
              <p className="mt-2 whitespace-pre-wrap text-xs text-text-muted">{item.reasoning}</p>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
