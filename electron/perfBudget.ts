/**
 * §252 (2026-12-25): 预算化性能 e2e —— 流式渲染性能样本与预算评估（纯模块）。
 *
 * 参考 openclaw `bench-control-ui-engines.ts` 的预算化探针口径：
 * - CDP `Emulation.setCPUThrottlingRate` 4x 慢 CPU 模拟；
 * - `PerformanceObserver('longtask')`：长任务（≥50ms）目标 = 50ms × rate；
 * - `MutationObserver`：mutation 批次 / record 计数 —— 验证 §246 渲染层
 *   50ms 合批未回归（批次应显著小于 chunk 数）。
 *
 * 本模块不依赖 Electron/DOM：e2e spec 采集样本后调用
 * `evaluateStreamingPerfBudget` 断言预算；单测（electron/__tests__）覆盖评估
 * 逻辑本身。
 */

/** 探针采集到的流式渲染性能样本（全部来自页面内 PerformanceObserver /
 *  MutationObserver 与测试侧计时）。 */
export interface StreamingPerfSample {
  /** 后端（stub）发出的 content_delta chunk 数 */
  chunks: number;
  /** 流式窗口墙钟时长（ms）：从发送到最后一个 token 渲染 */
  durationMs: number;
  /** MutationObserver 回调批次数（≈ DOM commit 次数） */
  mutationBatches: number;
  /** MutationRecord 总数 */
  mutationRecords: number;
  /** PerformanceObserver('longtask') 是否可用（不可用不伪造 0） */
  longTaskSupported: boolean;
  /** 流式窗口内长任务数 */
  longTaskCount: number;
  /** 流式窗口内最长长任务（ms） */
  longestTaskMs: number;
  /** 空闲窗口内长任务数 */
  idleLongTaskCount: number;
  /** 空闲窗口内最长长任务（ms） */
  idleLongestTaskMs: number;
  /** 全部 token 完整渲染（无丢失 / 无重复） */
  completedContent: boolean;
}

/** 预算（常量见 STREAM_PERF_BUDGET；本地实测后标定）。 */
export interface StreamingPerfBudget {
  /** 慢 CPU 模拟倍率（CDP Emulation.setCPUThrottlingRate） */
  cpuThrottleRate: number;
  /** 流式窗口墙钟时长上限（ms）：从发送到末 token 渲染（抓流延迟/卡死） */
  maxDurationMs: number;
  /** 流式窗口 mutation 批次上限 */
  maxMutationBatches: number;
  /** 流式窗口 MutationRecord 总数上限 */
  maxMutationRecords: number;
  /** 流式窗口最长长任务上限（ms） */
  maxLongestTaskMs: number;
  /** 流式窗口长任务数上限 */
  maxLongTaskCount: number;
  /** 空闲窗口最长长任务上限（ms） */
  maxIdleLongestTaskMs: number;
  /** 空闲窗口长任务数上限 */
  maxIdleLongTaskCount: number;
}

/** 长流 stub 标记：`__PERF_STREAM__:<chunks>:<delayMs>`（chat.py 解析） */
export const PERF_STREAM_MARKER = '__PERF_STREAM__';
export const PERF_STREAM_CHUNKS = 240;
export const PERF_STREAM_DELAY_MS = 12;
/** 空闲窗口（流结束后无交互观察时长） */
export const PERF_IDLE_WINDOW_MS = 1200;
/** 慢 CPU 模拟倍率（openclaw 同口径） */
export const CPU_THROTTLE_RATE = 4;
/** 长任务基准目标（ms），乘以 rate 即预算（openclaw：50 * cpuThrottle） */
export const LONG_TASK_TARGET_MS = 50;

/**
 * 默认预算（`__PERF_STREAM__:240:12` 流式窗口，4x CPU 降速，Vite dev 模式）。
 *
 * 量级依据（本机/CI 型环境 4x 降速实测 3 次，2026-12-25）：
 * - mutationBatches 31–34（240 chunk → 渲染层 50ms 合批 §246 生效；预算
 *   140 留 4x 余量，且硬断言 < chunks —— 合批回归为逐 chunk 渲染必 >= 240）；
 * - mutationRecords ~160（预算 800）；
 * - 长任务 9–12 次、最长 331–396ms（Vite dev 未压缩 + 4x 降速 + 软件合成下
 *   发送首帧 / done 收敛整段重渲染是主要尖峰；openclaw 理想目标
 *   `50ms × rate = 200ms` 在 dev 模式不可达，预算按实测 ~2x 余量：最长 800ms、
 *   计数 25）；
 * - 墙钟时长 4.3–4.6s（预算 10s —— 曾因 stub 缺 session_get_model 路由触发
 *   7s withRetry 退避导致 11.5s，此维度可抓住该类流启动延迟回归）；
 * - 空闲窗口（1200ms）无长任务（预算 ≤2 次 / ≤150ms，容忍罕见轮询抖动）。
 */
export const STREAM_PERF_BUDGET: StreamingPerfBudget = {
  cpuThrottleRate: CPU_THROTTLE_RATE,
  maxDurationMs: 10_000,
  maxMutationBatches: 140,
  maxMutationRecords: 800,
  maxLongestTaskMs: LONG_TASK_TARGET_MS * CPU_THROTTLE_RATE * 4,
  maxLongTaskCount: 25,
  maxIdleLongestTaskMs: 150,
  maxIdleLongTaskCount: 2,
};

export interface StreamingPerfEvaluation {
  pass: boolean;
  violations: string[];
}

/** 按预算评估样本；返回逐维违规描述（空数组 = 通过）。 */
export function evaluateStreamingPerfBudget(
  sample: StreamingPerfSample,
  budget: StreamingPerfBudget = STREAM_PERF_BUDGET,
): StreamingPerfEvaluation {
  const violations: string[] = [];
  if (!sample.completedContent) {
    violations.push('content incomplete: streamed tokens not fully rendered');
  }
  if (sample.durationMs > budget.maxDurationMs) {
    violations.push(
      `durationMs ${Math.round(sample.durationMs)} > ${budget.maxDurationMs} (stream latency)`,
    );
  }
  if (sample.mutationBatches > budget.maxMutationBatches) {
    violations.push(`mutationBatches ${sample.mutationBatches} > ${budget.maxMutationBatches}`);
  }
  if (sample.chunks > 0 && sample.mutationBatches >= sample.chunks) {
    violations.push(
      `mutationBatches ${sample.mutationBatches} >= chunks ${sample.chunks} (batching regressed)`,
    );
  }
  if (sample.mutationRecords > budget.maxMutationRecords) {
    violations.push(`mutationRecords ${sample.mutationRecords} > ${budget.maxMutationRecords}`);
  }
  // longtask 不支持时不伪造 0，跳过流式与空闲的长任务维度（报告里注明 n/a）
  if (sample.longTaskSupported) {
    if (sample.longestTaskMs > budget.maxLongestTaskMs) {
      violations.push(
        `longestTaskMs ${Math.round(sample.longestTaskMs)} > ${budget.maxLongestTaskMs}`,
      );
    }
    if (sample.longTaskCount > budget.maxLongTaskCount) {
      violations.push(`longTaskCount ${sample.longTaskCount} > ${budget.maxLongTaskCount}`);
    }
    if (sample.idleLongestTaskMs > budget.maxIdleLongestTaskMs) {
      violations.push(
        `idleLongestTaskMs ${Math.round(sample.idleLongestTaskMs)} > ${budget.maxIdleLongestTaskMs}`,
      );
    }
    if (sample.idleLongTaskCount > budget.maxIdleLongTaskCount) {
      violations.push(
        `idleLongTaskCount ${sample.idleLongTaskCount} > ${budget.maxIdleLongTaskCount}`,
      );
    }
  }
  return { pass: violations.length === 0, violations };
}

/**
 * 单行报告（CI 日志里 grep `PERF_BUDGET` 即可）。
 * sample 中 `longTaskSupported=false` 时 longtask 维度显示 n/a（不伪造 0）。
 */
export function summarizeStreamingPerfSample(
  sample: StreamingPerfSample,
  budget: StreamingPerfBudget = STREAM_PERF_BUDGET,
): string {
  const longTasks = sample.longTaskSupported ? String(sample.longTaskCount) : 'n/a';
  const longest = sample.longTaskSupported ? String(Math.round(sample.longestTaskMs)) : 'n/a';
  const idleLongTasks = sample.longTaskSupported ? String(sample.idleLongTaskCount) : 'n/a';
  const idleLongest = sample.longTaskSupported
    ? String(Math.round(sample.idleLongestTaskMs))
    : 'n/a';
  return (
    `PERF_BUDGET chunks=${sample.chunks} durationMs=${Math.round(sample.durationMs)}/${budget.maxDurationMs} ` +
    `mutationBatches=${sample.mutationBatches}/${budget.maxMutationBatches} ` +
    `mutationRecords=${sample.mutationRecords}/${budget.maxMutationRecords} ` +
    `longTasks=${longTasks}/${budget.maxLongTaskCount} ` +
    `longestTaskMs=${longest}/${budget.maxLongestTaskMs} ` +
    `idleLongTasks=${idleLongTasks}/${budget.maxIdleLongTaskCount} ` +
    `idleLongestTaskMs=${idleLongest}/${budget.maxIdleLongestTaskMs} ` +
    `completed=${sample.completedContent ? 1 : 0} cpuThrottle=${budget.cpuThrottleRate}x`
  );
}
