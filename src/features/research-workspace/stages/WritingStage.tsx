/**
 * 写作阶段（第 4 阶段）：分节写作工作台 + 本地草稿回退。
 *
 * - 启动探测后端写作能力（listTemplates）；不可用（如 win7 无 research_writing
 *   后端）→ 回退本地 Markdown 编辑器，保证功能降级而非报错。
 * - 可用时渲染 WritingWorkspace：会话 → 大纲 → 分节生成/引用核验/确认 → 汇编。
 * - StageGateBar：session 状态为 assembled 才允许推进（可跳过）。
 */

import { memo, useEffect, useState } from 'react';

import { projectApi } from '../../../shared/api/projectApi';
import { researchWritingApi } from '../../../shared/api/researchWritingApi';
import { DraftImportDialog } from '../components/DraftImportDialog';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { LegacyDraftEditor } from '../components/writing/LegacyDraftEditor';
import { WritingWorkspace } from '../components/writing/WritingWorkspace';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

type WritingMode = 'probing' | 'backend' | 'legacy';

export const WritingStage = memo(function WritingStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const [mode, setMode] = useState<WritingMode>('probing');
  const [workspacePath, setWorkspacePath] = useState<string | null>(null);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const [sessionStatus, setSessionStatus] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setMode('probing');
    setWorkspacePath(null);
    setWorkspaceError(null);
    setSessionStatus(null);
    if (!activeProjectId) return;

    (async () => {
      try {
        // 能力探测：后端写作路由存在且模板可读。
        await researchWritingApi.listTemplates();
      } catch {
        if (!cancelled) setMode('legacy');
        return;
      }
      try {
        const path = await projectApi.getLocation(activeProjectId);
        if (!cancelled) {
          setWorkspacePath(path);
          setMode('backend');
        }
      } catch (err) {
        if (!cancelled) {
          setWorkspaceError(err instanceof Error ? err.message : '无法解析项目工作区路径');
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  const assembled = sessionStatus === 'assembled';

  return (
    <StageShell
      title="论文写作"
      description="分节写作：生成大纲、逐节写作与引用核验、汇编成稿。"
      actions={
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover"
          onClick={() => setImportOpen(true)}
        >
          导入已有稿件
        </button>
      }
    >
      {mode === 'probing' ? (
        <p className="py-6 text-center text-sm text-text-muted">正在检测后端写作能力…</p>
      ) : mode === 'legacy' ? (
        <LegacyDraftEditor />
      ) : workspaceError ? (
        <div className="p-4">
          <p className="rounded border border-error/30 bg-error/5 p-3 text-sm text-error">
            {workspaceError}
          </p>
        </div>
      ) : workspacePath && activeProjectId ? (
        <WritingWorkspace
          key={reloadKey}
          workspacePath={workspacePath}
          projectId={activeProjectId}
          onStatusChange={setSessionStatus}
        />
      ) : (
        <p className="py-6 text-center text-sm text-text-muted">正在解析项目工作区…</p>
      )}
      <StageGateBar
        confirmLabel="确认写作完成，进入完整性自检"
        disabledReason={
          mode === 'backend' && !assembled
            ? `写作未完成：${sessionStatus ?? '尚未创建写作会话'}（可先跳过本阶段）`
            : null
        }
      />
      <DraftImportDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={() => setReloadKey((key) => key + 1)}
      />
    </StageShell>
  );
});
