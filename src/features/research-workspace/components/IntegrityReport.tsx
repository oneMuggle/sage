/**
 * 完整性检查结果展示（7 种失败模式 M1-M7），供预检与终检阶段复用。
 *
 * 阻塞项（SUSPECTED / INSUFFICIENT_EVIDENCE）默认不视为通过：
 * 传入 onOverride 时每项可填写理由记录人工裁定（override_with_reason；
 * INSUFFICIENT_EVIDENCE 还可用 accept_insufficient）。
 */

import { useState } from 'react';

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
  INSUFFICIENT_EVIDENCE: '材料不足',
};

const VERDICT_CLASS: Record<ModeVerdictValue, string> = {
  PASS: 'text-success',
  FAIL: 'text-error',
  SUSPECTED: 'text-primary',
  INSUFFICIENT_EVIDENCE: 'text-warning',
};

const ACTION_LABELS: Record<string, string> = {
  fix: '回炉修改',
  override_with_reason: '已复核接受',
  accept_insufficient: '接受材料不足',
};

export type OverrideSubmitAction = 'override_with_reason' | 'accept_insufficient';

interface IntegrityReportProps {
  result: IntegrityCheckResult;
  onOverride?: (mode: string, action: OverrideSubmitAction, reason: string) => void;
  overridingMode?: string | null;
}

export function IntegrityReport({ result, onOverride, overridingMode }: IntegrityReportProps) {
  const [reasonByMode, setReasonByMode] = useState<Record<string, string>>({});
  const overrides = result.overrides ?? [];
  const pendingCount = result.pending_count ?? 0;

  const latestOverrideFor = (mode: string) => {
    for (let index = overrides.length - 1; index >= 0; index -= 1) {
      if (overrides[index].mode === mode) {
        return overrides[index];
      }
    }
    return null;
  };

  const headerText = result.passed
    ? '检查通过'
    : result.failure_count > 0
      ? `发现 ${result.failure_count} 项失败`
      : pendingCount > 0
        ? `有 ${pendingCount} 项待人工裁定`
        : '未通过';

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-3 text-sm">
        <span className={result.passed ? 'text-success' : 'text-error'}>{headerText}</span>
        {result.suspected_count > 0 && (
          <span className="text-primary">{result.suspected_count} 项存疑</span>
        )}
        {(result.insufficient_count ?? 0) > 0 && (
          <span className="text-warning">{result.insufficient_count} 项材料不足</span>
        )}
        {result.pending_count !== undefined && pendingCount > 0 && !result.passed && (
          <span className="text-text-muted">待裁定 {pendingCount} 项</span>
        )}
      </div>

      <ul className="space-y-2">
        {result.results.map((item) => {
          const latest = latestOverrideFor(item.mode);
          const actionable =
            onOverride !== undefined &&
            (item.verdict === 'SUSPECTED' || item.verdict === 'INSUFFICIENT_EVIDENCE');
          return (
            <li key={item.mode} className="rounded border border-border bg-surface p-3">
              <div className="flex items-center gap-2">
                <span className="rounded bg-bg px-1.5 py-0.5 text-xs font-mono text-text-muted">
                  {item.mode}
                </span>
                <span className="text-sm font-medium text-text">
                  {MODE_LABELS[item.mode] ?? item.mode}
                </span>
                <span className={`ml-auto text-xs font-medium ${VERDICT_CLASS[item.verdict]}`}>
                  {VERDICT_LABEL[item.verdict] ?? item.verdict}
                </span>
              </div>
              {item.reasoning && (
                <p className="mt-2 whitespace-pre-wrap text-xs text-text-muted">{item.reasoning}</p>
              )}
              {latest && (
                <p className="mt-2 text-xs text-text-muted">
                  已裁定（{ACTION_LABELS[latest.action] ?? latest.action}）：{latest.reason || '—'}
                </p>
              )}
              {actionable && (
                <div className="mt-2 flex items-center gap-2">
                  <input
                    className="flex-1 rounded border border-border bg-bg px-2 py-1 text-xs text-text"
                    placeholder="填写裁定理由（必填）"
                    value={reasonByMode[item.mode] ?? ''}
                    onChange={(event) =>
                      setReasonByMode((prev) => ({ ...prev, [item.mode]: event.target.value }))
                    }
                  />
                  <button
                    className="rounded border border-border px-2 py-0.5 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
                    disabled={
                      !(reasonByMode[item.mode] ?? '').trim() || overridingMode === item.mode
                    }
                    onClick={() => {
                      const reason = (reasonByMode[item.mode] ?? '').trim();
                      if (!reason || !onOverride) return;
                      onOverride(item.mode, 'override_with_reason', reason);
                    }}
                  >
                    {overridingMode === item.mode ? '提交中...' : '记录裁定'}
                  </button>
                  {item.verdict === 'INSUFFICIENT_EVIDENCE' && (
                    <button
                      className="rounded border border-border px-2 py-0.5 text-xs text-text-muted hover:bg-bg-hover disabled:opacity-50"
                      disabled={
                        !(reasonByMode[item.mode] ?? '').trim() || overridingMode === item.mode
                      }
                      onClick={() => {
                        const reason = (reasonByMode[item.mode] ?? '').trim();
                        if (!reason || !onOverride) return;
                        onOverride(item.mode, 'accept_insufficient', reason);
                      }}
                    >
                      接受材料不足
                    </button>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
