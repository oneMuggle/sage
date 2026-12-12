import { DEFAULT_DISPLAY_MODE, isValidDisplayMode, type DisplayMode } from './types';

export type { DisplayMode } from './types';

export interface DisplayModeInput {
  messageOverride?: DisplayMode | null;
  sessionOverride?: DisplayMode | null;
  globalDefault?: DisplayMode | null;
}

export interface DisplayContract {
  showThinkingPanel: boolean;
  thinkingDefaultExpanded: boolean;
  autoExpandWhileStreaming: boolean;
  toolGroupThreshold: number;
  toolGroupDefaultExpanded: boolean;
  toolCardDefaultCollapsed: boolean;
  /** P2-3：活动表面（实时面板）是否展示活动明细列表。 */
  activityDetail: boolean;
  /** P2-3：活动条数上限（嵌套树按单任务计，实时面板按 agent 组聚合）。 */
  activityLimit: number;
  /** P2-3：委派嵌套树默认展开（verbose 档）。 */
  delegateTreeExpanded: boolean;
}

const CONTRACTS: Record<DisplayMode, DisplayContract> = {
  verbose: {
    showThinkingPanel: true,
    thinkingDefaultExpanded: true,
    autoExpandWhileStreaming: true,
    // 完整明细不做工具分组（阈值抬到安全上限）。
    toolGroupThreshold: Number.MAX_SAFE_INTEGER,
    toolGroupDefaultExpanded: true,
    toolCardDefaultCollapsed: false,
    activityDetail: true,
    activityLimit: 20,
    delegateTreeExpanded: true,
  },
  detail: {
    showThinkingPanel: true,
    thinkingDefaultExpanded: true,
    autoExpandWhileStreaming: true,
    toolGroupThreshold: 3,
    toolGroupDefaultExpanded: true,
    toolCardDefaultCollapsed: false,
    activityDetail: true,
    activityLimit: 10,
    delegateTreeExpanded: false,
  },
  trace: {
    showThinkingPanel: true,
    thinkingDefaultExpanded: false,
    autoExpandWhileStreaming: false,
    toolGroupThreshold: 3,
    toolGroupDefaultExpanded: true,
    toolCardDefaultCollapsed: true,
    activityDetail: true,
    activityLimit: 6,
    delegateTreeExpanded: false,
  },
  result: {
    showThinkingPanel: false,
    thinkingDefaultExpanded: false,
    autoExpandWhileStreaming: false,
    toolGroupThreshold: 1,
    toolGroupDefaultExpanded: false,
    toolCardDefaultCollapsed: true,
    // 仅结果：活动明细隐藏，只保留组头最新一步。
    activityDetail: false,
    activityLimit: 3,
    delegateTreeExpanded: false,
  },
};

export function resolveDisplayMode(input: DisplayModeInput): DisplayMode {
  const { messageOverride, sessionOverride, globalDefault } = input;
  if (messageOverride && isValidDisplayMode(messageOverride)) return messageOverride;
  if (sessionOverride && isValidDisplayMode(sessionOverride)) return sessionOverride;
  if (globalDefault && isValidDisplayMode(globalDefault)) return globalDefault;
  return DEFAULT_DISPLAY_MODE;
}

export function getDisplayContract(mode: DisplayMode): DisplayContract {
  return CONTRACTS[mode] ?? CONTRACTS[DEFAULT_DISPLAY_MODE];
}
