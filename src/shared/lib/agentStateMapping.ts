/**
 * 统一的 AgentState → UI 展示映射
 *
 * MEDIUM-3 + MEDIUM-4 修复: 之前 useChat.ts 的 agentStateToUiText 和
 * ActiveAgentIndicator.tsx 的 getPhaseInfo 都各自维护一份 state→label 映射,
 * 修改 state 时需两处同步,容易漂移。本文件作为单一真相源。
 */
import type { AgentState } from '../api/types';

/** lucide-react 图标名(用字符串而非组件本身,避免循环依赖) */
export type PhaseIconName = 'Brain' | 'Loader2' | 'Wrench' | 'Eye' | 'Pencil' | 'RefreshCw';

export interface PhaseDisplay {
  /** lucide-react 图标名,UI 层渲染时 import 对应组件 */
  iconName: PhaseIconName;
  label: string;
}

/**
 * 编译期守卫:当 switch 漏掉某个 AgentState 变体时,在编译期/运行期给出明确报错。
 * 防止未来给 AgentState 联合类型加新成员后漏处理,默默返回 null。
 */
function assertNever(x: never): never {
  throw new Error(`Unhandled AgentState variant: ${JSON.stringify(x)}`);
}

/**
 * 中间态占位文案（单一真相源）。
 *
 * 这些文案只用于流式期间的临时气泡，**不得**作为消息正文持久化，也不应
 * 出现在已完成步骤（completedSteps）或最终 assistant 行里。useChat 的
 * step_done / finishStream 通过 isIntermediatePlaceholderText 过滤快照内容。
 */
export const PLACEHOLDER_THINKING = '🤔 思考中…';
export const PLACEHOLDER_ACTING = '🔧 行动中…';
export const PLACEHOLDER_OBSERVING = '👀 观察结果…';
export const PLACEHOLDER_FAILED = '❌ 失败';
/** 「调工具 xxx…」的动态前缀；后缀固定为省略号。 */
export const PLACEHOLDER_ACTING_TOOL_PREFIX = '🔧 调工具 ';

const EXACT_INTERMEDIATE_PLACEHOLDERS: ReadonlySet<string> = new Set([
  PLACEHOLDER_THINKING,
  PLACEHOLDER_ACTING,
  PLACEHOLDER_OBSERVING,
  PLACEHOLDER_FAILED,
]);

/**
 * 判断 content 是否只是某个中间态占位文案。
 *
 * 非流式 run 的步骤之间没有 content_delta，streaming.content 会停留在最后一个
 * 中间态文案上 —— 若直接快照成步骤正文，用户会看到「👀 观察结果…」一直挂着。
 */
export function isIntermediatePlaceholderText(content?: string | null): boolean {
  if (!content) return false;
  if (EXACT_INTERMEDIATE_PLACEHOLDERS.has(content)) return true;
  return content.startsWith(PLACEHOLDER_ACTING_TOOL_PREFIX) && content.endsWith('…');
}

/**
 * 流式阶段文本(用于内容占位符,显示在消息气泡内)
 * 保留 emoji 前缀是占位文本的视觉锚点,与 ActiveAgentIndicator 的图标分离。
 * 注意:deltas (reasoning_delta / content_delta) 不返回占位文本 — 它们是真实内容
 * 流式输出,不应触发中间态占位符的覆盖。
 */
export function agentStateToText(state: AgentState, toolName?: string): string | null {
  switch (state) {
    case 'thinking':
      return PLACEHOLDER_THINKING;
    case 'acting':
      return toolName ? `${PLACEHOLDER_ACTING_TOOL_PREFIX}${toolName}…` : PLACEHOLDER_ACTING;
    case 'permission_request':
      // M1: 审批卡点 — 占位文本由 ApprovalDialog 模态框承载,
      // 消息气泡内保留上一个中间态占位,不覆盖
      return null;
    case 'ask_user_question':
      // M2 part B: 提问卡点 — 占位文本由 QuestionDialog 模态框承载,
      // 与审批卡点同理,不覆盖消息气泡占位
      return null;
    case 'observing':
      return PLACEHOLDER_OBSERVING;
    case 'failed':
      return PLACEHOLDER_FAILED;
    case 'reasoning':
    case 'reasoning_delta':
    case 'reasoning_final': // 2026-09-02: 全量对齐事件,不渲染占位文本(同 reasoning_delta)
    case 'content_delta':
    case 'idle':
    case 'done':
    case 'task_plan': // Multi-Agent Orchestration: 编排事件态,不占消息气泡占位
    case 'task_status':
    case 'task_progress': // 进度可视化 P0-2 (2026-08-12): 概览事件,不渲染到消息气泡
    case 'task_review': // Wave 2 (2026-08-14): 复核结论事件,不渲染到消息气泡
    case 'todo_snapshot': // P1 todo 接线 (2026-08-21): 清单快照进 store,不进消息气泡
    case 'artifact_created': // S7 (2026-09-06): 产物事件进计数 store,不进消息气泡
    case 'memory_used': // R17-E: 记忆召回写入消息 memory_refs,不进气泡占位
    case 'skill_activated': // R38: 技能激活写入消息 activated_skills,不进气泡占位
    case 'compact_triggered': // R38: 自动压缩插入系统消息,不进气泡占位
    case 'context_pressure': // TM2 (DSH 对标 R11): 水位写 store 供徽章渲染,不进气泡占位
    case 'attachment_rag_used': // r71: 附件检索溯源写入消息 rag_citations,不进气泡占位
    case 'attachments_processed': // P0 (2026-11-04): 附件处理状态,不进气泡占位
    case 'workspace_changed': // right-panel R5: 变更信号进 changesListStore,不进气泡占位
    case 'sources_used': // R81: 参考来源写入消息 sources,不进气泡占位
    case 'citation_report': // P2-4: 引用接地报告写入 client_meta,不进气泡占位
    case 'tool_call_delta': // P2-O: 参数增量由草稿工具卡展示,不覆盖气泡占位
    case 'wave_progress': // 编排可观测性 (2026-12): wave 推进事件进 store,不进气泡占位
      return null;
    case 'suspended': // A4 Suspend-Resume: 挂起等 wake, 不渲染气泡占位 (2026-09 补齐)
    case 'subagent_event': // live-events P0: 子代理镜像进任务板 live 态,不进消息气泡
    case 'approval_mode': // live-events P1: 审批模式回显进任务板,不进消息气泡
    case 'step_done': // 2026-09 step-by-step: 每步完成信号,前端 store 据此快照气泡,不进消息气泡占位
    case 'iteration_checkpoint': // 2026-10-31: 动态预算检查点由 toast/状态条提示,不进气泡占位
    case 'topic_shifted': // Task 10 (2026-09-17): 自动话题切换事件,segment 边界进 store,不进消息气泡占位
    case 'orch_preflight': // Round 3 (2026-09-19): 前置阶段由任务板区域指示条展示,不进消息气泡占位
    case 'plan_updated': // 编排闭环 M13 (2026-12-04): 计划演进进任务板,不进气泡占位
    case 'plan_progress':
      // 2026-11-25: 规划进度由气泡内 PlanningTimeline 渲染,不进占位文本
      return null;
    case 'retry': // 2026-10-20: LLM 重试事件 — 提示由 Message.tsx 的 RetryBanner 承载,不进气泡占位文本
    case 'heartbeat': // 2026-10-26: 重试退避心跳 — 只喂前端 watchdog,不渲染任何 UI
    case 'plan_execution_mode': // 2026-10-28 Plan Mode 增强: 执行模式推荐进 store,不进气泡占位
    case 'research_complete': // 2026-10-28 Plan Mode 增强 Phase 2: 调研报告进 store,不进气泡占位
    case 'awaiting_step_confirm': // 2026-10-28 Plan Mode 增强 Phase 3: 步骤确认由 StepConfirmDialog 承载,不进气泡占位
    case 'steer_consumed': // 2026-11-07: 插话消费回执 —— 暂存 chip 移除 + 落聊天区,不进气泡占位
      return null;
    default:
      return assertNever(state);
  }
}

/**
 * 流式阶段展示(图标名 + 标签),用于 ActiveAgentIndicator 等展示组件
 * iconName 是 lucide-react 的图标名,UI 层自行 import 对应组件。
 * reasoning_delta 复用 reasoning 的展示,因为 UI 上对用户没有区别(都是
 * 思考内容在累积)。content_delta 复用 content 的最终展示。
 */
export function agentStateToPhase(state: AgentState | null | undefined): PhaseDisplay | null {
  if (state == null) return null;
  switch (state) {
    case 'thinking':
      return { iconName: 'Brain', label: '思考中' };
    case 'reasoning':
    case 'reasoning_delta':
    case 'reasoning_final': // 2026-09-02: 全量对齐事件,显示同 reasoning_delta(Brain + 推理中)
      return { iconName: 'Brain', label: '推理中' };
    case 'acting':
      return { iconName: 'Wrench', label: '执行工具' };
    case 'tool_call_delta': // P2-O: 工具参数生成中（草稿工具卡已出）
      return { iconName: 'Wrench', label: '生成参数' };
    case 'permission_request':
      // M1: 等待用户审批 — 指示器显示"等待确认"而非执行阶段
      return { iconName: 'Wrench', label: '等待确认' };
    case 'ask_user_question':
      // M2 part B: 等待用户回答提问 — 指示器显示"等待回答"
      return { iconName: 'Wrench', label: '等待回答' };
    case 'observing':
      return { iconName: 'Eye', label: '观察结果' };
    case 'content_delta':
      return { iconName: 'Pencil', label: '生成回答' };
    case 'idle':
    case 'done':
    case 'failed':
    case 'task_plan': // Multi-Agent Orchestration: 编排事件态,无 UI 阶段展示
    case 'task_status':
    case 'task_progress': // 进度可视化 P0-2 (2026-08-12): 概览事件,无 UI 阶段展示
    case 'task_review': // Wave 2 (2026-08-14): 复核结论事件,无 UI 阶段展示
    case 'todo_snapshot': // P1 todo 接线 (2026-08-21): 清单快照,无 UI 阶段展示
    case 'artifact_created': // S7 (2026-09-06): 产物事件,无 UI 阶段展示
    case 'memory_used': // R17-E: 记忆召回事件,无 UI 阶段展示
    case 'skill_activated': // R38: 技能激活事件,无 UI 阶段展示
    case 'compact_triggered': // R38: 自动压缩事件,无 UI 阶段展示
    case 'attachment_rag_used': // r71: 附件检索溯源事件,无 UI 阶段展示
    case 'attachments_processed': // P0 (2026-11-04): 附件处理状态事件,无 UI 阶段展示
    case 'sources_used': // R81: 参考来源事件,无 UI 阶段展示
    case 'citation_report': // P2-4: 引用接地报告事件,无 UI 阶段展示
      return null;
    case 'workspace_changed': // right-panel R5: 变更信号进 changesListStore,无 UI 阶段展示
      return null;
    case 'suspended': // A4 挂起态, 无 UI 阶段展示 (2026-09 补齐)
    case 'subagent_event': // live-events P0: 子代理镜像由任务树/内联面板展示
    case 'approval_mode': // live-events P1: 审批模式由任务树开关回显
    case 'step_done': // 2026-09 step-by-step: 步完成信号,无独立 UI 阶段(快照进 store 后)
    case 'iteration_checkpoint': // 2026-10-31: 动态预算检查点由 toast/状态条提示,无独立 UI 阶段
    case 'topic_shifted': // Task 10 (2026-09-17): 自动话题切换事件,segment 边界进 store,无独立 UI 阶段
    case 'context_pressure': // TM2 (DSH 对标 R11): 水位徽章自渲染,无独立 UI 阶段
    case 'orch_preflight': // Round 3 (2026-09-19): 前置阶段由任务板区域指示条展示
    case 'plan_updated': // 编排闭环 M13 (2026-12-04): 计划演进进任务板,无独立 UI 阶段
    case 'plan_progress':
      // 2026-11-25: 规划进度由气泡内 PlanningTimeline 渲染,无独立阶段指示
      return null;
    case 'plan_execution_mode': // 2026-10-28 Plan Mode 增强: 执行模式推荐进 store,无独立 UI 阶段
    case 'research_complete': // 2026-10-28 Plan Mode 增强 Phase 2: 调研报告进 store,无独立 UI 阶段
    case 'awaiting_step_confirm': // 2026-10-28 Plan Mode 增强 Phase 3: 步骤确认由 StepConfirmDialog 承载,无独立 UI 阶段
    case 'steer_consumed': // 2026-11-07: 插话消费回执,暂存 chip 移除,无独立 UI 阶段
    case 'wave_progress': // 编排可观测性 (2026-12): wave 推进由 WaveBar 展示,无独立 UI 阶段
      return null;
    case 'retry': // 2026-10-20: LLM 重试 — 指示器显示"重试中"+ 旋转图标
    case 'heartbeat': // 2026-10-26: 退避心跳 — 指示器复用"重试中"(后端仍在重试退避等待)
      return { iconName: 'RefreshCw', label: '重试中' };
    default:
      return assertNever(state);
  }
}

export function formatAgentPhaseSummary(
  state: AgentState | null | undefined,
  toolName?: string,
): string {
  const phase = agentStateToPhase(state);
  const text = state ? agentStateToText(state, toolName) : null;
  return `${state ?? 'none'} · ${phase ? `${phase.iconName}:${phase.label}` : 'no-phase'} · ${text ?? 'no-text'}`;
}

export function formatAgentPhaseJson(
  state: AgentState | null | undefined,
  toolName?: string,
): string {
  const phase = agentStateToPhase(state);
  const text = state ? agentStateToText(state, toolName) : null;
  return JSON.stringify(
    {
      schema: 'sage.shared.agent_state_mapping.v1',
      state: state ?? null,
      toolName: toolName ?? null,
      phase,
      text,
    },
    null,
    2,
  );
}

export function auditAgentStateMappingGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.lib.agent_state_mapping.governance.v1',
      phase: 'P178',
      thinkingSummary: formatAgentPhaseSummary('thinking'),
      observingSummary: formatAgentPhaseSummary('observing'),
    },
    null,
    2,
  );
}
