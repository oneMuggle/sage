/**
 * 过程记录面板（定稿阶段）：从流水线持久化事实生成「论文创建过程记录」。
 *
 * - 「生成过程记录」→ GET /research-pipeline/{id}/process-record（确定性，不调 LLM）：
 *   阶段过程日志 + 修订/审稿轨迹 + 产物链 + 时间线 + Markdown；
 * - 「生成 AI 自省摘要」→ POST（with_reflection=true，LLM 严格 JSON）并登记产物
 *   finalize/process_record；
 * - 「下载 .md」本地生成文件。
 */

import { useEffect, useRef, useState } from 'react';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { Markdown } from '../../../widgets/markdown/Markdown';
import type { ProcessRecordView } from '../types';

interface ProcessRecordPanelProps {
  projectId: string;
}

export function ProcessRecordPanel({ projectId }: ProcessRecordPanelProps) {
  const [record, setRecord] = useState<ProcessRecordView | null>(null);
  const [busy, setBusy] = useState<'record' | 'reflection' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const artifactRecordedRef = useRef(false);

  // 切换项目时清空陈旧记录 / 错误（重置流水线时父组件用 key 重挂载本面板）。
  useEffect(() => {
    setRecord(null);
    setError(null);
    setBusy(null);
    artifactRecordedRef.current = false;
  }, [projectId]);

  const loadRecord = async () => {
    if (busy) return;
    setBusy('record');
    setError(null);
    try {
      setRecord(await researchPipelineApi.getProcessRecord(projectId));
    } catch (err) {
      setRecord(null);
      setError(err instanceof Error ? err.message : '生成过程记录失败');
    } finally {
      setBusy(null);
    }
  };

  const generateReflection = async () => {
    if (busy) return;
    setBusy('reflection');
    setError(null);
    try {
      const next = await researchPipelineApi.generateProcessRecord(projectId, true);
      setRecord(next);
      if (!artifactRecordedRef.current) {
        artifactRecordedRef.current = true;
        researchPipelineApi
          .recordArtifact(projectId, {
            stage: 'finalize',
            kind: 'process_record',
            metadata: {
              with_reflection: true,
              generated_at: next.generated_at,
              stages_visited: next.statistics.stages_visited,
              checkpoints_total: next.statistics.checkpoints_total,
            },
          })
          .catch(() => {
            artifactRecordedRef.current = false;
          });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '生成 AI 自省摘要失败');
    } finally {
      setBusy(null);
    }
  };

  const downloadMarkdown = () => {
    if (!record) return;
    const blob = new Blob([record.markdown], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `process-record-${projectId.slice(0, 8)}.md`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const stats = record?.statistics ?? null;

  return (
    <div className="rounded border border-border bg-surface p-3">
      <div className="flex items-center gap-2">
        <span className="text-xs font-medium text-text">过程记录</span>
        {record && (
          <span className="text-xs text-text-muted">
            已生成 · checkpoint {stats?.checkpoints_total ?? 0} · 审稿报告{' '}
            {stats?.review_reports ?? 0} · 产物 {stats?.artifacts_total ?? 0}
          </span>
        )}
        {record?.reflection && (
          <span className="rounded bg-success/10 px-1.5 py-0.5 text-xs text-success">
            已含 AI 自省摘要
          </span>
        )}
        <span className="ml-auto flex items-center gap-1.5">
          {record ? (
            <>
              <button
                type="button"
                className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
                onClick={() => void loadRecord()}
                disabled={busy !== null}
              >
                {busy === 'record' ? '生成中...' : '重新生成过程记录'}
              </button>
              <button
                type="button"
                className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
                onClick={() => void generateReflection()}
                disabled={busy !== null}
              >
                {busy === 'reflection' ? '生成中...' : '生成 AI 自省摘要'}
              </button>
              <button
                type="button"
                className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover"
                onClick={downloadMarkdown}
              >
                下载 .md
              </button>
            </>
          ) : (
            <button
              type="button"
              className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
              onClick={() => void loadRecord()}
              disabled={busy !== null}
            >
              {busy === 'record' ? '生成中...' : '生成过程记录'}
            </button>
          )}
        </span>
      </div>
      {error && (
        <p className="mt-2 rounded border border-error/30 bg-error/5 p-2 text-xs text-error">
          {error}
        </p>
      )}
      {record ? (
        <div className="mt-2 max-h-[40vh] overflow-y-auto rounded border border-border bg-bg p-3">
          <Markdown content={record.markdown} tier="minimal" />
        </div>
      ) : (
        <p className="mt-1 text-xs text-text-muted">
          从流水线的 checkpoint、产物链与审稿/完整性报告生成论文创建过程记录（含修订轨迹与可选 AI
          自省摘要）。
        </p>
      )}
    </div>
  );
}
