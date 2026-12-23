# UI 流式渲染性能优化（P0：流式合批 + 冗余写入收敛 + 重型块防抖 + 空闲守卫）

## 背景与目标

Win7 安装包 UI 时不时卡顿，代码走查 + 参考项目调研（`/home/fz/project/agent` 下 ZCode /
openclaw / deepseek-harness）定位到四条叠加原因：

1. **流式更新无节流**：后端每个 LLM token chunk 产一条 `content_delta`，经 NDJSON 中继逐条
   IPC 到渲染层；`useChat` 每个事件里连写 2–3 次 store（`setStreamingMeta` agent/iteration →
   `appendContent` → `setStreamingMeta` state），且订阅整个 `SessionStreamSlots` →
   **每个 delta 重渲染整个 Chat 页 + MessageList + 流式气泡的 markdown 全量重解析**。
   （参考：ZCode `continuousStreamCoalescer` 16ms/4KB/128 事件 + barrier；deepseek-harness
   `createSnapshotStore({flush:'raf'})` + 3 帧发布 + `usage/finish → 'none'`；
   openclaw `ChatRunPresentation.publish('animation-frame')` + toolStream 80ms 节流。）
2. **冗余 store 写入**：`setStreamingMeta` 不比较新旧值，每事件无条件产生新对象；流式气泡内
   `ShikiCodeBlock` / `MermaidDiagram` 在 children/code 变化时立即重跑高亮/图表渲染（无防抖）。
3. **常驻轮询无条件 set**：`runDirectoryStore.refresh` 每 3s 无条件替换 `runs` 数组、
   `taskCenterStore.registerShell` 每次轮询重建 tasks 对象 → 订阅方（Chat 页等）每 3s 无谓
   重渲染，哪怕数据没变。
4. 软件合成（win7 强制关 GPU）放大以上所有开销（GPU 策略属后续独立 PR，需真机验证）。

**本次目标**（低风险、纯渲染层 + 纯状态层）：

- 流式 `content_delta` / `reasoning_delta` / `reasoning` / `tool_call_delta` 在渲染层按
  **50ms 窗口**合批（上限 4KB 提前 flush），所有非增量事件作为 **barrier** 先 flush 再处理，
  保证事件顺序与终态语义逐字节等价。
- 每批一次 store 写入（新增 `applyStreamDelta` 单 action：content/reasoning/toolArgs/meta/
  retry 清除一次完成）；`setStreamingMeta` 增加「无变化即 no-op」守卫，消除每事件冗余写入。
- `ShikiCodeBlock` 高亮 120ms trailing 防抖；`MermaidDiagram` 渲染 250ms trailing 防抖。
- `runDirectoryStore.refresh` / `taskCenterStore.registerShell` 增加相等守卫（数据不变不
  `set`）。
- 现有行为、终态、测试语义不回归；测试适配新时序（增量在 flush 窗口后可见，barrier 前 /
  终态前自动 flush）。

**不在本次范围（后续 PR）**：

- GPU 策略分层（ZCode 式设置开关 + `compatProfile` 联动）——需 Win7 真机验证闪退回归。
- CSS 收口（`backdrop-blur` 按性能档位关闭、动画降级、`content-visibility` / 虚拟化）。
- Chat 页订阅彻底拆到叶子组件（需重构 `Chat.tsx` 结构，先量化合批收益后再评估）。
- 后端 / 主进程 relay 层合批（ZCode 16ms coalescer 思路，需后端测试基建）。
- 预算化 e2e（openclaw 式 mutation batch 计数 / idle longtask / `--cpu-rates` 慢 CPU 模拟）。

## 参考实现（/home/fz/project/agent）

| 做法 | 参考位置 |
|---|---|
| 通道层合批 16ms / 4KB / 128 事件 + 不可合并事件作 barrier | `ZCode/packages/services/src/session/continuousStreamCoalescer.ts` |
| 合批语义等价黄金测试（applyAll(s, coalesce(ds)) == applyAll(s, ds)） | `ZCode/packages/shared/src/zcode-protocol-v4/coalesce.ts` |
| store 通知按 rAF 合并（N changes → 1 notification） | `deepseek-harness/packages/client/store/src/client/index.ts:105-130` |
| 高频流式更新 `animation-frame` 发布（跨 3 帧），usage/finish 为 `'none'` | `deepseek-harness/packages/client/ui-conversation/src/client/conversation/assembly.ts:220-240`、`ui-chat/.../assistant.ts:332-336` |
| 文本/结构/工具三类订阅者分离 + rAF 发布 + hidden 时立即 notify | `openclaw/ui/src/pages/chat/chat-run-presentation.ts` |
| 工具流 80ms 节流（trailing 补偿） | `openclaw/ui/src/pages/chat/tool-stream.ts:50,110-130` |
| 隐藏页暂停轮询 | `openclaw/ui/src/lib/reactive/visible-poll.ts` |
| 硬件加速做成用户设置（默认 true，启动最早期读盘） | `ZCode/packages/desktop/src/main/desktopChromiumHardwareAccelerationBootstrap.ts` |

## 涉及文件

- 新增 `src/features/send-message/streamDeltaCoalescer.ts` —— 纯合批器（无 React/store 依赖）
- 新增 `src/features/send-message/streamDeltaApply.ts` —— 纯状态迁移：`applyStreamDeltaToSessions`
  + `hasStreamingMetaChange`
- 新增 `src/features/send-message/deriveStreamMessages.ts` —— 从 `useChat` 抽出的
  `derivedMessages` 纯函数（顺带解决 `useChat.ts` 架构基线行数红线：baseline 1295 / 现行 1294）
- 修改 `src/features/send-message/chatStreamStore.ts` —— 新增 `applyStreamDelta` action（薄委托
  到 `streamDeltaApply.ts`）；`setStreamingMeta` 增加相等守卫（注意基线 1088 / 现行 1083，需保持不超）
- 修改 `src/features/send-message/useChat.ts` —— 主路径 onEvent 接入合批器；finish/错误路径
  flush + dispose；`derivedMessages` 改用抽取后的纯函数
- 修改 `src/features/send-message/chatStreamRuntime.ts` —— 重接路径（`reattachActiveStream`）
  onEvent 接入合批器；`finishReattach` / 中断路径 flush（文件 756 行，≤800 上限，注意行数）
- 修改 `src/widgets/chat/ShikiCodeBlock.tsx` —— 高亮 effect 120ms trailing 防抖
- 修改 `src/widgets/chat/MermaidDiagram.tsx` —— 渲染 effect 250ms trailing 防抖
- 修改 `src/entities/orchestration/runDirectoryStore.ts` —— `refresh` 相等守卫
- 修改 `src/features/task-center/taskCenterStore.ts` —— `registerShell` 相等守卫
- 测试：新增 `streamDeltaCoalescer.test.ts` / `streamDeltaApply.test.ts`；更新
  `useChat.streamingAndGates.test.ts` / `useChat.stepByStep.test.ts` / `useChat.reattach.test.tsx`
  （新时序：增量断言改为 `waitFor` 或在 barrier 后断言）；补 Shiki/Mermaid 防抖用例、store 守卫用例

## 技术设计

### 1. `streamDeltaCoalescer.ts`（纯模块）

```ts
export const STREAM_DELTA_FLUSH_MS = 50;
export const STREAM_DELTA_MAX_CHARS = 4096;

export interface StreamDeltaBatch {
  content: string;        // 本窗口内 content_delta 拼接
  reasoning: string;      // 本窗口内 reasoning_delta/reasoning 拼接
  toolArgs: ToolCallArgsDelta[];  // 本窗口内 tool_call_delta（合法 index 才收）
  state: AgentEvent['state'] | null; // 最后一个被合并事件的 state
  agentMeta: { currentAgentId: string | null; iteration: number } | null; // 同主路径 if (agent_id || iteration)
}

export interface StreamDeltaCoalescer {
  /** 消费增量事件返回 true；非增量事件先 flushNow（barrier）再返回 false。 */
  accept(evt: AgentEvent): boolean;
  /** 同步 flush（顺序屏障 / 终态前调用）。 */
  flushNow(): void;
  /** 清定时器并丢弃缓冲（流终止）。 */
  dispose(): void;
  hasPending(): boolean;
}

export function createStreamDeltaCoalescer(opts: {
  onFlush: (batch: StreamDeltaBatch) => void;
  flushMs?: number;
  maxChars?: number;
}): StreamDeltaCoalescer;
```

规则：

- `accept(evt)`：
  - `state === 'content_delta' && typeof evt.content === 'string' && evt.content` → 并入 `content`；
  - `(state === 'reasoning_delta' || state === 'reasoning') && typeof evt.reasoning === 'string' && evt.reasoning` → 并入 `reasoning`；
  - `state === 'tool_call_delta' && evt.tool_call_delta && Number.isFinite(evt.tool_call_delta.index)` →
    归一化为 `ToolCallArgsDelta` 推入 `toolArgs`（与 `applyTransparencyAndToolEvents` 的归一化同口径：
    id/name/arguments_delta 仅接受 string，agentId 取 evt.agent_id string）；
  - 上述命中：更新 `state`（= evt.state）、`agentMeta`（若 `evt.agent_id || evt.iteration`）、启动/保持
    定时器；`content.length + reasoning.length >= maxChars` 时立即 `flushNow()`；返回 true。
  - 未命中（session_updated / done / failed / retry / heartbeat / step_done / acting / permission /
    编排事件等任意其它事件）：缓冲非空则 `flushNow()`；返回 false。**顺序天然保证**：调用方
    `if (coalescer.accept(evt)) return;` 后走既有处理。
- 定时器：`setTimeout(flushMs)`；`flushNow` 清定时器、重置缓冲、`onFlush(batch)`。
- `dispose`：清定时器、重置缓冲（不 flush）。

### 2. `streamDeltaApply.ts`（纯状态迁移）

```ts
export interface StreamDeltaPatch {
  contentDelta?: string;   // 追加
  contentFull?: string;    // 整体替换（重接路径 acc 全量）
  replaceContent?: boolean; // true 时 contentDelta 视为全量替换（首 token 替换占位符）
  reasoningDelta?: string;
  reasoningFull?: string;
  toolArgs?: ToolCallArgsDelta[]; // 顺序折叠 applyToolCallArgsDelta 进 streamingToolDrafts
  state?: AgentEvent['state'] | null;
  currentAgentId?: string | null;
  iteration?: number;
}

/** 单次 set 内完成 content/reasoning/toolArgs/state/retry 清除；无变化返回 null。 */
export function applyStreamDeltaToSessions(
  sessions: Record<string, SessionStreamSlots>,
  sessionId: string,
  messageId: string,
  patch: StreamDeltaPatch,
): Record<string, SessionStreamSlots> | null;

/** setStreamingMeta 守卫：patch 所有字段与现值 Object.is 相等、且无 retry 自动清除 → false。 */
export function hasStreamingMetaChange(
  streaming: StreamingState,
  patch: Partial<Pick<StreamingState, 'state' | 'currentAgentId' | 'iteration' | 'memory_refs' | 'rag_citations'>>,
): boolean;
```

- 守卫逻辑：`streaming.messageId !== messageId` → null；否则计算 nextStreaming（不可变）；若与
  streaming 所有相关字段全等 → null；否则返回新 `{...sessions, [sessionId]: {...slots, streaming: next}}`。
- retry 自动清除与 `setStreamingMeta` 现有语义一致：`state !== undefined && state !== 'retry' &&
  retryInfo != null` → 清 `_retryHideTimer`、`retryInfo=null`、`retryInfoClearedAt=Date.now()`。
- `setStreamingMeta` 入口插入 `if (!hasStreamingMetaChange(slots.streaming, patch)) return prev;`
  （保持原 autoClear 分支不动，守卫只拦截完全无变化的字节）。

### 3. store 接线（chatStreamStore.ts）

```ts
applyStreamDelta: (sessionId, messageId, patch) =>
  set((prev) => {
    const sessions = applyStreamDeltaToSessions(prev.sessions, sessionId, messageId, patch);
    return sessions ? { sessions } : prev;
  }),
```

### 4. `useChat.ts` 主路径

- `sendMessage` 内（`let hasRealContent = false;` 附近）创建合批器：

```ts
const coalescer = createStreamDeltaCoalescer({
  onFlush: (batch) => {
    const replace = batch.content.length > 0 && !hasRealContent;
    useChatStreamStore.getState().applyStreamDelta(sid, assistantId, {
      ...(batch.content ? { contentDelta: batch.content, replaceContent: replace } : {}),
      ...(batch.reasoning ? { reasoningDelta: batch.reasoning } : {}),
      ...(batch.toolArgs.length > 0 ? { toolArgs: batch.toolArgs } : {}),
      ...(batch.state != null ? { state: batch.state } : {}),
      ...(batch.agentMeta ? { currentAgentId: batch.agentMeta.currentAgentId, iteration: batch.agentMeta.iteration } : {}),
    });
    if (batch.content) hasRealContent = true;
  },
});
```

- onEvent 顶部（`if (finished) return;` 之后）：
  ```ts
  if (coalescer.accept(evt)) return;
  ```
  —— 增量事件被缓冲；非增量事件先 flush 再走原流程（`session_updated` / `step_done` /
  `applyTransparencyAndToolEvents` / `done` 等全部保持原有顺序语义）。
  注意：原顶部 `if (evt.agent_id || evt.iteration) setStreamingMeta(...)` 对增量事件不再执行
  （已并入 batch.agentMeta 在 flush 应用，语义相同）。
- `finishStream`：进入即 `coalescer.flushNow()`（先落盘再读 `streamSnapshot`），末尾
  `coalescer.dispose()`（清 timer）。`handleError`/`catch` 兜底路径也经 `finishStream` 走同一清理。
- `appendContent`/`replaceContent` 保留给非 delta 路径（`done` 兜底 content、uiText 占位覆盖）。

### 5. `chatStreamRuntime.ts` 重接路径

- `reattachActiveStream` 内创建合批器（onFlush 用 `contentFull: acc` / `reasoningFull:
  accReasoning` / `state` 调 `applyStreamDelta`）；`acc`/`accReasoning` 在 accept **之前** 按原
  条件累加（保证中断时全量不丢）。
- onEvent 顶部（`finished` / `session_updated` / `heartbeat` 判断之后）：
  ```ts
  if (coalescer.accept(evt)) return;
  ```
  删除原 content_delta / reasoning_delta 分支里逐条 `replaceContent`/`replaceReasoning` +
  `setStreamingMeta` 的调用（改为合批器统一处理）；`reasoning_final` 保留（barrier 后 replace）。
- `handle.finish` 与 `finishReattach` 入口 `coalescer.flushNow()`；终态后 `dispose()`。

### 6. 重型块防抖

- `ShikiCodeBlock`：`useEffect` 内 `setTimeout(..., 120)` trailing 防抖后再 `getHighlighter()` +
  `codeToHtml`；cleanup 清 timer + 取消标记。首次渲染同样延迟 120ms（之前是异步已存在延迟）。
- `MermaidDiagram`：`code`/`theme` 变化的 render effect 改为 `setTimeout(..., 250)` trailing；
  cleanup 清 timer + `cancelled`。

### 7. 空闲守卫

- `runDirectoryStore.refresh`：`resp.runs` 与当前 `get().runs` 结构相等（JSON 序列化比较，≤50 条）
  时保持 `runs` 引用与 `generatedAt` 不变（不 set）；错误分支照旧。
- `taskCenterStore.registerShell`：计算 next 条目后与 existing 逐字段比较（id/kind/title/
  startedAt/status/shellId/exitCode/finishedAt）；全等返回 `state`（no-op）。

## 实施步骤

- [x] 1. 新建 `streamDeltaCoalescer.ts` + `__tests__/streamDeltaCoalescer.test.ts`（fake timers：
      合批/定时 flush/超限立即 flush/barrier 顺序/dispose/agentMeta 捕获/toolArgs 归一化）
- [x] 2. 新建 `streamDeltaApply.ts` + `__tests__/streamDeltaApply.test.ts`（append/replace/full/
      toolArgs/state/retry 清除/无变化 null/`hasStreamingMetaChange` 各分支）
- [x] 3. `chatStreamStore.ts`：新增 `applyStreamDelta`（interface + impl）+ `setStreamingMeta` 守卫；
      控制行数 ≤ baseline（1088）
- [x] 4. 新建 `deriveStreamMessages.ts`，`useChat.ts` 改用之（release line budget）
- [x] 5. `useChat.ts` 主路径接入合批器（onEvent / finishStream / dispose）
- [x] 6. `chatStreamRuntime.ts` 重接路径接入合批器（保持 ≤800 行）
- [x] 7. 更新受影响测试（streamingAndGates / stepByStep / reattach）并跑通相关 vitest
- [x] 8. `ShikiCodeBlock.tsx` 120ms 防抖 + `MermaidDiagram.tsx` 250ms 防抖 + 测试适配
- [x] 9. `runDirectoryStore.ts` / `taskCenterStore.ts` 相等守卫 + 新用例
- [x] 10. 全量校验：`npx vitest run`（相关目录）、`npm run lint`、`node scripts/architecture-check.mjs`、
        `npm run build`（tsc）

> 实施记录（2026-12-23）：code-review 未发现 CRITICAL/HIGH；按 MEDIUM 建议在
> ShikiCodeBlock / MermaidDiagram 的防抖 effect 起始清空旧输出快照（防止复用实例
> 在防抖窗口内显示/导出旧文件的高亮或旧图），并补 `useChat.streamBatch.test.ts`
> 锁定「窗口内多条 delta 一次 store 更新 + barrier 同步落盘」行为。测试适配：
> 3 个既有 useChat 测试的增量断言改 `waitFor`（lib 基线 962→971）。

## 测试与验证

- 新增单元测试：
  - coalescer：50ms 窗口合并多次 accept 为一次 onFlush；4KB 上限立即 flush；非增量事件先 flush
    再返回 false；dispose 丢弃缓冲并清定时器；reasoning/`reasoning` 合并；tool_call_delta 归
    一化与非法 index 透传；agentMeta 捕获语义（`agent_id || iteration`）。
  - state apply：replaceContent 首 token 替换；contentDelta 追加；contentFull/reasoningFull；
    toolArgs 折叠；state 变化 + retry 清除；同 messageId 不匹配 no-op；无变化返回 null；
    `setStreamingMeta` 相等守卫不产生新对象。
  - store：`applyStreamDelta` 一次 set 完成 content+reasoning+state+retry 清除（订阅回调计数=1）。
  - Shiki/Mermaid：快速连续 children/code 变化只触发一次高亮/render。
  - runDirectoryStore：相同响应不替换 runs 引用；变化时更新。
  - taskCenterStore：相同 shell 重复 registerShell 不替换 tasks 引用；status 变化时更新。
- 回归：受影响 useChat 测试按新时序更新（增量断言 `waitFor`；barrier/终态断言不变——验证
  barrier 语义正确）。
- 门禁：`npx vitest run src/features/send-message src/widgets/chat src/entities/orchestration
  src/features/task-center`、`npm run lint`、`node scripts/architecture-check.mjs`、`npm run build`。

## 风险与缓解

| 风险 | 缓解 |
|---|---|
| 合批改变增量可见时序（≤50ms 延迟） | barrier 保证任何状态切换 / 终态前必先 flush；更新受影响测试并保留原语义断言 |
| `setStreamingMeta` 相等守卫改变旧行为（例如某些依赖写新对象触发渲染） | 仅当所有 patch 字段 Object.is 相等且无 retry 清除时 no-op；已存在订阅者均按字段值渲染 |
| 防抖拖慢首屏代码高亮 / mermaid 图 | 120/250ms 为 trailing 单次延迟，非累积；测试用 waitFor 覆盖 |
| `useChat.ts` / `chatStreamStore.ts` 架构基线行数红线 | 新逻辑全部外置到新模块；`derivedMessages` 抽出抵消 useChat 增量；必要时压注释 |
| 重接路径 `chatStreamRuntime.ts` 接近 800 行上限 | 合批逻辑复用 coalescer 模块，接入代码保持紧凑（预计 +25 行 → ~781） |

## 后续（独立 PR / 计划）

1. GPU 策略分层（ZCode 式设置项 + `compatProfile` 联动 + unclean-boot 自动回落）。
2. CSS 收口与性能档：`backdrop-blur` → CSS 变量按档位关闭；持续动画降级；消息项
   `content-visibility: auto`；长会话窗口化评估。
3. Chat 页订阅拆分到叶子组件（流式气泡自订阅）+ MessageList memo 组合。
4. 后端/relay 层小窗口合批（16–30ms / 4KB 上限 + barrier，语义等价测试）。
5. 预算化回归测试（mutation batch 计数 / idle longtask / CDP CPU 4x 降速慢 CPU 模拟）。
