# 预算化性能 e2e：mutation batch 计数 / longtask / 空闲长任务 / CDP CPU 4x

> 2026-12-25 新增（§246 后续路线第 5 项，收官）。依赖 §246 P0 渲染层合批、
> §249 订阅拆分、§250 长会话虚拟化、§251 后端 NDJSON 合批。main / win7 同内容。

## 一、问题与目标

§246 系列落到第四轮后仍缺**预算化性能 e2e** —— 流式渲染的性能回归（合批被
绕过、每 chunk 重渲染整页、长任务冻结）只能人工感知。本项参考 openclaw
`bench-control-ui-engines.ts` 的预算化探针口径，在 Electron stub-deep tier
增加一条可重复的性能预算 e2e：

- **慢 CPU 模拟**：CDP `Emulation.setCPUThrottlingRate` 4x（经被测 `page`
  自身 `context().newCDPSession(page)` 发送 —— 精确命中主窗口渲染进程）；
- **mutation batch 计数**：`MutationObserver` 统计流式窗口内回调批次 / record
  数 —— 直接验证渲染层 50ms 合批（§246 P0）未被回归（批次必须显著小于 chunk
  数，240 chunk 实测 ~33 批）；
- **longtask / idle longtask**：`PerformanceObserver('longtask')` **无条件**
  记录（不依赖回调派发时刻的门控），测试侧按
  `streamStartedAt/streamEndedAt` 与 `idleStartedAt/idleEndedAt` 时间戳窗口
  归类，避免漏计 `done` 尾批或把流式尾任务误记为 idle；
- **内容完整性**：240 token 全序渲染（无丢/重/乱序）；
- **流墙钟时长**：从发送到流真正结束（`done` → `finishStream` → `clearStream`
  后流式光标 `data-testid="stream-cursor"` 消失）的墙钟时长。

## 二、模块与接口

### 2.1 `electron/perfBudget.ts`（新建，纯模块）

- `StreamingPerfSample`（chunks / durationMs / mutationBatches / mutationRecords
  / longTaskSupported / longTaskCount / longestTaskMs / idleLongTaskCount /
  idleLongestTaskMs / completedContent）
- `StreamingPerfBudget` + `STREAM_PERF_BUDGET` 常量（见 §三）
- `evaluateStreamingPerfBudget(sample, budget?)` → `{ pass, violations }`
  （逐维违规描述；`longTaskSupported=false` 时流式与空闲长任务两维一并跳过，
  不伪造 0）
- `summarizeStreamingPerfSample` → 单行 `PERF_BUDGET ...` 报告（CI 日志可 grep）
- 常量：`PERF_STREAM_MARKER='__PERF_STREAM__'`、`PERF_STREAM_CHUNKS=240`、
  `PERF_STREAM_DELAY_MS=12`、`PERF_IDLE_WINDOW_MS=1200`、`CPU_THROTTLE_RATE=4`、
  `LONG_TASK_TARGET_MS=50`（openclaw 理想目标 = 50ms × rate = 200ms）。

### 2.2 `tests/electron/stub_modules/perf_stream.py`（新建）+ `chat.py` 接线

- 新增 `__PERF_STREAM__[:chunks[:delay_ms]]` 长流标记（`perf_stream.py`，
  保持 `chat.py` 在 800 行棘轮上限内）：stub 逐 chunk flush `content_delta`
  （`delay_ms` 间隔）→ `done`（全量 content）；**stub 不做合批**（必须由渲染层
  合批器吸收 token 节奏）。每 20 token 插段落空行（贴近真实回答，
  `splitStableChunks` 可切稳定块）；token 文本 `tok0000 `…
  `tok{chunks-1:04d} `。
- `chat.py` 只加 import + `_attach_stream` 分支（`__PERF_STREAM__` →
  `handle_perf_stream`，放在 `__PERM_TEST__` 之前；同时带 `__QUESTION_TEST__`
  与 perf 标记时走 question 分支——可接受）。
- **顺带修复**：补 `GET /api/v1/sessions/{sid}/model`（`session_get_model`，
  返回 `{session_id, model: None}`，对齐 `SessionModelWire`）。此前 stub 缺该
  路由 → `sessionApi.getModelOverride` 走 `withRetry`（1s+2s+4s）退避 7s 才
  开始建流，所有 stub chat 发送都被拖慢 7s（并污染任何计时）。
- 边界钳制：chunks 1..2000、delay 0..200ms。

### 2.3 `tests/electron/tiers/stub/deep/perf-budget.spec.ts`（新建）

- `beforeAll`：`launchElectronWithStub()` + 种入 localStorage 设置（同
  deep/chat.spec）后 reload。
- 测试流程：预热消息（普通发送走完整渲染管线，排除首次模块加载冷启动）→
  新会话 → `applyCpuThrottle(page, 4)`（`page.context().newCDPSession(page)`
  - `Emulation.setCPUThrottlingRate { rate: 4 }`；返回复位函数 1x + detach，
    `finally` 调用）→ 页面注入探针：MutationObserver（`document.body` 的
    `childList/subtree/characterData`，`streaming` 门控计数）+ 无条件 longtask
    `PerformanceObserver` + 控制函数 `__perfProbeControl.{startStreaming,
stopStreaming, startIdle, stopIdle}`（`stopStreaming` 先 `mo.takeRecords()`
    同步排空待派发记录再打 `streamEndedAt`）→ `startStreaming` → 发送
    `__PERF_STREAM__:240:12` → 断言流式光标 `stream-cursor` 出现（流进行中）→
    等末 token `tok0239` → 等 `stream-cursor` 计数为 0（**真正的流结束信号**，
    含 `done` 全量 content 的整段重渲染 commit）→ `durationMs` 计时 → 全序
    完整性校验（`tokens.length===240 && tokens.every((t,i)=>t ===
'tok'+pad(i))`）→ `startIdle` → 1200ms 无交互 → `stopIdle` → 读探针、按
    时间戳归类 stream/idle 长任务 → 组装 `StreamingPerfSample` →
    `console.log(PERF_BUDGET 行)` + `testInfo.attach('perf-budget-sample')` →
    `evaluateStreamingPerfBudget` 断言。
- 本地标定旋钮：`SAGE_PERF_CPU_THROTTLE=1` 做基线对照（默认 4；非 >=1 的
  非法值回退 4x；覆盖值仅影响样本与报告展示的 `cpuThrottle=`，预算阈值仍按
  4x 标定）。

## 三、预算（2026-12-25 本机 4x 降速多次实测标定）

| 维度              | 实测      | 预算                         | 依据                                                                                                                        |
| ----------------- | --------- | ---------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| durationMs        | ~4.2–4.6s | ≤ 10000                      | 2× 余量；能抓住 stub 缺路由 7s 退避 / 流卡死类回归（曾达 11.5s）                                                            |
| mutationBatches   | 31–34     | ≤ 140 且硬断言 < chunks(240) | 渲染层 50ms 合批生效（240 chunk → ~33 批）；逐 chunk 回归必 ≥ 240                                                           |
| mutationRecords   | 156–164   | ≤ 800                        | 4× 余量                                                                                                                     |
| longTaskCount     | 9–12      | ≤ 25                         | 2× 余量                                                                                                                     |
| longestTaskMs     | 296–396   | ≤ 800（= 50×4×4）            | Vite dev 未压缩 + 4x 降速下发送首帧 / done 整段重渲染为主要尖峰；openclaw 理想 200ms 为 dev 模式不可达目标，按实测 ~2× 余量 |
| idleLongTaskCount | 0         | ≤ 2                          | 空闲窗口（1200ms）无轮询长任务；容忍罕见抖动                                                                                |
| idleLongestTaskMs | 0         | ≤ 150                        | 容忍罕见轮询抖动                                                                                                            |
| completedContent  | true      | 必真                         | 240 token 全序、无重无丢                                                                                                    |

探针不可用（`longtask` 不支持）时流式与空闲长任务两维跳过，报告显示 `n/a`
（不伪造 0）。

## 四、测试

- 新增 `electron/__tests__/perfBudget.test.ts`（13）：常量/预算健全性（理想
  目标 200ms / 批次阈值 < chunks）、合样本通过、逐维违规（内容不完整 / 时长 /
  batches / batches≥chunks 合批回归 / chunks=0 不比较 / records / longtask
  时长与数量 / longtask 不支持跳过流式+空闲 / idle 时长与数量）、单行报告格式
  （含流式+空闲 n/a 分支）。
- 新增 `perf-budget.spec.ts`（electron-stub-deep）：本地多次实跑通过
  （`PERF_BUDGET chunks=240 durationMs=4235/10000 mutationBatches=33/140
mutationRecords=156/800 longTasks=11/25 longestTaskMs=317/800
idleLongTasks=0/2 idleLongestTaskMs=0/150 completed=1 cpuThrottle=4x`）；
  现有 `stub/deep/chat.spec.ts` 回归通过（且因 stub 路由修复从 ~17s 降到 10s）。
- `tsc --noEmit`（app + electron）、eslint 0 error、architecture-check 通过。
- `tests/electron/test_stub_backend.py` 49 passed / 1 failed
  （`test_stream_session_not_found` 期望 404 但 `_create_stream` 在 main 上就
  自动建会话 permissive —— **既有失败**，与本次改动无关）。

## 五、范围与边界

- 该 e2e 跑在 Vite dev server + xvfb/软件合成 + 4x 降速环境：绝对数值只代表
  该可比条件（budgets 已按此标定）；生产构建预期远低于这些数值。
- 仅 stub-deep tier（`npm run test:pr` 已含）；纯预算评估逻辑在
  electron/**tests** 由 vitest 覆盖（tests/electron 被 vitest exclude）。
- 不修改应用代码（只有 stub 补齐 `session_get_model` 路由这一测试基建修复）。

## 六、评审（code-reviewer）

0 CRITICAL / 2 HIGH / 3 MEDIUM / 4 LOW，全部处理：

- HIGH-1：流式窗口关门早于 `done`（`tok0239` 到达即关门，`done` 整段重渲染
  尖峰漏计/idle 误归属）→ 以 `stream-cursor` 出现→消失作为流结束信号（含
  `done`+`finishStream`+`clearStream` commit）+ longtask 无条件记录按时间戳
  窗口归类 + `stopStreaming` 前 `mo.takeRecords()` 排空。
- HIGH-2：`BrowserWindow.getAllWindows()[0]` 可能选到 DevTools/pet 等非主
  窗口（CPU 降速静默失效）→ 改用 `page.context().newCDPSession(page)` 直接
  对被测 page 施加降速（失败即抛错）。
- MEDIUM：`applyCpuThrottle` 移入 try/finally（失败也复位 + detach 独立
  try/finally）；`SAGE_PERF_CPU_THROTTLE` 校验（>=1 有限数，非法回退 4x）并
  透传到报告/evaluate 的 budget；idle 次数预算 1→2。
- LOW：内容全序断言；`longTaskSupported=false` 时 idle 维度同样 n/a（summary
  - evaluate）；chunks=0 单测；`test.info()` 替空 fixture、toContainText 超时
    90s→30s、文档次数措辞与 README 无关转义清理。
