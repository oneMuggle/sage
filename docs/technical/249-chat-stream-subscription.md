# Chat 页订阅拆分到叶子组件（流式热字段自订阅 / 结构性切片 / 零重渲染）

> 2026-12-24 新增（§246 后续路线第 3 项）。依赖 §246 P0 的流式合批
> （`streamDeltaCoalescer` / `applyStreamDelta`）。main / win7 对应 PR 同内容。

## 一、问题与目标

§246 P0 把流式增量合批到 50ms 窗口后，每次 flush 仍是整页级重渲染：
`useChat` 订阅整个 `SessionStreamSlots`（`selectSessionSlots`），
`content / reasoning / streamingToolDrafts` 任一变化 → `useChat` 重渲染 →
`deriveStreamMessages` 重建 `messages` 数组 → `Chat` 页 / `MessageList` /
全部 `Message`（memo 因新 message 对象失效）重渲染；侧边栏 `SessionItem`
与常驻的 `useUnifiedTasks`（Sidebar 角标）也订阅整槽位 / 全 `sessions`
记录，同样按 flush 频率重渲染。

目标：把**流式热字段**（content / reasoning / tool drafts / toolCalls）的
订阅下推到**正在流式的那个 `Message` 气泡叶子**；其余消费方只订阅**结构性
字段**。内容 flush 期间：`useChat` 零重渲染、`messages` 数组引用稳定、
Chat 页组件树零重渲染（仅流式气泡自身重渲染 + 非 React 的 sticky-scroll
store 订阅）。

## 二、模块与接口

### 2.1 `src/features/send-message/streamSlotsView.ts`（新建，纯函数）

- `selectStructuralSlots(state, sessionId)` → `StructuralSlots`：
  `streamingMessageId / streamingState / currentAgentId / iteration /
  streamingToolCalls / taskBoard / completedSteps / preflightPhase /
  executionModeRecommendation / pendingQueue / queuePaused / pendingSteer /
  todos / retryInfo`。不含 content / reasoning / streamingToolDrafts。
- `selectStreamingOverlaySlice(state, sessionId, messageId)` →
  `StreamingOverlaySlice { matched, content, reasoning, toolCalls, toolDrafts }`；
  无流 / `messageId` 不匹配 / 错会话返回共享常量 `EMPTY_OVERLAY_SLICE`
  （引用稳定 → 无关气泡零重渲染）。`messageId` 存在而 `sessionId` 缺失时
  在全部会话里按 `messageId` 兜底（沿用旧 `deriveStreamMessages` 的按 id
  匹配语义，防历史行 / 测试构造消息 `session_id` 缺失时 overlay 静默失效）。
- `buildStreamingOverlayMessage(slice)` → `Pick<Message, 'content' |
  'reasoning_content' | 'tool_calls'> | null`（未匹配返回 null）。语义与拆分前
  `deriveStreamMessages` 的覆盖完全一致：content 恒覆盖（含空串）、
  `reasoning_content: reasoning || null`、`tool_calls`: 正式工具调用 +
  `draftsToToolCalls(drafts)` 草稿卡合并，皆空则 `undefined`。
- 两个选择器每次返回新对象，调用方用 zustand v4（4.5.7）的
  `useShallow(selector)` 包装（`zustand/react/shallow`）—— 浅等时返回旧引用。
  **注意**：默认 `create` hook 传第二参数 equalityFn 是弃用 API（会打
  `[DEPRECATED]` 警告），必须用 `useShallow`。

### 2.2 `useChat.ts`（订阅拆分）

- `useChatStreamStore(useShallow((s) => selectStructuralSlots(s, currentSessionId)))`
  取代 `selectSessionSlots` 整槽位订阅。
- `isLoading` 由 `streaming?.messageId` 改读 `streamingMessageId`；
  返回值 `currentAgentId / streamingMessageId / iteration / streamingState /
  streamingToolCalls / taskBoard` 语义不变。
- `derivedMessages` 的 `useMemo` deps 缩为
  `[messages, completedSteps, streamingMessageId, currentSessionId]` —— 内容
  flush 不改 deps → 数组引用稳定。

### 2.3 `deriveStreamMessages.ts`（去除内容覆盖）

- 不再接收 `streamingContent / streamingReasoning / streamingToolCalls /
  streamingToolDrafts / streaming`；只做 completedSteps 去重拼接 + 流式虚拟
  占位行（`content: ''`；实时内容由 `Message` 叶子 overlay 填充）。

### 2.4 `Message.tsx`（流式气泡叶子自订阅）

- 仅 `isAssistant && isStreaming === true` 时以
  `useShallow((s) => selectStreamingOverlaySlice(s, session_id, id))` 订阅热字段；
  `liveOverlay = useMemo(() => buildStreamingOverlayMessage(liveSlice), [liveSlice])`，
  合并为 `message = liveOverlay ? { ...baseMessage, ...liveOverlay } : baseMessage`。
- 其它消息的 selector 结果恒为共享 `EMPTY_OVERLAY_SLICE` → 零重渲染。
- `retryInfo` / `streamingStartTime` 选择器仍按 `message.id` 匹配流式槽位
  （`message.session_id` 来自 baseMessage），语义不变。

### 2.5 `useChatStickyScroll.ts`（store 订阅跟随流式增量）

- `messages` prop 不再随流式内容变化 → layout effect 保留「新增用户消息 /
  消息长度变化」滚底；新增非 React 的 `useChatStreamStore.subscribe`：对比
  `slot.streaming` 对象、`streamingToolCalls` 数组、`streamingToolDrafts`
  数组**引用**（任一换引用即调度 `scheduleScroll`，rAF 单帧合并），仍遵守
  `wasAtBottomRef`（用户上翻后不强制滚底）—— 依赖
  `[currentSessionId, streamingMessageId, scheduleScroll]`，无流时不注册。
  引用比较覆盖等长替换与草稿参数增长（长度签名会漏），且无长字符串比较成本。

### 2.6 侧边栏 / 任务中心结构性订阅

- `SessionItem.tsx`：`useShallow(selectStructuralSlots)` 取代整槽位订阅；
  `isLive = slots.streamingMessageId != null`、`retryInfo = slots.retryInfo`。
- `useUnifiedTasks.ts`：`s.sessions` 整记录订阅拆成三个 `useShallow` 投影 ——
  `streamActiveIds`（`slots.streaming != null` 的 sid 列表）、`streamBoardSids`
  与 `streamBoards`（`slots.taskBoard != null` 的 sid 与 board 引用列表，同一
  过滤顺序配对）。`all` 的 memo 循环改为按下标配对 `streamBoardSids[i]` 与
  `streamBoards[i]`；`activeStreamIds` 过滤当前会话后语义不变。

### 2.7 `ChatFindBar.tsx`（会话内查找并入流式 overlay）

- 流式期间气泡正文只在叶子 overlay，base 行 content 仍是占位 ——
  `ChatFindBar` 新增可选 props `sessionId` / `streamingMessageId`（由
  `MessageList` 透传）；查找面板**打开时**用 `useShallow(selectStreamingOverlaySlice)`
  订阅当前流式消息 overlay，把 `content` 并入对应消息的查找副本再做
  `buildFindMatches`。查找栏未打开（外壳常驻）时不订阅；新 props 缺省时
  行为与旧版一致。

## 三、测试

- 新增 `streamSlotsView.test.ts`（7）：结构切片 flush 不变（shallow 相等）/
  结构字段变化反映 / 空态；overlay 切片匹配与 `EMPTY_OVERLAY_SLICE` 共享引用 /
  缺 `session_id` 按 messageId 兜底 / flush 后 shallow 不等；
  `buildStreamingOverlayMessage` 归一化与草稿合并。
- 新增 `Message.streamingOverlay.test.tsx`（3）：isStreaming 叶子合并 store
  content 并随 flush 更新；`clearStream` 后回落 base message；非流式消息不消费
  overlay。
- 新增 `useChatStickyScroll.streaming.test.tsx`（3）：messages 不变仅流式内容
  flush 时仍自动滚底；等长替换（引用变化）也滚底；用户上翻后不强制滚底。
- 新增 `SessionItem.streamSubscription.test.tsx`（1，React Profiler 计 commit）：
  content/reasoning flush 零重渲染，`retryInfo` 写入才重渲染。
- 适配 `useChat.streamingAndGates.test.ts`（中间态断言改读 stream store 槽位；
  占位/正文语义仍在槽位上可测）与 `useChat.stepByStep.test.ts`（切会话回来
  虚拟占位行 id + 槽位内容完整）；`useChat.streamBatch.test.ts` 增加
  「第二次 flush（结构不变）useChat 零重渲染」渲染计数断言；
  `useUnifiedTasks.test.tsx` 增加「流式 flush 不触发重渲染」断言；
  `ChatFindBar.test.tsx` 增加「流式期间搜索 overlay 正文」断言。

## 三、评审（code-reviewer）

0 CRITICAL / 1 HIGH / 1 MEDIUM / 2 LOW，全部处理：

- HIGH：`ChatFindBar` 流式期间搜不到可见正文（base 行 content 仍占位）→
  `ChatFindBar` 新增 `sessionId`/`streamingMessageId` props（MessageList 透传），
  查找面板内订阅 overlay 并入查找副本（§2.7）。
- MEDIUM：sticky-scroll 长度签名漏等长替换 / 草稿参数增长 → 改引用比较（§2.5）。
- LOW：overlay 匹配收紧为 `session_id + id` 可能漏缺 `session_id` 的消息 →
  `selectStreamingOverlaySlice` 增加缺 `sessionId` 时按 messageId 兜底 + 测试。
- LOW：每个挂载 Message 每次 flush 仍执行一次 store selector（返回共享常量，
  零重渲染；O(消息数 × flush) 纯函数调用，profiling 若占优再考虑 context 下发
  流式 id）——保留。

## 四、行为等价性要点

- 流式期间 `store.messages` 里的乐观 assistant 行仍带 `THINKING_PLACEHOLDER`，
  base message 的 `content` 由叶子 overlay 覆盖为 streaming content（同拆分前
  `deriveStreamMessages` 的覆盖结果）。
- `step_done` → `addCompletedStep`（快照落 completedSteps，带完整 content）+
  `finalizeStep`（切换 streamingMessageId）→ 占位行/叶子匹配随 messageId 切换
  自动转移；`isStreaming` 由 `MessageList` 按 `message.id === streamingMessageId`
  传给 `Message`。
- 流结束 `finishStream` 把最终 content 写回 `store.messages` 并 `clearStream`；
  overlay 不再匹配（`EMPTY_OVERLAY_SLICE`），气泡回落 base message。
- `useChatStickyScroll` 的签名用 length 而非完整字符串（避免每次 store 变更
  比较长字符串）；正文/推理/工具/草稿任一长度增长都触发滚底（含纯 reasoning
  或工具增量）；状态占位替换若长度变化也触发。
