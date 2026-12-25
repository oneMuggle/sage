/**
 * §252 (2026-12-25): 预算化性能 e2e —— 流式渲染预算（mutation batch 计数 /
 * longtask / idle longtask / CDP CPU 4x 降速慢 CPU 模拟）。
 *
 * 参考 openclaw `bench-control-ui-engines.ts` 的预算化探针口径：
 * - CDP `Emulation.setCPUThrottlingRate` 4x（长任务理想目标 = 50ms × 4）；
 * - `MutationObserver`：流式窗口内 mutation 批次 / record 计数 —— 验证
 *   §246 渲染层 50ms 合批未回归（批次显著小于 chunk 数，且 < chunks）；
 * - `PerformanceObserver('longtask')`：无条件记录，测试侧按
 *   streamStartedAt/streamEndedAt 与 idleStartedAt/idleEndedAt 时间窗归类
 *   （不依赖回调派发时刻的门控状态，避免漏计/误归属）；
 * - 内容完整性：`__PERF_STREAM__:240:12` 的 240 个 token 全序渲染，无丢/重。
 *
 * 预算常量与评估在 `electron/perfBudget.ts`（vitest 单测覆盖）；本 spec 负责
 * 驱动真实 Electron + stub backend + relay + 渲染链路并采集样本。
 */
import { test, expect, type Page } from '@playwright/test';

import {
  CPU_THROTTLE_RATE,
  evaluateStreamingPerfBudget,
  PERF_IDLE_WINDOW_MS,
  PERF_STREAM_CHUNKS,
  PERF_STREAM_DELAY_MS,
  PERF_STREAM_MARKER,
  STREAM_PERF_BUDGET,
  summarizeStreamingPerfSample,
  type StreamingPerfSample,
} from '../../../../../electron/perfBudget';
import { launchElectronWithStub, type ElectronWithStub } from '../../../helpers/electron-launcher';

const PERF_MESSAGE = `${PERF_STREAM_MARKER}:${PERF_STREAM_CHUNKS}:${PERF_STREAM_DELAY_MS}`;

/**
 * CPU 降速倍率（默认 4x；本地标定可 `SAGE_PERF_CPU_THROTTLE=1` 做基线对照）。
 * 预算阈值按 4x 标定；覆盖值只影响实测样本与报告展示（`cpuThrottle=` 字段）。
 */
function resolveCpuThrottle(): number {
  const raw = process.env.SAGE_PERF_CPU_THROTTLE;
  if (!raw) return CPU_THROTTLE_RATE;
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed >= 1 ? parsed : CPU_THROTTLE_RATE;
}
const CPU_THROTTLE = resolveCpuThrottle();
const PERF_BUDGET = { ...STREAM_PERF_BUDGET, cpuThrottleRate: CPU_THROTTLE };

/** 页面内探针状态（window.__perfProbe）。 */
interface PagePerfProbe {
  streaming: boolean;
  batches: number;
  records: number;
  longTaskSupported: boolean;
  /** 无条件记录的长任务（测试侧按时间窗归类） */
  longTasks: Array<{ start: number; duration: number }>;
  streamStartedAt: number;
  streamEndedAt: number;
  idleStartedAt: number;
  idleEndedAt: number;
}

interface PerfProbeControl {
  startStreaming: () => void;
  stopStreaming: () => void;
  startIdle: () => void;
  stopIdle: () => void;
}

interface PerfProbeWindow {
  __perfProbe?: PagePerfProbe;
  __perfProbeControl?: PerfProbeControl;
}

/**
 * 对指定 page 施加 CDP CPU 降速（page 自身 context 的 CDP session —— 精确命中
 * 被测渲染进程，不依赖主进程窗口列表顺序）。返回复位函数（1x + detach）。
 */
async function applyCpuThrottle(page: Page, rate: number): Promise<() => Promise<void>> {
  const session = await page.context().newCDPSession(page);
  try {
    await session.send('Emulation.setCPUThrottlingRate', { rate });
  } catch (error) {
    await session.detach().catch(() => undefined);
    throw error;
  }
  return async () => {
    try {
      await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
    } finally {
      await session.detach().catch(() => undefined);
    }
  };
}

/** 在页面安装 MutationObserver + longtask PerformanceObserver 探针 + 门控控制。 */
async function installPerfProbe(page: Page): Promise<void> {
  await page.evaluate(() => {
    const probe: PagePerfProbe = {
      streaming: false,
      batches: 0,
      records: 0,
      longTaskSupported: false,
      longTasks: [],
      streamStartedAt: 0,
      streamEndedAt: 0,
      idleStartedAt: 0,
      idleEndedAt: 0,
    };
    const w = window as unknown as PerfProbeWindow;
    w.__perfProbe = probe;

    const mo = new MutationObserver((records) => {
      if (!probe.streaming) return;
      probe.batches += 1;
      probe.records += records.length;
    });
    mo.observe(document.body, { childList: true, subtree: true, characterData: true });

    const supported = (
      PerformanceObserver as unknown as { supportedEntryTypes?: readonly string[] }
    ).supportedEntryTypes;
    probe.longTaskSupported = Array.isArray(supported) && supported.includes('longtask');
    if (probe.longTaskSupported) {
      const po = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          probe.longTasks.push({ start: entry.startTime, duration: entry.duration });
        }
      });
      po.observe({ type: 'longtask' });
    }

    w.__perfProbeControl = {
      startStreaming: () => {
        probe.batches = 0;
        probe.records = 0;
        probe.streamStartedAt = performance.now();
        probe.streamEndedAt = 0;
        probe.streaming = true;
      },
      stopStreaming: () => {
        // 同步排空 MutationObserver 待派发记录（避免 done 尾批漏计）
        if (probe.streaming) {
          const pending = mo.takeRecords();
          if (pending.length > 0) {
            probe.batches += 1;
            probe.records += pending.length;
          }
        }
        probe.streamEndedAt = performance.now();
        probe.streaming = false;
      },
      startIdle: () => {
        probe.idleStartedAt = performance.now();
        probe.idleEndedAt = 0;
      },
      stopIdle: () => {
        probe.idleEndedAt = performance.now();
      },
    };
  });
}

/** 调用页面内的探针控制函数（门控）。 */
async function probeControl(
  page: Page,
  action: 'startStreaming' | 'stopStreaming' | 'startIdle' | 'stopIdle',
): Promise<void> {
  await page.evaluate((name) => {
    const w = window as unknown as PerfProbeWindow;
    w.__perfProbeControl?.[name]();
  }, action);
}

async function readPerfProbe(page: Page): Promise<PagePerfProbe> {
  return page.evaluate(() => {
    const probe = (window as unknown as PerfProbeWindow).__perfProbe;
    if (!probe) throw new Error('perf probe not installed');
    return {
      streaming: probe.streaming,
      batches: probe.batches,
      records: probe.records,
      longTaskSupported: probe.longTaskSupported,
      longTasks: [...probe.longTasks],
      streamStartedAt: probe.streamStartedAt,
      streamEndedAt: probe.streamEndedAt,
      idleStartedAt: probe.idleStartedAt,
      idleEndedAt: probe.idleEndedAt,
    };
  });
}

test.describe('perf budget (stub deep)', () => {
  let app: ElectronWithStub['app'];
  let page: ElectronWithStub['page'];
  let stub: ElectronWithStub['stub'];
  let sessionId: string;

  test.beforeAll(async () => {
    ({ app, page, stub } = await launchElectronWithStub());
    // 与 deep/chat.spec.ts 相同的最小设置（chat 端点 + 选中模型），否则输入框禁用
    await page.evaluate(() => {
      window.localStorage.setItem(
        'sage-settings',
        JSON.stringify({
          streaming: true,
          autoMemory: true,
          confirmDelete: true,
          compactMode: false,
          endpoints: [
            {
              id: 'ep-deep-e2e',
              name: 'Deep E2E Stub',
              baseUrl: 'http://127.0.0.1:9/v1',
              apiKey: 'sk-deep-e2e',
              discoveredModels: [],
              lastDiscoveredAt: null,
            },
          ],
          modelSelections: {
            chatModel: { endpointId: 'ep-deep-e2e', modelId: 'stub-model' },
            visionModel: { endpointId: null, modelId: null },
            embeddingModel: { endpointId: null, modelId: null },
          },
          maxContext: 4096,
          temperature: 0.7,
          proxyMode: 'system',
          proxyUrl: '',
          tlsVersion: '1.2',
          wiki: { useFolderPicker: true },
          version: '3.0.0',
        }),
      );
      window.localStorage.setItem('sage-settings.migrated_to_backend', new Date().toISOString());
    });
    await page.reload();
  });

  test.beforeEach(async () => {
    sessionId = crypto.randomUUID();
    await page.goto(`http://localhost:1420/#/chat?session=${sessionId}`);
    await expect(page).toHaveURL(/http:\/\/localhost:1420\/#\/chat$/);
    await expect(page.locator('[data-testid="chat-input"]')).toBeEnabled({ timeout: 30_000 });
  });

  test.afterAll(async () => {
    await app?.close();
    stub?.stop();
  });

  test('长流式渲染满足性能预算（CPU 4x 降速 / mutation 合批 / 长任务 / 空闲长任务 / 内容完整）', async () => {
    const testInfo = test.info();
    // 预热：先发一条普通消息走完渲染管线（首次 markdown/流式气泡渲染的一次性
    // 冷启动成本不进入预算窗口），然后在新会话里测量正式长流。
    await page.locator('[data-testid="chat-input"]').fill('warmup');
    await page.locator('[data-testid="chat-send"]').click();
    await expect(page.locator('[data-testid="chat-message-assistant"]').last()).toContainText(
      'hello from stub backend fixture',
      { timeout: 30_000 },
    );
    sessionId = crypto.randomUUID();
    await page.goto(`http://localhost:1420/#/chat?session=${sessionId}`);
    await expect(page).toHaveURL(/http:\/\/localhost:1420\/#\/chat$/);
    await expect(page.locator('[data-testid="chat-input"]')).toBeEnabled({ timeout: 30_000 });

    let restoreThrottle: (() => Promise<void>) | null = null;
    try {
      restoreThrottle = await applyCpuThrottle(page, CPU_THROTTLE);
      await installPerfProbe(page);
      await probeControl(page, 'startStreaming');

      const startedAt = Date.now();
      await page.locator('[data-testid="chat-input"]').fill(PERF_MESSAGE);
      await page.locator('[data-testid="chat-send"]').click();
      const lastToken = `tok${String(PERF_STREAM_CHUNKS - 1).padStart(4, '0')}`;
      // 流式进行中的光标必须出现（同时证明下面的"光标消失"确实是 end-of-stream 信号）
      await expect(page.locator('[data-testid="stream-cursor"]')).toHaveCount(1, {
        timeout: 30_000,
      });
      await expect(page.locator('[data-testid="chat-message-assistant"]').last()).toContainText(
        lastToken,
        { timeout: 30_000 },
      );
      // 真正的流结束信号：done → finishStream → clearStream 后流式光标消失
      // （含 done 全量 content 的整段重渲染 commit，避免漏计尾部尖峰）。
      await expect(page.locator('[data-testid="stream-cursor"]')).toHaveCount(0, {
        timeout: 30_000,
      });
      const durationMs = Date.now() - startedAt;
      await probeControl(page, 'stopStreaming');

      // 内容完整性：240 个 token 全序渲染（无丢 / 无重 / 不乱序）
      const assistantText = await page
        .locator('[data-testid="chat-message-assistant"]')
        .last()
        .innerText();
      const tokens = assistantText.match(/tok\d{4}/g) ?? [];
      const completedContent =
        tokens.length === PERF_STREAM_CHUNKS &&
        tokens.every((token, index) => token === `tok${String(index).padStart(4, '0')}`);

      // 空闲窗口：无交互观察 PERF_IDLE_WINDOW_MS，按时间戳归类 idle 长任务
      await probeControl(page, 'startIdle');
      await page.waitForTimeout(PERF_IDLE_WINDOW_MS);
      await probeControl(page, 'stopIdle');

      const probe = await readPerfProbe(page);
      const inWindow = (
        task: { start: number; duration: number },
        start: number,
        end: number,
      ): boolean => task.start >= start && task.start <= end;
      const streamLongTasks = probe.longTasks.filter((t) =>
        inWindow(t, probe.streamStartedAt, probe.streamEndedAt),
      );
      const idleLongTasks = probe.longTasks.filter((t) =>
        inWindow(t, probe.idleStartedAt, probe.idleEndedAt),
      );

      const sample: StreamingPerfSample = {
        chunks: PERF_STREAM_CHUNKS,
        durationMs,
        mutationBatches: probe.batches,
        mutationRecords: probe.records,
        longTaskSupported: probe.longTaskSupported,
        longTaskCount: streamLongTasks.length,
        longestTaskMs: Math.max(0, ...streamLongTasks.map((t) => t.duration)),
        idleLongTaskCount: idleLongTasks.length,
        idleLongestTaskMs: Math.max(0, ...idleLongTasks.map((t) => t.duration)),
        completedContent,
      };

      const summary = summarizeStreamingPerfSample(sample, PERF_BUDGET);
      console.log(summary);
      await testInfo.attach('perf-budget-sample', {
        body: JSON.stringify(sample, null, 2),
        contentType: 'application/json',
      });

      const evaluation = evaluateStreamingPerfBudget(sample, PERF_BUDGET);
      expect(evaluation.violations, summary).toEqual([]);
      expect(evaluation.pass, summary).toBe(true);
    } finally {
      await restoreThrottle?.();
    }
  });
});
