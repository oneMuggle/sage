/**
 * 文献阶段（第 2 阶段）：文献调研运行 + 项目资料。
 *
 * 两个标签页：
 * - 调研运行：解析项目工作区 → 创建/选择 literature run，展示导航器「下一步」、
 *   范围确认、确定性阶段执行（assemble / gates / export）、状态/claims/护照展示。
 *   LLM 步骤由智能体按 next 指引执行，UI 提供「复制执行指令」。
 * - 项目资料：原项目资料库管理。
 *
 * 面板实现见 components/literature/{RunsPanel,MaterialsPanel}.tsx。
 */

import { memo, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import {
  literatureApi,
  type LiteratureCommandResult,
  type LiteraturePassportManifest,
  type LiteratureRunStatus,
  type LiteratureRunSummary,
  type LiteratureSite,
  type LiteratureStep,
} from '../../../shared/api/literatureApi';
import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { useStore } from '../../../shared/lib/store';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { MaterialsPanel } from '../components/literature/MaterialsPanel';
import { RunsPanel } from '../components/literature/RunsPanel';
import { isTerminalDone } from '../components/literature/literatureSteps';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

type TabValue = 'runs' | 'materials';

export const LiteratureStage = memo(function LiteratureStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const navigate = useNavigate();
  const [tab, setTab] = useState<TabValue>('runs');

  const [workspacePath, setWorkspacePath] = useState<string | null>(null);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);

  const [runs, setRuns] = useState<LiteratureRunSummary[]>([]);
  const [sites, setSites] = useState<LiteratureSite[]>([]);
  const [siteId, setSiteId] = useState('');
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [runStatus, setRunStatus] = useState<LiteratureRunStatus | null>(null);
  const [step, setStep] = useState<LiteratureStep | null>(null);
  const [scopeAnswer, setScopeAnswer] = useState('');
  const [newTopic, setNewTopic] = useState('');
  const [commandResult, setCommandResult] = useState<LiteratureCommandResult | null>(null);
  const [passport, setPassport] = useState<LiteraturePassportManifest | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copyHint, setCopyHint] = useState<string | null>(null);
  const [creatingSession, setCreatingSession] = useState(false);
  const [autoRunBusy, setAutoRunBusy] = useState(false);
  const [autoSteps, setAutoSteps] = useState(1);
  const runInChatPendingRef = useRef(false);

  useEffect(() => {
    let cancelled = false;
    setWorkspacePath(null);
    setWorkspaceError(null);
    setRuns([]);
    setSites([]);
    setSelectedRunId(null);
    setRunStatus(null);
    setStep(null);
    setPassport(null);
    setCommandResult(null);
    if (!activeProjectId) return;

    projectApi
      .getLocation(activeProjectId)
      .then(async (path) => {
        if (cancelled) return;
        setWorkspacePath(path);
        try {
          const [listed, siteList] = await Promise.all([
            literatureApi.listRuns(path),
            literatureApi.listSites(),
          ]);
          if (cancelled) return;
          setRuns(listed.runs);
          setSites(siteList.sites);
          setSiteId((prev) => prev || siteList.sites[0]?.id || '');
        } catch (err) {
          if (!cancelled) {
            setError(err instanceof Error ? err.message : '加载文献运行列表失败');
          }
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setWorkspaceError(err instanceof Error ? err.message : '无法解析项目工作区路径');
        }
      });

    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  const refreshRun = async (runId: string) => {
    if (!workspacePath) return;
    const [status, next] = await Promise.all([
      literatureApi.getRun(workspacePath, runId),
      literatureApi.nextStep(workspacePath, runId),
    ]);
    setRunStatus(status);
    setStep(next);
    setCommandResult(null);
    if (next.kind === 'user_step') {
      setScopeAnswer((prev) => prev || status.topic);
    }
  };

  const selectRun = (runId: string) => {
    if (!workspacePath || !runId) return;
    setSelectedRunId(runId);
    setError(null);
    setPassport(null);
    setBusy(true);
    refreshRun(runId)
      .catch((err) => setError(err instanceof Error ? err.message : '加载运行状态失败'))
      .finally(() => setBusy(false));
  };

  const refreshList = async (selectId?: string) => {
    if (!workspacePath) return;
    const listed = await literatureApi.listRuns(workspacePath);
    setRuns(listed.runs);
    if (selectId) selectRun(selectId);
  };

  const handleCreate = async () => {
    if (!workspacePath || !newTopic.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      const created = await literatureApi.createRun(
        workspacePath,
        newTopic.trim(),
        siteId || undefined,
      );
      setNewTopic('');
      await refreshList(created.run_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建调研运行失败');
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmScope = async () => {
    if (!workspacePath || !selectedRunId || !scopeAnswer.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await literatureApi.confirmScope(
        workspacePath,
        selectedRunId,
        scopeAnswer.trim(),
      );
      setStep(result.step);
      setRunStatus(await literatureApi.getRun(workspacePath, selectedRunId));
    } catch (err) {
      setError(err instanceof Error ? err.message : '确认范围失败');
    } finally {
      setBusy(false);
    }
  };

  const handleRunStage = async () => {
    if (!workspacePath || !selectedRunId || !step || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await literatureApi.runStage(workspacePath, selectedRunId, step.stage);
      await refreshRun(selectedRunId);
      // refreshRun 会清空旧的命令结果；本次结果需在刷新后写回以便展示。
      setCommandResult(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : '运行阶段失败');
    } finally {
      setBusy(false);
    }
  };

  const handlePassport = async () => {
    if (!workspacePath || !selectedRunId || busy) return;
    setBusy(true);
    setError(null);
    try {
      const manifest = await literatureApi.exportPassport(workspacePath, selectedRunId);
      setPassport(manifest);
      // 产物链：文献 run 与护照登记到流水线（失败静默，不阻塞主流程）。
      if (activeProjectId) {
        void researchPipelineApi
          .recordArtifact(activeProjectId, {
            stage: 'literature',
            kind: 'literature_run',
            path: selectedRunId,
            metadata: { topic: runStatus?.topic ?? '' },
          })
          .catch(() => {
            /* 静默 */
          });
        void researchPipelineApi
          .recordArtifact(activeProjectId, {
            stage: 'literature',
            kind: 'passport',
            path: manifest.paths.zip ?? manifest.paths.dir ?? '',
            metadata: { ...manifest.counts },
          })
          .catch(() => {
            /* 静默 */
          });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '生成护照失败');
    } finally {
      setBusy(false);
    }
  };

  const buildInstruction = (): string | null => {
    if (!workspacePath || !selectedRunId || !step) return null;
    return [
      '请使用 literature_pipeline 工具继续执行文献调研流水线。',
      `workspace: ${workspacePath}`,
      `run_id: ${selectedRunId}`,
      `当前步骤: ${step.title}（stage=${step.stage}）`,
      `流程：action=prepare（stage=${step.stage}）→ 按 provenance/${step.stage}/prompt.md`,
      '生成 result（{request_id, artifacts}）→ action=record。完成后刷新此处查看下一步。',
    ].join('\n');
  };

  const handleCopyInstruction = async () => {
    const instruction = buildInstruction();
    if (!instruction) return;
    try {
      await navigator.clipboard.writeText(instruction);
      setCopyHint('执行指令已复制');
    } catch {
      setCopyHint('复制失败，请手动复制下方指令');
    }
  };

  const handleRunInChat = async () => {
    const instruction = buildInstruction();
    if (!instruction || !activeProjectId || runInChatPendingRef.current) return;
    runInChatPendingRef.current = true;
    setCreatingSession(true);
    setError(null);
    try {
      const { session } = await projectApi.createSession(activeProjectId);
      const store = useStore.getState();
      store.addSession(session);
      store.setCurrentSessionId(session.id);
      navigate('/chat', { state: { pendingMessage: instruction } });
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建会话失败');
    } finally {
      runInChatPendingRef.current = false;
      setCreatingSession(false);
    }
  };

  const handleAutoRun = async () => {
    if (!workspacePath || !selectedRunId || autoRunBusy) return;
    setAutoRunBusy(true);
    setError(null);
    try {
      const result = await literatureApi.autoRun(workspacePath, selectedRunId, autoSteps);
      await refreshRun(selectedRunId);
      const failed = result.steps.find((s) => !s.ok);
      if (failed) {
        setError(
          `自动执行失败（${failed.stage}）：${failed.code}${failed.error ? ` — ${failed.error}` : ''}`,
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '自动执行失败');
    } finally {
      setAutoRunBusy(false);
    }
  };

  const tabs = (
    <div className="flex rounded border border-border">
      <button
        className={`px-2 py-1 text-xs ${
          tab === 'runs' ? 'bg-primary/10 text-primary' : 'text-text-muted hover:bg-bg-hover'
        }`}
        onClick={() => setTab('runs')}
      >
        调研运行
      </button>
      <button
        className={`px-2 py-1 text-xs ${
          tab === 'materials' ? 'bg-primary/10 text-primary' : 'text-text-muted hover:bg-bg-hover'
        }`}
        onClick={() => setTab('materials')}
      >
        项目资料
      </button>
    </div>
  );

  return (
    <StageShell
      title="文献调研"
      description="创建文献调研运行，按导航器逐步推进检索/证据/成稿，或管理注入上下文用的项目资料。"
      actions={
        <>
          {tabs}
          {tab === 'runs' && workspacePath ? (
            <span className="max-w-48 truncate text-xs text-text-muted" title={workspacePath}>
              {workspacePath}
            </span>
          ) : null}
        </>
      }
    >
      {tab === 'materials' ? (
        <MaterialsPanel />
      ) : workspaceError ? (
        <div className="p-4">
          <p className="rounded border border-error/30 bg-error/5 p-3 text-sm text-error">
            {workspaceError}
          </p>
        </div>
      ) : !workspacePath ? (
        <p className="py-6 text-center text-sm text-text-muted">正在解析项目工作区…</p>
      ) : (
        <RunsPanel
          workspacePath={workspacePath}
          runs={runs}
          sites={sites}
          siteId={siteId}
          selectedRunId={selectedRunId}
          runStatus={runStatus}
          step={step}
          scopeAnswer={scopeAnswer}
          newTopic={newTopic}
          commandResult={commandResult}
          passport={passport}
          busy={busy}
          error={error}
          copyHint={copyHint}
          onSiteChange={setSiteId}
          onNewTopicChange={setNewTopic}
          onCreate={handleCreate}
          onSelect={selectRun}
          onRefresh={() => (selectedRunId ? selectRun(selectedRunId) : refreshList())}
          onScopeAnswerChange={setScopeAnswer}
          onConfirmScope={handleConfirmScope}
          onRunStage={handleRunStage}
          onPassport={handlePassport}
          onCopyInstruction={handleCopyInstruction}
          onRunInChat={activeProjectId ? handleRunInChat : undefined}
          runInChatBusy={creatingSession}
          onAutoRun={handleAutoRun}
          autoRunBusy={autoRunBusy}
          autoRunSteps={autoSteps}
          onAutoRunStepsChange={setAutoSteps}
        />
      )}
      <StageGateBar
        confirmLabel="确认文献调研，进入规划阶段"
        disabledReason={
          isTerminalDone(step)
            ? null
            : step
              ? `文献流水线尚未完成：${step.title}`
              : '尚未选择文献调研运行（可先跳过本阶段）'
        }
      />
    </StageShell>
  );
});
