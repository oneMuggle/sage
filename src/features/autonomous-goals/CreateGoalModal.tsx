/**
 * 创建自主目标弹窗（v56 两步化：表单 → 预览确认）
 *
 * 第一步：填写目标字段（名称/描述/触发模式/条件/时间窗/预算/契约/门禁/
 *   验收模式/会话绑定）。
 * 第二步：调用 POST /goals/proposals/preview 展示「确认前到底会建出什么」——
 *   实施计划（Planner 只读预分解）、检查点（手填 + 可选 AI 生成）、
 *   归一化质量门禁、时间窗判定与告警；用户确认后才真正创建立项。
 *
 * 主题：先确认后执行 —— 无人值守长任务在立项前把目标/约束/计划/验收标准
 * 全部过目，避免跑偏。
 */
import { useRef, useState } from 'react';

import * as goalApi from '../../entities/autonomous-goals/goalApi';
import { useGoalStore } from '../../entities/autonomous-goals/goalStore';
import type {
  Checkpoint,
  CheckpointInput,
  ConditionType,
  CreateGoalInput,
  ExecutionCondition,
  ProposalPreviewResponse,
  TriggerMode,
} from '../../entities/autonomous-goals/types';
import { Button } from '../../shared/ui/Button';
import { Input } from '../../shared/ui/Input';
import { Modal } from '../../shared/ui/Modal';

interface CreateGoalModalProps {
  isOpen: boolean;
  onClose: () => void;
}

// 条件类型选项
const CONDITION_OPTIONS: { value: ConditionType; label: string; description: string }[] = [
  { value: 'idle', label: '空闲', description: '用户空闲 N 分钟后执行' },
  { value: 'time_window', label: '时间段', description: '在指定时间段内执行' },
  { value: 'resource', label: '资源空闲', description: 'CPU/内存水位低于阈值时执行' },
  { value: 'no_active', label: '无活动任务', description: '无其他运行中目标时执行' },
  { value: 'manual', label: '手动触发', description: '不自动触发，需用户手动启动' },
];

function defaultCondition(type: ConditionType): ExecutionCondition {
  switch (type) {
    case 'idle':
      return { type, params: { min_idle_minutes: 15 } };
    case 'time_window':
      return { type, params: { start: '22:00', end: '06:00' } };
    case 'resource':
      return { type, params: { max_cpu_pct: 90, max_memory_pct: 90 } };
    case 'no_active':
      return { type, params: {} };
    case 'manual':
      return { type, params: {} };
    default:
      return { type, params: {} };
  }
}

function defaultConditionalConditions(
  offPeakStart: string,
  offPeakEnd: string,
): ExecutionCondition[] {
  return [
    defaultCondition('idle'),
    {
      type: 'time_window',
      params: { start: offPeakStart, end: offPeakEnd },
    },
  ];
}

function toCheckpointInput(cp: Checkpoint): CheckpointInput {
  return {
    id: cp.id,
    type: cp.type,
    description: cp.description,
    verification_command: cp.verification_command,
    file_path: cp.file_path,
    expected_pattern: cp.expected_pattern,
    ...(typeof cp.weight === 'number' ? { weight: cp.weight } : {}),
  };
}

export function CreateGoalModal({ isOpen, onClose }: CreateGoalModalProps) {
  const create = useGoalStore((s) => s.create);

  const [step, setStep] = useState<'form' | 'preview'>('form');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [sessionId, setSessionId] = useState('');
  const [triggerMode, setTriggerMode] = useState<TriggerMode>('immediate');
  const [conditions, setConditions] = useState<ExecutionCondition[]>([]);
  const [offPeakStart, setOffPeakStart] = useState('22:00');
  const [offPeakEnd, setOffPeakEnd] = useState('06:00');
  const [maxRounds, setMaxRounds] = useState(10);
  const [maxHours, setMaxHours] = useState(8);
  const [maxTokens, setMaxTokens] = useState(1_000_000);
  const [stopOnFailure, setStopOnFailure] = useState(false);
  const [freshContext, setFreshContext] = useState(false);
  const [requireAcceptance, setRequireAcceptance] = useState(true);
  const [qualityGatesText, setQualityGatesText] = useState('');
  // v56：完成契约（折叠区）
  const [contractOpen, setContractOpen] = useState(false);
  const [contractOutcome, setContractOutcome] = useState('');
  const [contractVerification, setContractVerification] = useState('');
  const [contractConstraints, setContractConstraints] = useState('');
  const [contractBoundaries, setContractBoundaries] = useState('');
  const [contractStopWhen, setContractStopWhen] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [preview, setPreview] = useState<ProposalPreviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const resetForm = () => {
    setStep('form');
    setName('');
    setDescription('');
    setSessionId('');
    setTriggerMode('immediate');
    setConditions([]);
    setOffPeakStart('22:00');
    setOffPeakEnd('06:00');
    setMaxRounds(10);
    setMaxHours(8);
    setMaxTokens(1_000_000);
    setStopOnFailure(false);
    setFreshContext(false);
    setRequireAcceptance(true);
    setQualityGatesText('');
    setContractOpen(false);
    setContractOutcome('');
    setContractVerification('');
    setContractConstraints('');
    setContractBoundaries('');
    setContractStopWhen('');
    setPreview(null);
    setError(null);
  };

  const addCondition = (type: ConditionType) => {
    setConditions((prev) => [...prev, defaultCondition(type)]);
  };

  const removeCondition = (index: number) => {
    setConditions((prev) => prev.filter((_, i) => i !== index));
  };

  const updateConditionParams = (index: number, key: string, value: unknown) => {
    setConditions((prev) =>
      prev.map((c, i) => (i === index ? { ...c, params: { ...c.params, [key]: value } } : c)),
    );
  };

  const buildInput = (): CreateGoalInput => {
    const qualityGates = qualityGatesText
      .split('\n')
      .map((line) => line.trim())
      .filter((line) => line.length > 0)
      .map((command) => ({ command }));
    const contract = {
      outcome: contractOutcome.trim(),
      verification: contractVerification.trim(),
      constraints: contractConstraints.trim(),
      boundaries: contractBoundaries.trim(),
      stop_when: contractStopWhen.trim(),
    };
    const hasContract = Object.values(contract).some((v) => v.length > 0);
    return {
      name: name.trim(),
      description: description.trim(),
      ...(sessionId.trim() ? { session_id: sessionId.trim() } : {}),
      time_window: {
        off_peak_start: offPeakStart,
        off_peak_end: offPeakEnd,
      },
      budget: {
        max_rounds: maxRounds,
        max_hours: maxHours,
        max_tokens: maxTokens,
        stop_on_failure: stopOnFailure,
      },
      trigger_mode: triggerMode,
      execution_conditions:
        triggerMode === 'conditional'
          ? conditions.length > 0
            ? conditions
            : defaultConditionalConditions(offPeakStart, offPeakEnd)
          : [],
      ...(qualityGates.length > 0 ? { quality_gates: qualityGates } : {}),
      ...(freshContext ? { fresh_context: true } : {}),
      require_acceptance: requireAcceptance,
      ...(hasContract ? { contract } : {}),
    };
  };

  // 提交逻辑与事件解耦：footer 按钮位于 <form> 之外（Modal 的 footer 插槽），
  // 点击与表单回车必须共用同一个入口，避免只有键盘提交可用。
  // submittingRef 防重入：回车不受按钮 disabled 约束，连续回车会重复创建目标。
  const submittingRef = useRef(false);

  // 第一步：校验 → 生成提案预览（只读，不创建目标）
  const goPreview = async (generateCheckpoints = false) => {
    if (previewLoading) return;
    if (!name.trim() || !description.trim()) {
      setError('请填写目标名称和描述');
      return;
    }
    setPreviewLoading(true);
    setError(null);
    try {
      const result = await goalApi.previewGoalProposal({
        ...buildInput(),
        generate_plan: true,
        generate_checkpoints: generateCheckpoints,
      });
      setPreview(result);
      setStep('preview');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPreviewLoading(false);
    }
  };

  // 第二步：确认创建（带预确认的检查点）
  const submit = async () => {
    if (submittingRef.current) return;
    if (!name.trim() || !description.trim()) {
      setError('请填写目标名称和描述');
      setStep('form');
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const input: CreateGoalInput = {
        ...buildInput(),
        ...(preview && preview.checkpoints.length > 0
          ? { checkpoints: preview.checkpoints.map(toCheckpointInput) }
          : {}),
      };
      await create(input);
      resetForm();
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void goPreview();
  };

  const closeAndReset = () => {
    resetForm();
    onClose();
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={closeAndReset}
      title={step === 'form' ? '创建自主目标' : '确认立项'}
      footer={
        step === 'form' ? (
          <div className="flex justify-end gap-2 px-6 py-4">
            <Button variant="ghost" onClick={closeAndReset}>
              取消
            </Button>
            <Button
              variant="primary"
              disabled={previewLoading || !name.trim() || !description.trim()}
              onClick={() => void goPreview()}
            >
              {previewLoading ? '生成预览...' : '下一步：预览确认'}
            </Button>
          </div>
        ) : (
          <div className="flex justify-end gap-2 px-6 py-4">
            <Button variant="ghost" disabled={submitting} onClick={() => setStep('form')}>
              上一步
            </Button>
            <Button variant="primary" disabled={submitting} onClick={() => void submit()}>
              {submitting ? '创建中...' : '确认创建'}
            </Button>
          </div>
        )
      }
    >
      {step === 'form' ? (
        <form onSubmit={handleSubmit} className="px-6 py-4 space-y-4">
          {error && (
            <div
              className="px-3 py-2 bg-destructive/10 text-destructive text-sm rounded"
              role="alert"
            >
              {error}
            </div>
          )}

          <div className="space-y-1.5">
            <label className="text-sm font-medium text-text">目标名称</label>
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：重构认证模块"
              className="w-full"
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-sm font-medium text-text">目标描述</label>
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="详细描述要完成的目标..."
              rows={3}
              className="w-full border border-border rounded-md px-3 py-2 text-sm bg-surface focus:outline-none focus:border-primary resize-none"
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-sm font-medium text-text">关联会话 ID（可选）</label>
            <Input
              value={sessionId}
              onChange={(e) => setSessionId(e.target.value)}
              placeholder="留空则使用合成归因；填写后门禁默认在该会话工作区执行"
              className="w-full"
            />
          </div>

          {/* 触发模式选择 */}
          <div className="space-y-1.5">
            <label className="text-sm font-medium text-text">触发模式</label>
            <div className="flex gap-4">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="radio"
                  name="triggerMode"
                  value="immediate"
                  checked={triggerMode === 'immediate'}
                  onChange={() => setTriggerMode('immediate')}
                  className="text-primary"
                />
                <span className="text-sm text-text">立即执行</span>
              </label>
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="radio"
                  name="triggerMode"
                  value="conditional"
                  checked={triggerMode === 'conditional'}
                  onChange={() => setTriggerMode('conditional')}
                  className="text-primary"
                />
                <span className="text-sm text-text">闲时执行</span>
              </label>
            </div>
            <p className="text-xs text-text-muted">
              {triggerMode === 'immediate'
                ? '立即开始执行，受闲时时间窗口约束'
                : '等待条件满足后自动执行（空闲、资源充足等）'}
            </p>
          </div>

          {/* 条件配置面板（仅 CONDITIONAL 模式显示） */}
          {triggerMode === 'conditional' && (
            <div className="space-y-3 p-3 bg-bg-subtle rounded-lg border border-border">
              <div className="flex items-center justify-between">
                <label className="text-sm font-medium text-text">执行条件</label>
                <select
                  className="text-xs border border-border rounded px-2 py-1 bg-surface"
                  defaultValue=""
                  onChange={(e) => {
                    if (e.target.value) {
                      addCondition(e.target.value as ConditionType);
                      e.target.value = '';
                    }
                  }}
                >
                  <option value="" disabled>
                    + 添加条件
                  </option>
                  {CONDITION_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              {conditions.length === 0 && (
                <p className="text-xs text-text-muted">
                  未添加条件，将使用默认条件（空闲 15 分钟 + 闲时时间窗口）
                </p>
              )}

              {conditions.map((cond, idx) => (
                <div
                  key={idx}
                  className="flex items-center gap-2 p-2 bg-surface rounded border border-border"
                >
                  <span className="text-xs font-medium text-text min-w-[60px]">
                    {CONDITION_OPTIONS.find((o) => o.value === cond.type)?.label ?? cond.type}
                  </span>

                  {cond.type === 'idle' && (
                    <div className="flex items-center gap-1">
                      <Input
                        type="number"
                        min={1}
                        max={120}
                        value={(cond.params.min_idle_minutes as number) ?? 15}
                        onChange={(e) =>
                          updateConditionParams(idx, 'min_idle_minutes', Number(e.target.value))
                        }
                        className="w-16 text-xs"
                      />
                      <span className="text-xs text-text-muted">分钟</span>
                    </div>
                  )}

                  {cond.type === 'time_window' && (
                    <div className="flex items-center gap-1">
                      <Input
                        type="time"
                        value={(cond.params.start as string) ?? '22:00'}
                        onChange={(e) => updateConditionParams(idx, 'start', e.target.value)}
                        className="w-24 text-xs"
                      />
                      <span className="text-xs text-text-muted">至</span>
                      <Input
                        type="time"
                        value={(cond.params.end as string) ?? '06:00'}
                        onChange={(e) => updateConditionParams(idx, 'end', e.target.value)}
                        className="w-24 text-xs"
                      />
                    </div>
                  )}

                  {cond.type === 'resource' && (
                    <div className="flex items-center gap-1">
                      <span className="text-xs text-text-muted">CPU≤</span>
                      <Input
                        type="number"
                        min={1}
                        max={100}
                        value={(cond.params.max_cpu_pct as number) ?? 90}
                        onChange={(e) =>
                          updateConditionParams(idx, 'max_cpu_pct', Number(e.target.value))
                        }
                        className="w-16 text-xs"
                      />
                      <span className="text-xs text-text-muted">% 内存≤</span>
                      <Input
                        type="number"
                        min={1}
                        max={100}
                        value={(cond.params.max_memory_pct as number) ?? 90}
                        onChange={(e) =>
                          updateConditionParams(idx, 'max_memory_pct', Number(e.target.value))
                        }
                        className="w-16 text-xs"
                      />
                      <span className="text-xs text-text-muted">%</span>
                    </div>
                  )}

                  <button
                    type="button"
                    onClick={() => removeCondition(idx)}
                    className="ml-auto text-xs text-destructive hover:text-destructive/80"
                  >
                    移除
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text">闲时开始</label>
              <Input
                type="time"
                value={offPeakStart}
                onChange={(e) => setOffPeakStart(e.target.value)}
                className="w-full"
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text">闲时结束</label>
              <Input
                type="time"
                value={offPeakEnd}
                onChange={(e) => setOffPeakEnd(e.target.value)}
                className="w-full"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text">最大轮次</label>
              <Input
                type="number"
                min={1}
                max={1000}
                value={maxRounds}
                onChange={(e) => setMaxRounds(Number(e.target.value))}
                className="w-full"
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text">最大时长（小时）</label>
              <Input
                type="number"
                min={0.1}
                max={24}
                step={0.5}
                value={maxHours}
                onChange={(e) => setMaxHours(Number(e.target.value))}
                className="w-full"
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text">最大 tokens</label>
              <Input
                type="number"
                min={1000}
                step={1000}
                value={maxTokens}
                onChange={(e) => setMaxTokens(Number(e.target.value))}
                className="w-full"
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text">选项</label>
              <div className="flex flex-col gap-1.5 pt-1">
                <label className="flex items-center gap-2 cursor-pointer text-sm">
                  <input
                    type="checkbox"
                    checked={requireAcceptance}
                    onChange={(e) => setRequireAcceptance(e.target.checked)}
                    className="text-primary"
                  />
                  完成后人工验收
                </label>
                <label className="flex items-center gap-2 cursor-pointer text-sm">
                  <input
                    type="checkbox"
                    checked={stopOnFailure}
                    onChange={(e) => setStopOnFailure(e.target.checked)}
                    className="text-primary"
                  />
                  失败即停止
                </label>
                <label className="flex items-center gap-2 cursor-pointer text-sm">
                  <input
                    type="checkbox"
                    checked={freshContext}
                    onChange={(e) => setFreshContext(e.target.checked)}
                    className="text-primary"
                  />
                  每轮隔离上下文
                </label>
              </div>
            </div>
          </div>

          {/* 完成契约（v56，折叠区） */}
          <div className="border border-border rounded-lg">
            <button
              type="button"
              className="w-full flex items-center justify-between px-3 py-2 text-sm font-medium text-text"
              onClick={() => setContractOpen((v) => !v)}
            >
              <span>完成契约（可选：成果 / 验收依据 / 约束 / 边界 / 停损）</span>
              <span className="text-xs text-text-muted">{contractOpen ? '收起' : '展开'}</span>
            </button>
            {contractOpen && (
              <div className="px-3 pb-3 space-y-2">
                <Input
                  value={contractOutcome}
                  onChange={(e) => setContractOutcome(e.target.value)}
                  placeholder="成果：要达成什么"
                  className="w-full text-sm"
                />
                <Input
                  value={contractVerification}
                  onChange={(e) => setContractVerification(e.target.value)}
                  placeholder="验收依据：怎么验（如 pytest 全绿）"
                  className="w-full text-sm"
                />
                <Input
                  value={contractConstraints}
                  onChange={(e) => setContractConstraints(e.target.value)}
                  placeholder="约束：必须遵守（如不联网、只改 docs/）"
                  className="w-full text-sm"
                />
                <Input
                  value={contractBoundaries}
                  onChange={(e) => setContractBoundaries(e.target.value)}
                  placeholder="边界：明确不可做"
                  className="w-full text-sm"
                />
                <Input
                  value={contractStopWhen}
                  onChange={(e) => setContractStopWhen(e.target.value)}
                  placeholder="停损条件：何时停止"
                  className="w-full text-sm"
                />
              </div>
            )}
          </div>

          {/* 质量门禁（G8）：每行一条命令，每轮在 LLM 验证前执行 */}
          <div className="space-y-1.5">
            <label className="text-sm font-medium text-text">质量门禁（可选）</label>
            <textarea
              value={qualityGatesText}
              onChange={(e) => setQualityGatesText(e.target.value)}
              placeholder={'每行一条命令，例如：\npytest -q\nruff check .'}
              rows={3}
              className="w-full border border-border rounded-md px-3 py-2 text-sm bg-surface focus:outline-none focus:border-primary resize-none font-mono"
            />
            <p className="text-xs text-text-muted">
              每轮在 LLM 验证前执行；失败输出会驱动下一轮修订，连续失败达上限自动阻塞。
            </p>
          </div>
        </form>
      ) : (
        <div className="px-6 py-4 space-y-4">
          {error && (
            <div
              className="px-3 py-2 bg-destructive/10 text-destructive text-sm rounded"
              role="alert"
            >
              {error}
            </div>
          )}
          <div className="text-sm">
            <span className="text-text-muted">目标：</span>
            <span className="font-medium">{name}</span>
          </div>

          {preview && preview.warnings.length > 0 && (
            <div className="px-3 py-2 bg-warning/10 text-warning text-xs rounded space-y-1">
              {preview.warnings.map((w, i) => (
                <p key={i}>⚠ {w}</p>
              ))}
            </div>
          )}

          {/* 实施计划 */}
          <div>
            <h4 className="text-sm font-medium mb-1">实施计划（AI 预分解，仅预览）</h4>
            {previewLoading ? (
              <p className="text-xs text-text-muted">生成中...</p>
            ) : preview && preview.plan.length > 0 ? (
              <ol className="text-xs text-text-secondary space-y-0.5 list-decimal pl-4">
                {preview.plan.map((p, i) => (
                  <li key={`${p.task_id}-${i}`}>{p.description}</li>
                ))}
              </ol>
            ) : (
              <p className="text-xs text-text-muted">无计划预览（Planner 未返回）</p>
            )}
          </div>

          {/* 检查点 */}
          <div>
            <div className="flex items-center justify-between mb-1">
              <h4 className="text-sm font-medium">
                验收检查点（{preview ? preview.checkpoints.length : 0}{' '}
                项，完工判定以它们为准）
              </h4>
              <Button
                size="sm"
                variant="ghost"
                disabled={previewLoading}
                onClick={() => void goPreview(true)}
              >
                AI 生成检查点
              </Button>
            </div>
            {preview && preview.checkpoints.length > 0 ? (
              <ul className="text-xs text-text-secondary space-y-0.5">
                {preview.checkpoints.map((cp) => (
                  <li key={cp.id}>
                    · {cp.description}
                    {cp.verification_command ? `（命令：${cp.verification_command}）` : ''}
                    {cp.file_path ? `（文件：${cp.file_path}）` : ''}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-text-muted">
                未配置检查点：完成后仅由 verifier 依据目标描述判定，建议添加或 AI 生成。
              </p>
            )}
          </div>

          {/* 质量门禁 */}
          {preview && preview.quality_gates.length > 0 && (
            <div>
              <h4 className="text-sm font-medium mb-1">质量门禁（每轮执行）</h4>
              <ul className="text-xs font-mono text-text-secondary space-y-0.5">
                {preview.quality_gates.map((g, i) => (
                  <li key={i}>
                    · {g.command}
                    {g.max_attempts ? `（连续失败 ${g.max_attempts} 次阻塞）` : ''}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* 时间窗 + 验收模式 */}
          <div className="text-xs text-text-muted space-y-1">
            <p>
              闲时窗口 {offPeakStart}–{offPeakEnd}：
              {preview?.within_window_now
                ? '当前在窗口内'
                : preview?.next_window_start
                  ? `下次窗口开始于 ${preview.next_window_start}`
                  : '—'}
            </p>
            <p>完成后：{preview?.require_acceptance ? '进入待验收，等你确认' : '自动完成'}</p>
          </div>
        </div>
      )}
    </Modal>
  );
}
// eslint-disable-next-line react-refresh/only-export-components
export function formatCreateGoalModalSummary(
  isOpen: boolean,
  maxHours = 4,
  maxTokens = 500_000,
): string {
  const safeHours = Math.max(0, Number(maxHours) || 0);
  const safeTokens = Math.max(0, Math.trunc(maxTokens));
  return `open=${Boolean(isOpen)} · maxHours=${safeHours} · maxTokens=${safeTokens}`;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatCreateGoalModalJson(
  isOpen: boolean,
  maxHours = 4,
  maxTokens = 500_000,
): string {
  return JSON.stringify({
    isOpen: Boolean(isOpen),
    maxHours: Math.max(0, Number(maxHours) || 0),
    maxTokens: Math.max(0, Math.trunc(maxTokens)),
  });
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditCreateGoalModalGovernance(
  state: {
    isOpen?: boolean;
    maxTurns?: number;
  } = {},
): {
  module: 'src/features/autonomous-goals/CreateGoalModal.tsx';
  phase: 'P158';
  isOpen: boolean;
  maxTurns: number;
  healthy: boolean;
} {
  const isOpen = state.isOpen === true;
  const maxTurns =
    typeof state.maxTurns === 'number' && Number.isFinite(state.maxTurns)
      ? Math.max(0, Math.trunc(state.maxTurns))
      : 10;
  return {
    module: 'src/features/autonomous-goals/CreateGoalModal.tsx',
    phase: 'P158',
    isOpen,
    maxTurns,
    healthy: maxTurns >= 1 && maxTurns <= 100,
  };
}
