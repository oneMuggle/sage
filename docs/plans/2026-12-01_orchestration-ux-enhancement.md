# 智能体编排展示 UX 增强方案

> 日期：2026-12-01
> 分支：feat/orchestration-ux-enhancement
> 对标项目：deepseek-harness (dsh)

## 背景与目标

基于 deepseek-harness 的创新实践对比分析，sage 在智能体调用展示和编排协作可视化方面存在三个主要短板：

1. **工具调用无耗时显示** — 后端已追踪 `duration_ms`，前端未展示
2. **工具调用扁平列表** — 无法表达子智能体产生的工具调用归属关系
3. **SubagentCatalog 是 Popover** — 关闭即丢失上下文，无法持续跟踪

本方案聚焦 P0 三项，预计 7-10 天工作量。

## 涉及文件与模块

### 前端（主要修改）

| 文件 | 修改内容 |
|------|----------|
| `src/shared/lib/store.ts` | ToolCall 接口增加 `durationMs` 可选字段 |
| `src/features/send-message/chatStreamStore.ts` | 追踪工具调用开始时间，计算耗时 |
| `src/widgets/chat/toolRenderers/ToolCallCard.tsx` | 显示耗时标签 |
| `src/widgets/chat/Message.tsx` | 按 agent_id 分组渲染工具调用 |
| `src/features/right-panel/rightPanelStore.ts` | 新增 `'agents'` tab |
| `src/widgets/chat/RightPanel.tsx` | agents tab 内容渲染 |
| `src/widgets/chat/SubagentCatalog.tsx` | 重构为可嵌入面板组件（保留原 Popover 入口） |

### 后端（无修改）

后端已有所有需要的数据：
- `SubagentEventSink` 已计算 `duration_ms`
- `AgentEvent` 已携带 `parent_tool_call_id`
- `TaskStatusEvent` 已携带 `agent_id`

## 技术方案

### M1：工具调用耗时显示

**数据获取策略：前端计时**

主智能体的工具调用不走 SubagentEventSink，无后端 `duration_ms`。采用前端计时：

```
chatStreamStore:
  toolCallTimings: Map<string, { startedAt: number }>

appendOrUpdateToolCall(sid, tc):
  if tc.id not in timings:
    timings[tc.id] = { startedAt: Date.now() }
  if tc.result exists and tc.id in timings:
    tc.durationMs = Date.now() - timings[tc.id].startedAt
    delete timings[tc.id]
```

子智能体工具调用：`SubagentLiveEvent` 已携带 `duration_ms`，在 `mergeLiveEvent` 时写入 ToolCall。

**UI 渲染：**

ToolCallCard 头部右侧（summary 旁）增加耗时标签：
- `< 1s` → 不显示（避免噪音）
- `1s - 59s` → `1.2s` 格式
- `≥ 60s` → `3m 42s` 格式
- 颜色：正常灰色，> 30s 黄色，> 120s 红色

### M2：工具调用按智能体分组

**问题：** 多子智能体并行时，工具调用在聊天流中混杂，无法区分来源。

**数据基础：** 后端 `AgentEvent` 已携带 `parent_tool_call_id` 和 `agent_id`。前端 `chatStreamStore` 的 `streamingToolCalls` 需要关联 `agent_id`。

**方案：**

1. ToolCall 接口增加 `agentId?: string` 字段
2. `chatStreamStore.appendOrUpdateToolCall` 接受可选 `agentId` 参数
3. Message.tsx 渲染时：
   - 如果所有工具调用 `agentId` 为空（单智能体模式） → 现有扁平渲染
   - 如果有 `agentId` → 按 agent 分组，每组一个折叠容器：
     ```
     ┌─ 🔬 研究助手 ──────────────────── 3 个工具调用 ─┐
     │  [BashToolCard]                                  │
     │  [WebSearchCard]                                 │
     │  [ReadFileCard]                                  │
     └──────────────────────────────────────────────────┘
     ```

**分组容器组件 `AgentToolGroup`：**
- 头部：agent 图标 + agent 名称（中文标签，复用 AGENT_LABEL 映射） + 工具调用数
- 默认折叠（结果已出来时），运行中自动展开
- 头部颜色与 agent 对应（主助手=蓝，研究=绿，编码=紫，记忆=橙）

### M3：SubagentCatalog 升级为 RightPanel Agents Tab

**方案：保留 Popover 入口 + 新增 RightPanel Tab**

1. `rightPanelStore.ts`：
   - `RightPanelTab` 增加 `'agents'`
   - `VALID_TABS` 增加 `'agents'`

2. `RightPanel.tsx`：
   - `RIGHT_PANEL_TABS` 增加 `'agents'`
   - `TAB_LABELS` 增加 `agents → '智能体'`
   - 内容区渲染 `AgentsPanel` 组件

3. 新建 `AgentsPanel.tsx`（在 SubagentCatalog.tsx 旁）：
   - 复用 `buildCatalogEntries` 和 `flattenCatalogTree` 逻辑
   - 增加功能：
     - 树形展开（可折叠子任务分支）
     - 每个 entry 显示：状态点 + agent 名称 + 目标 + token 用量 + 耗时 + 实时步骤
     - 运行中的 entry 有脉冲动画
     - 点击 entry 跳转聊天流到对应位置（scroll-to-tool-call 或 highlight）
     - 顶部统计栏：完成/总数 + 运行中 + 总 token 用量
     - 键盘导航：↑↓ 选择，Enter 跳转，Escape 关闭面板
   - 运行中自动切换到 agents tab（可选，通过 `autoOpen` 设置控制）

4. 保留原有 `SubagentCatalog` Popover 作为快速入口（不删除，向后兼容）

## 实施步骤

- [x] M1-1：ToolCall 接口增加 `durationMs` 字段
- [x] M1-2：chatStreamStore 增加 `toolCallTimings` Map 和计时逻辑
- [x] M1-3：ToolCallCard 增加耗时标签渲染
- [x] M2-1：ToolCall 接口增加 `agentId` 字段
- [x] M2-2：chatStreamStore 的 `appendOrUpdateToolCall` 接受 `agentId`
- [x] M2-3：新建 `AgentToolGroup` 分组容器组件
- [x] M2-4：Message.tsx 集成分组渲染逻辑
- [x] M3-1：rightPanelStore 增加 `'agents'` tab
- [x] M3-2：新建 `AgentsPanel.tsx` 组件
- [x] M3-3：RightPanel.tsx 集成 agents tab
- [ ] M3-4：运行中自动切换 tab 逻辑（可选增强）
- [ ] 测试：为 M1/M2/M3 各编写单元测试
- [ ] 验证：启动应用，真机验证多智能体编排场景

## 风险评估与依赖

- **风险低**：三项修改均为前端纯增量，不涉及后端 API 变更
- **M2 依赖 M1**：分组容器中的工具调用也需要耗时显示
- **M3 独立**：可与 M1/M2 并行开发
- **回归风险**：Message.tsx 渲染逻辑修改需确保单智能体模式不受影响（`agentId` 为空时走原有路径）
