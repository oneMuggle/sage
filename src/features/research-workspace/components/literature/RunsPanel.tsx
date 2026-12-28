/**
 * 文献调研运行面板：运行选择/新建、状态卡、导航器「下一步」卡片。
 *
 * 由 LiteratureStage 使用；命令步在 UI 内执行，LLM 步骤展示执行指引。
 */

import type {
  LiteratureCommandResult,
  LiteraturePassportManifest,
  LiteratureRunStatus,
  LiteratureRunSummary,
  LiteratureSite,
  LiteratureStep,
} from '../../../../shared/api/literatureApi';

import { PrismaPanel } from './PrismaPanel';
import { isTerminalDone } from './literatureSteps';

const RUN_STATUS_LABEL: Record<string, string> = {
  active: '进行中',
  completed: '已完成',
  completed_degraded: '降级完成',
  failed: '失败',
  abandoned: '已放弃',
};

const TERMINAL_LABEL: Record<string, string> = {
  done: '流水线完成',
  completed_degraded: '流水线降级完成（部分门禁未通过）',
  failed: '流水线失败',
  do_not_generate: '该素材不应生成综述',
  legacy_unsupported: '旧版运行目录，本内核不接管',
};

interface RunsPanelProps {
  workspacePath: string;
  runs: LiteratureRunSummary[];
  sites: LiteratureSite[];
  siteId: string;
  selectedRunId: string | null;
  runStatus: LiteratureRunStatus | null;
  step: LiteratureStep | null;
  scopeAnswer: string;
  newTopic: string;
  commandResult: LiteratureCommandResult | null;
  passport: LiteraturePassportManifest | null;
  busy: boolean;
  error: string | null;
  copyHint: string | null;
  onSiteChange: (siteId: string) => void;
  onNewTopicChange: (value: string) => void;
  onCreate: () => void;
  onSelect: (runId: string) => void;
  onRefresh: () => void;
  onScopeAnswerChange: (value: string) => void;
  onConfirmScope: () => void;
  onRunStage: () => void;
  onPassport: () => void;
  onCopyInstruction: () => void;
  /** 一键创建绑定当前项目的会话并携带执行指令跳转到对话页（可选）。 */
  onRunInChat?: () => void;
  /** 会话创建中（禁用「在对话中执行」防重复点击）。 */
  runInChatBusy?: boolean;
  /** 后端自动执行当前 LLM 步骤（next_step 驱动，调用 /auto；可选）。 */
  onAutoRun?: () => void;
  /** 自动执行中（禁用「自动执行」防重复点击）。 */
  autoRunBusy?: boolean;
  /** 自动推进步数（1–8，默认 1）。 */
  autoRunSteps?: number;
  onAutoRunStepsChange?: (steps: number) => void;
}

export function RunsPanel({
  workspacePath,
  runs,
  sites,
  siteId,
  selectedRunId,
  runStatus,
  step,
  scopeAnswer,
  newTopic,
  commandResult,
  passport,
  busy,
  error,
  copyHint,
  onSiteChange,
  onNewTopicChange,
  onCreate,
  onSelect,
  onRefresh,
  onScopeAnswerChange,
  onConfirmScope,
  onRunStage,
  onPassport,
  onCopyInstruction,
  onRunInChat,
  runInChatBusy,
  onAutoRun,
  autoRunBusy,
  autoRunSteps,
  onAutoRunStepsChange,
}: RunsPanelProps) {
  return (
    <div className="flex-1 overflow-y-auto px-4 py-3">
      {error && (
        <p className="mb-3 rounded border border-error/30 bg-error/5 p-2 text-sm text-error">
          {error}
        </p>
      )}

      <div className="mb-3 flex items-center gap-2">
        <select
          aria-label="选择调研运行"
          className="w-64 rounded border border-border bg-surface px-2 py-1 text-sm text-text"
          value={selectedRunId ?? ''}
          onChange={(e) => onSelect(e.target.value)}
        >
          <option value="">{runs.length === 0 ? '暂无调研运行' : '选择调研运行…'}</option>
          {runs.map((run) => (
            <option key={run.run_id} value={run.run_id}>
              {run.topic}（{RUN_STATUS_LABEL[run.status] ?? run.status}）
            </option>
          ))}
        </select>
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={onRefresh}
          disabled={busy || !selectedRunId}
        >
          刷新
        </button>
        <div className="ml-auto flex items-center gap-2">
          {sites.length > 0 ? (
            <select
              aria-label="检索站点"
              className="rounded border border-border bg-surface px-2 py-1 text-sm text-text"
              value={siteId}
              onChange={(e) => onSiteChange(e.target.value)}
            >
              {sites.map((site) => (
                <option key={site.id} value={site.id}>
                  {site.name}
                </option>
              ))}
            </select>
          ) : (
            <span className="text-xs text-text-muted">
              未配置站点 profile（~/.sage/literature_sites）
            </span>
          )}
          <input
            className="w-56 rounded border border-border bg-surface px-2 py-1 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
            placeholder="新运行主题，如：LLM 幻觉检测综述"
            value={newTopic}
            onChange={(e) => onNewTopicChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                onCreate();
              }
            }}
          />
          <button
            className="rounded bg-primary px-2 py-1 text-xs text-white disabled:opacity-50"
            onClick={onCreate}
            disabled={busy || !newTopic.trim() || !siteId}
          >
            新建调研
          </button>
        </div>
      </div>

      {!selectedRunId ? (
        <p className="py-8 text-center text-sm text-text-muted">
          选择一个调研运行查看进度，或输入主题新建。
        </p>
      ) : (
        <div className="flex flex-col gap-3">
          {runStatus && <RunStatusCard status={runStatus} />}
          {step && (
            <StepCard
              step={step}
              scopeAnswer={scopeAnswer}
              commandResult={commandResult}
              passport={passport}
              busy={busy}
              copyHint={copyHint}
              onScopeAnswerChange={onScopeAnswerChange}
              onConfirmScope={onConfirmScope}
              onRunStage={onRunStage}
              onPassport={onPassport}
              onCopyInstruction={onCopyInstruction}
              onRunInChat={onRunInChat}
              runInChatBusy={runInChatBusy}
              onAutoRun={onAutoRun}
              autoRunBusy={autoRunBusy}
              autoRunSteps={autoRunSteps}
              onAutoRunStepsChange={onAutoRunStepsChange}
            />
          )}
          <PrismaPanel workspacePath={workspacePath} runId={selectedRunId} />
        </div>
      )}
    </div>
  );
}

function RunStatusCard({ status }: { status: LiteratureRunStatus }) {
  const flags = [
    ['检索日志', status.queries > 0],
    ['文献池', status.papers > 0],
    ['证据', status.evidence > 0],
    ['claims', status.claims > 0],
    ['核验', status.has_verification],
    ['元数据核验', status.has_metadata_verification],
    ['账本', status.has_ledger],
    ['核验报告', status.has_verification_report],
  ] as const;
  return (
    <div className="rounded border border-border bg-surface p-3">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-sm font-medium text-text">{status.topic}</span>
        <span className="rounded bg-bg-hover px-1.5 py-0.5 text-xs text-text-muted">
          {RUN_STATUS_LABEL[status.status] ?? status.status}
        </span>
        {status.status === 'completed_degraded' && (
          <span className="text-xs text-error">降级完成：部分门禁未通过</span>
        )}
      </div>
      <div className="flex flex-wrap gap-2 text-xs text-text-muted">
        <span>检索 {status.queries}</span>
        <span>文献 {status.papers}</span>
        <span>证据 {status.evidence}</span>
        <span>claims {status.claims}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-2 text-xs">
        {flags.map(([label, ok]) => (
          <span key={label} className={ok ? 'text-success' : 'text-text-muted'}>
            {ok ? '✓' : '·'} {label}
          </span>
        ))}
      </div>
    </div>
  );
}

interface StepCardProps {
  step: LiteratureStep;
  scopeAnswer: string;
  commandResult: LiteratureCommandResult | null;
  passport: LiteraturePassportManifest | null;
  busy: boolean;
  copyHint: string | null;
  onScopeAnswerChange: (value: string) => void;
  onConfirmScope: () => void;
  onRunStage: () => void;
  onPassport: () => void;
  onCopyInstruction: () => void;
  onRunInChat?: () => void;
  runInChatBusy?: boolean;
  onAutoRun?: () => void;
  autoRunBusy?: boolean;
  autoRunSteps?: number;
  onAutoRunStepsChange?: (steps: number) => void;
}

function StepCard({
  step,
  scopeAnswer,
  commandResult,
  passport,
  busy,
  copyHint,
  onScopeAnswerChange,
  onConfirmScope,
  onRunStage,
  onPassport,
  onCopyInstruction,
  onRunInChat,
  runInChatBusy,
  onAutoRun,
  autoRunBusy,
  autoRunSteps,
  onAutoRunStepsChange,
}: StepCardProps) {
  return (
    <div className="rounded border border-border bg-surface p-3">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-sm font-medium text-text">{step.title}</span>
        <span className="rounded bg-bg-hover px-1.5 py-0.5 text-xs text-text-muted">
          {step.stage}
        </span>
        {step.recovery_budget > 0 && (
          <span className="text-xs text-text-muted">
            恢复预算 {step.recovery_used}/{step.recovery_budget}
          </span>
        )}
      </div>

      {step.needs_work.length > 0 && (
        <ul className="mb-2 space-y-1">
          {step.needs_work.map((finding) => (
            <li key={finding.code} className="text-xs text-error">
              [{finding.code}] {finding.message}
            </li>
          ))}
        </ul>
      )}

      {step.kind === 'user_step' && (
        <div className="flex flex-col gap-2">
          <textarea
            className="h-20 w-full resize-none rounded border border-border bg-bg p-2 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
            placeholder="确认调研范围（纳入/排除标准、目标成果）…"
            value={scopeAnswer}
            onChange={(e) => onScopeAnswerChange(e.target.value)}
            disabled={busy}
          />
          <button
            className="self-end rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
            onClick={onConfirmScope}
            disabled={busy || !scopeAnswer.trim()}
          >
            确认范围
          </button>
        </div>
      )}

      {step.kind === 'llm_step' && (
        <div className="flex flex-col gap-2 text-xs text-text-muted">
          {step.prompt_path && <span>提示词：{step.prompt_path}</span>}
          {step.input_paths.length > 0 && <span>输入：{step.input_paths.join('、')}</span>}
          {step.output_path && <span>输出：{step.output_path}</span>}
          <div className="flex items-center gap-2">
            {onAutoRun && (
              <>
                <select
                  aria-label="自动推进步数"
                  className="rounded border border-border bg-bg px-1 py-0.5 text-xs text-text"
                  value={autoRunSteps ?? 1}
                  onChange={(e) => onAutoRunStepsChange?.(Number(e.target.value))}
                  disabled={autoRunBusy}
                  title="连续自动推进的步数（1–8）"
                >
                  {[1, 2, 4, 8].map((n) => (
                    <option key={n} value={n}>
                      {n} 步
                    </option>
                  ))}
                </select>
                <button
                  className="rounded bg-primary px-2 py-1 text-xs text-white hover:opacity-90 disabled:opacity-50"
                  onClick={onAutoRun}
                  disabled={autoRunBusy}
                >
                  {autoRunBusy ? '执行中...' : '自动执行'}
                </button>
              </>
            )}
            {onRunInChat && (
              <button
                className="rounded bg-primary px-2 py-1 text-xs text-white hover:opacity-90 disabled:opacity-50"
                onClick={onRunInChat}
                disabled={runInChatBusy}
              >
                {runInChatBusy ? '创建中...' : '在对话中执行'}
              </button>
            )}
            <button
              className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover"
              onClick={onCopyInstruction}
            >
              复制执行指令
            </button>
            {copyHint && <span className="text-xs text-success">{copyHint}</span>}
          </div>
          <p>
            该步骤由智能体执行：「自动执行」由后端直接调用模型完成本步（需已在设置中配置模型）；
            也可点击「在对话中执行」创建绑定当前项目的会话并自动发送指令，或复制指令到已有对话。
          </p>
        </div>
      )}

      {step.kind === 'command' && (
        <div className="flex flex-col gap-2">
          <button
            className="self-start rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
            onClick={onRunStage}
            disabled={busy}
          >
            {busy ? '执行中...' : '运行本阶段'}
          </button>
          {commandResult && (
            <div className="rounded border border-border bg-bg p-2 text-xs">
              <p className={commandResult.ok ? 'text-success' : 'text-error'}>
                {commandResult.ok ? '执行成功' : '执行未通过'}
                {commandResult.degraded ? '（已降级）' : ''}
              </p>
              {commandResult.artifacts.length > 0 && (
                <p className="mt-1 text-text-muted">产物：{commandResult.artifacts.join('、')}</p>
              )}
              {commandResult.errors.map((message, index) => (
                <p key={index} className="mt-1 text-error">
                  {message}
                </p>
              ))}
              {commandResult.warnings.map((message, index) => (
                <p key={index} className="mt-1 text-text-muted">
                  {message}
                </p>
              ))}
            </div>
          )}
        </div>
      )}

      {step.kind === 'terminal' && (
        <div className="flex flex-col gap-2">
          <p className="text-sm text-text">
            {TERMINAL_LABEL[step.terminal_state ?? ''] ?? step.title}
          </p>
          {isTerminalDone(step) && (
            <button
              className="self-start rounded border border-primary px-3 py-1 text-xs text-primary hover:bg-primary/5 disabled:opacity-50"
              onClick={onPassport}
              disabled={busy}
            >
              生成护照
            </button>
          )}
          {passport && (
            <div className="rounded border border-border bg-bg p-2 text-xs text-text-muted">
              <p>
                护照已生成：文献 {passport.counts.papers} / 证据 {passport.counts.evidence} / claims{' '}
                {passport.counts.claims}
              </p>
              {passport.paths.zip && <p className="mt-1">zip：{passport.paths.zip}</p>}
              {passport.paths.dir && <p className="mt-1">目录：{passport.paths.dir}</p>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
