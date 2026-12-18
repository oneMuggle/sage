# 工具卡折叠状态机：自动展开/收起 + 按 call id 记忆 + 大 body 延迟挂载（P1-2）

> 2026-12-18 · 第五轮对标（round5）未交付 P1 —— 「工具卡折叠状态机」。借鉴
> OpenCode disclosure-machine、ZCode `autoCollapseOnComplete` + per-toolId
> open state + delayed unmount、deepseek `useDisclosure`。

## 1. 背景

`ToolCallCard`（Bash / FileRead / FileWrite / Search / WebSearch / Fetch 等专用
渲染器共用的外壳）此前折叠状态只是局部 `useState(defaultCollapsed)`：

- 运行中已展开的卡在成功完成后**不会自动收起**；失败 / 等待审批**不会自动展开**；
- 用户手动展开 / 收起的选择**不按 `tool_call_id` 记忆**（remount / 流刷新丢失）；
- 大结果 body 展开即同步挂载，长会话里大 payload 卡顿。

## 2. 实现

### 2.1 纯状态机（`src/widgets/chat/toolRenderers/toolDisclosure.ts`）

- `ToolDisclosureState{open, userOverridden, lastStatus}`；
  事件 `{type:'toggle'}` / `{type:'set', open}` / `{type:'status', status}`。
- `initialToolDisclosureState(status, defaultCollapsed, savedOpen?)`：
  - `savedOpen`（用户记忆）优先 → `{open: savedOpen, userOverridden: true}`；
  - 否则 `running` / `waiting` / `error` 自动展开；`success` / `aborted` 按
    `defaultCollapsed`。
- `reduceToolDisclosure(state, event, {autoCollapseOnComplete})`：
  - `toggle` / `set` → 更新 `open` 并置 `userOverridden = true`；
  - `status` 跃迁（同状态直接返回原 state）：`waiting` / `error` / `aborted` →
    自动展开；`running|waiting → success` 边沿 → 自动收起
    （`autoCollapseOnComplete` 默认 true）；**`userOverridden` 后状态跃迁不再覆盖 open**。
- `isAutoCollapseOnCompleteEnabled()`：读 localStorage
  `sage:toolCard:autoCollapseOnComplete`（`0`/`false` 关闭；默认开；异常回退 true）。
- `isLargeToolBody(tc)`：`tc.result` 序列化字符数 > `LARGE_TOOL_BODY_CHARS`(8000)。
- 常量：`LARGE_TOOL_BODY_CHARS = 8000`、`DEFERRED_BODY_DELAY_MS = 300`、
  `MAX_DISCLOSURE_OVERRIDES = 200`。

### 2.2 用户记忆 store（`toolDisclosureStore.ts`）

模块级 zustand store：`overrides: Record<callId, boolean>` + `order`（旧→新）有界
LRU（`MAX_DISCLOSURE_OVERRIDES=200`，超限淘汰最旧）；`setOverride(callId, open)` /
`clear()`。不落盘；无 `tc.id` 的旧数据不持久化。

### 2.3 Hook 与接线（`useToolDisclosure.ts` / `ToolCallCard.tsx`）

- `useToolDisclosure(tc, {status, defaultCollapsed})` → `{open, toggle, bodyMounted,
  bodyDeferredPending}`：
  - 初始状态 + status 跃迁 effect（读 autoCollapse 配置）；
  - 用户 toggle 时按 `callId` 写入 store（跨 remount 保留用户选择；mount 不重复写，
    不扰动 LRU）；
  - 组件实例被复用、`tc.id` 变化（`Message` key 按 name+idx）时渲染期重置为新 call
    的初始态 —— 旧 call 的 open/override 不泄漏到新 call；
  - 大 body 展开后启动 300ms timer 再挂载 body；收起 / 卸载即清 timer 并重置就绪态。
- `ToolCallCard`：去掉局部 `useState(defaultCollapsed)`，改用 `useToolDisclosure`；
  header click / Enter/Space 调 `toggle`；`aria-expanded` 与 header 结构不变；
  body 渲染 `bodyMounted ? children : bodyDeferredPending ? 占位
  (data-testid="tool-call-body-deferred") : null`。各专用渲染器无需改动。

## 3. 契约与行为

| 场景 | 行为 |
|---|---|
| 初始 running/waiting/error | 自动展开（即使 `defaultCollapsed=true`） |
| 初始 success/aborted | 按 `defaultCollapsed` |
| `running/waiting → success` | 自动收起（`autoCollapseOnComplete` 可关；用户 override 后不生效） |
| 迁移到 `error`/`aborted` | 自动展开（用户 override 后不生效） |
| 用户 toggle | 立即翻转并跨 remount 记忆（按 `tc.id`） |
| 大 body（> 8000 字符）展开 | 300ms 后挂载 body，其间显示占位；收起/卸载清 timer |

## 4. 测试

- `toolDisclosure.test.ts`：初始状态（running/waiting/error auto-open、success/aborted
  按默认、savedOverride 优先）、toggle、running→success 与 waiting→success
  自动收起、autoCollapse 关闭、error/aborted 自动展开、用户 override 不被覆盖、
  同状态短路、localStorage 配置读取、`isLargeToolBody` 阈值与序列化；
  `toolDisclosureStore`（setOverride/LRU 顺序/空 callId/容量上限 200 淘汰/clear）。
- `ToolCallCard.disclosure.test.tsx`：组件集成（running 展开 → success 自动收起、
  折叠卡转 error 自动展开、手动收起跨 remount 记忆且不影响其它 call id、用户
  展开选择不被完成自动收起覆盖、大 body 延迟挂载 + 占位切换、小 body 即时挂载、
  收起取消延迟挂载、卸载清 timer；waiting 审批自动展开及 waiting→success 收起、
  aborted 自动展开、autoCollapse 关闭保持展开、大 body 在已展开卡上出现时的延迟
  占位、无 call id、同页多卡隔离、callId 变更重置、remount 不重写 store、StrictMode）。
- 既有回归：`toolRenderers/__tests__` 全量 78 passed；Message displayMode/blocked/
  artifacts 12 passed；FileReferenceLinks 7 passed。

## 5. 风险与后续

- 行为变化（有意）：running 卡首次挂载即展开（此前 FileRead 等 `defaultCollapsed=true`
  的卡运行中收起）；失败自动展开；成功后自动收起 —— 均服务于「按状态展开进度/错误」。
- `ToolCallCard` props 与 `aria-expanded` 契约不变；无 `tc.id` 不持久化。
- 后续（未做）：`GenericToolCard` 接入同一状态机；大文本「限制初始行数 + 展开全部」；
  偏好设置页暴露 `autoCollapseOnComplete` 开关（当前 localStorage 手动配置）。
