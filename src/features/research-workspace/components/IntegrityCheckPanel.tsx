/**
 * 完整性检查阶段共用面板（预检 / 终检）。
 *
 * 运行 researchPipelineApi.integrityCheck，展示 M1-M7 结果，
 * 并按 integrity_passed 推进流水线（预检失败回写作，终检失败回修订）。
 */

import { useState } from 'react';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { IntegrityCheckResult } from '../types';

import { DraftImportDialog } from './DraftImportDialog';
import { IntegrityReport } from './IntegrityReport';
import { StageGateBar } from './StageGateBar';
import { StageShell } from './StageShell';

interface IntegrityCheckPanelProps {
  stage: 'pre_integrity' | 'post_integrity';
  title: string;
  description: string;
  nextLabel: string;
}

export function IntegrityCheckPanel({
  stage,
  title,
  description,
  nextLabel,
}: IntegrityCheckPanelProps) {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const draft = useResearchWorkspaceStore((s) => s.draft);
  const [result, setResult] = useState<IntegrityCheckResult | null>(null);
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [overridingMode, setOverridingMode] = useState<string | null>(null);

  const hasDraft = draft.trim().length > 0;

  const runCheck = async () => {
    if (!activeProjectId || !hasDraft || running) return;
    setRunning(true);
    setRunError(null);
    try {
      setResult(await researchPipelineApi.integrityCheck(activeProjectId, draft, stage));
    } catch (err) {
      setRunError(err instanceof Error ? err.message : '完整性检查失败');
    } finally {
      setRunning(false);
    }
  };

  const handleOverride = async (
    mode: string,
    action: 'override_with_reason' | 'accept_insufficient',
    reason: string,
  ) => {
    if (!activeProjectId || !result?.report_id || overridingMode) return;
    setOverridingMode(mode);
    setRunError(null);
    try {
      setResult(
        await researchPipelineApi.overrideIntegrityCheck(
          activeProjectId,
          result.report_id,
          mode,
          action,
          reason,
        ),
      );
    } catch (err) {
      setRunError(err instanceof Error ? err.message : '裁定提交失败');
    } finally {
      setOverridingMode(null);
    }
  };

  const actions = (
    <button
      className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
      onClick={() => void runCheck()}
      disabled={!hasDraft || running}
    >
      {running ? '检查中...' : result ? '重新检查' : '运行检查'}
    </button>
  );

  return (
    <StageShell title={title} description={description} actions={actions}>
      <div className="flex-1 overflow-y-auto p-4">
        {!hasDraft && (
          <p className="mb-3 rounded bg-bg-hover p-3 text-sm text-text-muted">
            稿件为空。请先在「论文写作」阶段撰写内容，或
            <button className="mx-1 text-primary underline" onClick={() => setImportOpen(true)}>
              导入已有稿件
            </button>
            ，再运行完整性检查。
          </p>
        )}
        {runError && (
          <p className="mb-3 rounded border border-error/30 bg-error/5 p-2 text-sm text-error">
            {runError}
          </p>
        )}
        {result ? (
          <>
            <IntegrityReport
              result={result}
              onOverride={(mode, action, reason) => void handleOverride(mode, action, reason)}
              overridingMode={overridingMode}
            />
            {result.grounding ? (
              <p
                className={`mt-2 text-xs ${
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
            {!result.passed && (
              <p className="mt-4 text-xs text-text-muted">
                未通过时可继续推进：预检将回到「论文写作」，终检将回到「修订教练」。
              </p>
            )}
          </>
        ) : (
          <p className="py-6 text-center text-sm text-text-muted">
            {running ? '正在运行 7 模式检查...' : '点击「运行检查」开始。'}
          </p>
        )}
      </div>
      <StageGateBar
        confirmLabel={nextLabel}
        integrityPassed={result?.passed ?? false}
        disabledReason={result ? null : '请先运行检查'}
      />
      <DraftImportDialog open={importOpen} onClose={() => setImportOpen(false)} />
    </StageShell>
  );
}
