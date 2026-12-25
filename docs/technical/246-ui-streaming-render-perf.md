# UI 流式渲染性能优化：增量合批 / 单次写入 / 重型块防抖 / 轮询守卫

> 2026-12-23 新增（Win7 安装包 UI 偶尔卡顿分析 → 第一轮 P0 落地；main #3987
> `22332a9ab` / win7 #3992 同步）。后续项（GPU 策略分层 / CSS 收口 /
> Chat 页订阅拆分 / 后端合批 / 预算化性能 e2e）见文末「后续路线」。

## 一、背景与根因

Win7 安装包 UI 时不时卡顿，代码走查 + 参考项目调研（ZCode / openclaw /
deepseek-harness）定位到四条叠加原因：

1. **流式更新无节流**：后端每个 LLM token chunk 产一条 `content_delta`（或
   `reasoning_delta` / `tool_call_delta`），经 NDJSON 中继逐条 IPC 到渲染层；
   `useChat` 每事件连写 2–3 次 store（`setStreamingMeta` agent/iteration →
   `appendContent` → `setStreamingMeta` state），且订阅整个 `SessionStreamSlots`
   → 每个 delta 重渲染整个 Chat 页 + 流式气泡 markdown 全量重解析。
2. **冗余写与无防抖**：`setStreamingMeta` 不比较新旧值（每事件无条件新对象）；
   流式气泡内 `ShikiCodeBlock` / `MermaidDiagram` 内容每次变化立即重算高亮/图表。
3. **常驻轮询无条件 set**：`runDirectoryStore.refresh` 每 3s 替换 `runs` 数组、
   `taskCenterStore.registerShell` 每次重建 tasks 对象 → 订阅方周期无谓重渲染。
4. **软件合成放大**：`electron/main.ts` 全平台 `app.disableHardwareAcceleration()`
   - `--disable-gpu`（win7 另叠 `disable-gpu-compositing`）→ 全部绘制/滚动走 CPU；
     `backgroundThrottling:false` + 关闭 `CalculateNativeWinOcclusion` → 后台全速跑
     （属后续「GPU 策略分层」议题，本轮未动）。

参考实现：ZCode `continuousStreamCoalescer`（16ms/4KB/128 事件 + barrier）、
deepseek-harness `createSnapshotStore({flush:'raf'})` + 3 帧发布、
openclaw `ChatRunPresentation.publish('animation-frame')` + 80ms tool 节流。

## 二、模块与接口

### 2.1 `src/features/send-message/streamDeltaCoalescer.ts`（纯模块）

- 常量：`STREAM_DELTA_FLUSH_MS = 50`（≈20Hz）、`STREAM_DELTA_MAX_CHARS = 4096`。
- `createStreamDeltaCoalescer({ onFlush, flushMs?, maxChars? })` →
  `{ accept(evt), flushNow(), dispose(), hasPending() }`。
- `accept(evt)`：
  - `content_delta`（`evt.content` 非空）/ `reasoning_delta` / `reasoning`
    （`evt.reasoning` 非空）/ `tool_call_delta`（`tool_call_delta.index` 有限数，
    归一化为 `ToolCallArgsDelta` 同 `applyTransparencyAndToolEvents` 口径）
    → 进入缓冲、启动/保持 50ms 定时器；字符数（content+reasoning）≥ 4KB 立即
    flush；返回 `true`（调用方直接 return）。
  - 其它任意事件 → 先 `flushNow()`（**barrier**，把缓冲增量同步落盘）再返回
    `false`，调用方随后走既有处理逻辑。状态切换 / 终态（`done` / `failed` /
    `step_done` / `acting` / `observing` / `retry`…）之前，之前的增量必然先行
    应用，与逐条投递终态等价。
- `StreamDeltaBatch`：`{ content, reasoning, toolArgs, state, agentMeta }`；
  `agentMeta` 捕获语义对齐原主路径 `if (evt.agent_id || evt.iteration)` →
  `{ currentAgentId: evt.agent_id ?? null, iteration: evt.iteration ?? 0 }`。

### 2.2 `src/features/send-message/streamDeltaApply.ts` + store action

- `applyStreamDeltaToSessions(sessions, sessionId, messageId, patch)`：纯状态迁移，
  一批增量在**一次 set** 内完成：
  - `contentDelta` 追加 / `replaceContent=true` 时全量替换（首 token 替换占位符）
    / `contentFull` 全量（重接路径 acc）；
  - `reasoningDelta` / `reasoningFull` 同构；
  - `toolArgs` 顺序折叠 `applyToolCallArgsDelta` 进 `streamingToolDrafts`；
  - `state` / `currentAgentId` / `iteration`；非 `retry` 状态触发 retryInfo
    自动清除（`retryInfo=null` + `retryInfoClearedAt`，同 `setStreamingMeta`）；
  - 字段全等 / messageId 不匹配 → 返回 `null`（保持原引用，不通知订阅）。
- `hasStreamingMetaChange(streaming, patch)`：`setStreamingMeta` 的「无变化即
  no-op」守卫（5 个可写字段 `Object.is` 全等且无 retry 自动清除才拦截）。
- `chatStreamStore.ts`：新增 `applyStreamDelta(sessionId, messageId, patch)`
  action（薄委托 `applyStreamDeltaToSessions`）；`setStreamingMeta` 入口加守卫。

### 2.3 接线

- `useChat.ts` 主路径：`sendMessage` 内创建合批器，`onFlush` 调
  `applyStreamDelta`（content 首包 `replaceContent: !hasRealContent`，flush 后
  置 `hasRealContent = true`）；`onEvent` 顶部
  `if (coalescer.accept(evt)) return;`；`finishStream` 入口
  `flushNow() + dispose()`（`onError` / interrupt / catch 兜底同路径）。
- `chatStreamRuntime.ts` 重接路径：`reattachActiveStream` 同法创建合批器；
  `acc` / `accReasoning` 在 accept **之前**按原条件累加（中断时全量不丢），
  flush 用 `contentFull/reasoningFull` 写 store；`finishReattach` 先
  flush + dispose；`reasoning_final` 保留（barrier 后整体 replace）。
- `deriveStreamMessages.ts`：`derivedMessages` 从 `useChat.ts` 抽出的纯函数
  （行为逐行等价；同时释放 useChat.ts 架构基线行数）。

### 2.4 重型块防抖

- `ShikiCodeBlock.tsx`：高亮 effect 120ms trailing 防抖（`HIGHLIGHT_DEBOUNCE_MS`），
  effect 起始 `setHighlightedHtml(null)`（防抖窗口内回退渲染当前 children 的
  plain `<pre>`，复用实例切文件时不显示旧快照）。
- `MermaidDiagram.tsx`：渲染 effect 250ms trailing 防抖
  （`MERMAID_RENDER_DEBOUNCE_MS`），effect 起始 `setSvg(null)`（窗口内显示
  loading 骨架，不显示/导出旧图）。

### 2.5 轮询相等守卫

- `runDirectoryStore.refresh`：`runs` JSON 相等时不替换数组引用（仅刷新
  `generatedAt`/`loading`/`error`）。
- `taskCenterStore.registerShell`：与现条目逐字段比较（id/kind/title/startedAt/
  status/shellId/exitCode/finishedAt，`finishing` 强制落盘），全等返回原 state。

## 三、语义保证与测试

- barrier + 终态前 flush + `dispose` 保证与逐条投递等价；`hasRealContent`
  占位符替换、retryInfo 自动清除、`reasoning_final` 整体替换语义不变。
- 新增测试：`streamDeltaCoalescer.test.ts`（合批/上限即时 flush/barrier/dispose/
  agentMeta/toolArgs 归一化）、`streamDeltaApply.test.ts`、
  `chatStreamStore.streamDelta.test.ts`（单次 set 订阅计数=1 / 守卫）、
  `useChat.streamBatch.test.ts`（窗口内多条 delta 一次 store 更新 + barrier 同步
  落盘）、`MermaidDiagram.debounce.test.tsx`；既有 useChat 测试的增量即时断言
  改 `waitFor`（streamingAndGates / stepByStep / reattach）。
- 架构基线：`useChat.streamingAndGates.test.ts` 962→971（main / win7 同实测 971，
  `split('\n').length` 口径）。
- 验证：main 本地 send-message 48 文件 / 361 例、widgets/chat+markdown 235 文件 /
  1361 例、task-center+orchestration+session+Chat.auto-scroll 93 文件 / 671 例；
  win7 本地 308 文件 / 1946 例；`typecheck` / `lint`（0 error）/
  `architecture-check` / `check-font-scale` / `vite build` 全过；code-reviewer
  审查 0 CRITICAL / 0 HIGH（防抖陈旧快照 MEDIUM 已修）。

## 四、后续路线（独立 PR）

1. **GPU 策略分层**：~~参考 ZCode `desktopChromiumHardwareAccelerationEnabled`
   （默认开、启动最早期读盘），复用 `compatProfile` + unclean-boot 自动回落；
   win7 默认保守关、提供开关（需真机验证闪退回归）~~ → **已落地，见 §247**
   （2026-12-23：非 Win7 默认硬件加速、Win7 默认保守 + 开关/`SAGE_ENABLE_GPU`、
   unclean-boot 自动回落、`SAGE_DISABLE_GPU` 逃生门）。
2. **CSS 收口**：~~`backdrop-blur` 收口 CSS 变量按性能档位关闭；持续动画降级；
   消息项 `content-visibility: auto`；长会话窗口化/虚拟化（ZCode live-tail 模式）~~
   → **已落地，见 §248 + §250**（2026-12-24/25：软件渲染性能档
   `html[data-perf='software']` + backdrop-blur 变量化 + 动画降级 + 消息项
   content-visibility（§248）；长会话按 turn 行 `@tanstack/react-virtual` 虚拟
   滚动 + live tail 常驻文档流 + jump `revealMessage` 重试（§250））。
3. **Chat 页订阅拆分**：~~流式气泡自订阅 content/reasoning（`useChat` 不再订阅
   整个 slots），MessageList memo 组合~~ → **已落地，见 §249**（2026-12-24：
   `streamSlotsView` 结构性切片 + `Message` 叶子自订阅 overlay；`useChat` /
   `SessionItem` / `useUnifiedTasks` 只订阅结构性字段，flush 期间 Chat 页零重渲染）。
4. **后端/relay 层合批**：~~16–30ms / 4KB 上限 + barrier + 语义等价测试~~ →
   **已落地，见 §251**（2026-12-25：`chat_stream_batching.py` 在后端 attach
   生成器出口合并连续 delta（24ms 窗口 / 4096 字符上限 / barrier），事件形状
   不变、渲染层与 Electron relay 零改动；含语义等价折叠测试）。
5. **预算化 e2e**：~~openclaw 式 mutation batch 计数 / idle longtask / CDP CPU 4x
   降速慢 CPU 模拟~~ → **已落地，见 §252**（2026-12-25：`electron/perfBudget.ts`
   预算评估 + stub-deep `perf-budget.spec.ts`（CPU 4x / mutation 批次 /
   longtask + idle / 240 token 完整性 / 时长预算）+ stub `__PERF_STREAM__`
   长流标记；§246 后续路线全部收官）。
