# 智能体目录树 + 待发消息 Queue Dock

> 日期：2026-11-30
> 分支：feat/agent-catalog-queue-dock
> 状态：M1 已完成（含测试）；M2 由既有 PendingQueuePanel 满足

## 背景与目标

Sage 当前多 agent 协作存在两个核心体验缺口：

1. **子智能体可见性不足**：`SubagentLivePanel` 只展示运行中任务的 `liveStep` 文字，无法看到子智能体层级关系、token 用量、耗时、已完成子任务状态
2. **待发消息不可管理**：用户发送多条消息后，无法查看/编辑/删除/重排已进入队列的消息

参考 deepseek-harness 的 `SubagentCatalogAction` 和 `QueueDock` 设计，实现两个组件：
- **SubagentCatalog**：会话头部下拉，展示子智能体层级树（含 token/耗时/状态）
- **QueueDock**：输入框上方，展示待发消息队列（支持编辑/删除/重排）

## 涉及的文件与模块

### 前端新增（实际落地）
- `src/widgets/chat/subagentCatalog.ts` — `SubagentCatalogEntry` 类型 + 纯函数
  (`buildCatalogEntries` / `flattenCatalogTree` / `formatDuration`)
- `src/widgets/chat/SubagentCatalog.tsx` — 子智能体目录 Popover 组件
- `src/widgets/chat/__tests__/subagentCatalog.test.ts` — 纯函数测试
- `src/widgets/chat/__tests__/SubagentCatalog.test.tsx` — 组件测试

### 前端修改（实际落地）
- `src/pages/chat/ChatHeaderBar.tsx` — 在 `SessionParticipantsStrip` 旁插入 `<SubagentCatalog />`

### 复用既有（无需新增）
- `src/widgets/chat/PendingQueuePanel.tsx` — 已实现全部 QueueDock 功能
- `chatStreamStore` 现有队列 action — 已满足 move/remove/edit 需求

### 原始设计（未采用，记录备查）
按最初设计，`SubagentCatalogEntry` 本拟放入 `chatAndEventTypes.ts`；
实际实现将其与提取逻辑一并内聚于 `subagentCatalog.ts`（纯 UI 派生类型，
不进共享 API 契约）。QueueDock 的 `moveQueueItem`/`removeQueueItem`/
`updateQueueItemText` 亦未新增 —— `PendingQueuePanel` 已通过既有 action 满足全部操作。

## 技术方案

### 1. SubagentCatalog（子智能体目录树）

**数据源（P0）**：从现有 `TaskBoardState` 提取，无需新后端 API：
- `taskBoard.plan[]` — 任务列表（含 agent_id、goal）
- `taskBoard.statuses{}` — 每任务状态（含 used_tokens、duration_ms）
- `taskBoard.live{}` — 运行中任务的实时步骤
- `taskBoard.progress` — 总体进度

**组件形态**：
- 会话头部右侧，`SessionParticipantsStrip` 旁加按钮（角标显示运行中数量）
- 点击展开 Popover，内容为树形列表
- 每行：状态点（pulsing/绿/红/灰）+ agent 名 + 目标摘要（截断）+ token/耗时
- 运行中任务的耗时实时 tick（每 1s 更新）
- 按波次分组，同波次任务并列

**类型定义**：
```ts
interface SubagentCatalogEntry {
  taskId: string
  agentId: string
  agentName: string
  goal: string
  status: 'running' | 'done' | 'failed' | 'queued' | 'cancelled'
  usedTokens?: number
  durationMs?: number
  liveStep?: string | null
  depth: number
  parentTaskId?: string
}
```

### 2. QueueDock（待发消息队列）

**数据源**：现有 `QueuedChatMessage[]`（已在 `chatStreamStore` 中），需补充操作方法。

**新增 store 方法**：
```ts
moveQueueItem(sessionId: string, itemId: string, direction: 'up' | 'down'): void
removeQueueItem(sessionId: string, itemId: string): void
updateQueueItemText(sessionId: string, itemId: string, text: string): void
```

**组件形态**：
- 队列 ≥1 条时在输入框上方显示
- 单条：气泡 + 编辑按钮 + 删除按钮
- 多条：默认折叠显示"N 条待发送"，展开列表
- agent 运行时队列锁定（只读），完成后恢复可编辑
- 编辑模式：气泡变为 textarea，Enter 保存，Esc 取消

## 实施步骤

> **现状修正（2026-11-30 实施后）**：M2 QueueDock 的全部功能已由既有
> `src/widgets/chat/PendingQueuePanel.tsx` 完整实现（拖拽排序 / 置顶 /
> 立即发送 / 编辑 / 删除 / 清空 / 出错暂停恢复），并已在 `Chat.tsx` 中
> 渲染于 `ChatInput` 上方，且有 `PendingQueuePanel.test.tsx` 覆盖。
> 因此 M2 无需新建组件或 store 方法，本次只做 M1（SubagentCatalog）。

### M1：SubagentCatalog（P0）— 已完成
- [x] 步骤 1：定义 `SubagentCatalogEntry` 类型 + `buildCatalogEntries()` 纯函数
  （落于 `src/widgets/chat/subagentCatalog.ts`，含 `flattenCatalogTree` / `formatDuration`）
- [x] 步骤 2：实现 `SubagentCatalog` 组件（Radix Popover + 树形列表 + 状态点 + token/耗时）
- [x] 步骤 3：运行中任务耗时实时 tick（`useInterval` 等价 `setInterval` + 局部 `tick` state，
  仅在有 running 任务时启动，不触发 store 全局 re-render）
- [x] 步骤 4：在 `ChatHeaderBar` 的 `SessionParticipantsStrip` 旁集成触发按钮（带运行中数量角标）
- [x] 步骤 5：编写单元测试
  - `src/widgets/chat/__tests__/subagentCatalog.test.ts`（纯函数，15 用例）
  - `src/widgets/chat/__tests__/SubagentCatalog.test.tsx`（组件渲染 / 角标 / 弹出树，5 用例）

### M2：QueueDock（P0）— 已由既有 PendingQueuePanel 满足，无需新增
- [x] 步骤 6：队列操作方法（`addChatToQueue` / `takeChatFromQueue` / `shiftChatQueue` /
  编辑 / 删除 / 重排）均已存在于 `chatStreamStore`
- [x] 步骤 7：`PendingQueuePanel` 已实现折叠/展开 + 编辑 + 删除 + 拖拽重排 + 运行时暂停提示
- [x] 步骤 8：已集成于 `Chat.tsx`（`PendingQueuePanel` 位于 `ChatInput` 上方）
- [x] 步骤 9：`PendingQueuePanel.test.tsx` 已存在

## 风险评估

1. **TaskBoardState 数据不足**：`used_tokens`/`duration_ms` 已在 `task_status` 事件中携带；若缺少 `depth`/`parentTaskId`，需扩展事件 payload（P1 处理）
2. **Popover 遮挡**：Portal 渲染 + 边界检测（radix-ui Popover 已有此能力）
3. **队列操作竞态**：agent 完成时队列解锁，需处理状态切换 UI 过渡
4. **实时 tick 性能**：运行中任务耗时每秒更新，用局部 state 隔离，避免 chatStreamStore 全局 re-render

## 依赖

- 无外部依赖新增
- 复用 lucide-react 图标（Brain、Clock、Zap、X、ChevronDown、Edit2 等）
- 复用 sonner toast
- 复用现有 radix-ui Popover（项目已引入）
