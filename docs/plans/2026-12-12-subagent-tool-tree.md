# 委派工具卡 → 子代理活动嵌套树（P2-2）

> 2026-12-12 · 第三轮四维对标 P2 体验批（第 2 批）
> 对标：deepseek-harness `ToolCallTree`（深度上限 / 环检测 / 超限省略）。

## 背景与目标

子代理镜像事件已携带 `parent_tool_call_id`（指向 conductor 的
`dispatch_subagents` 工具调用），但前端此前零消费 —— 委派工具卡里
看不到"这次派发下有哪些子任务、各自在干什么"。P2-1 已提供活动中央
投影（`projectAgentActivity` / `deriveTurnPhase`），本批把它接到委派
卡片之下，形成两级嵌套树：

- **委派工具卡（dispatch_subagents）** → **子任务节点** → **活动条目**；
- 组内按事件时间排序；子任务数与活动数设上限（超出显式"另有 N 项
  未展示"），防御深度/环（未来多层委派的兜底）；
- 纯展示增强，不改事件产生/消费契约。

## 技术方案（纯前端）

- 新模块 `src/features/send-message/toolCallTree.ts`（纯函数）：
  - `MAX_TREE_CHILDREN = 8`、`MAX_TREE_ACTIVITIES = 10`（刻意小于活动投影
    上限 20，让"另有 N 条未展示"成为真实可达的省略提示；DSH 24→20 的
    sage 映射）。深度由「委派 → 子任务 → 活动」两级固定结构天然保证。
  - `buildSubagentToolTree({parentToolCallId, live, plan,
    maxChildren, maxActivities})` → `{nodes, omittedNodes}`：
    从 `live[task_id].events` 中筛出 `parent_tool_call_id` 命中的子任务；
    节点含 `taskId/agentId/goal/phase/live/activities/omittedActivities`
    （activities 复用 `projectAgentActivity`），按首事件 ts 升序；
    超出 `maxChildren` 取最新并记 `omittedNodes`；
    活动超出 `maxActivities` 取尾部并记 `omittedActivities`。
  - `findParentCycle(parentOf)`：父链环检测（DFS），成环节点从结果中
    跳过（防御未来多级委派/脏数据）。
- `src/widgets/chat/AgentActivityRow.tsx`（从 SubagentLivePanel 抽出）：
  活动行（状态 glyph/主题色/标题/摘要/耗时），`testIdPrefix` 参数复用
  于实时面板（`subagent-activity-*`）与嵌套树（`delegate-tree-activity-*`）。
- 新组件 `src/widgets/chat/DelegateSubagentTree.tsx`：
  订阅会话任务板的 `live`/`plan`，按 `parentToolCallId` 渲染嵌套树；
  头部 `子代理 ×N` 折叠开关；子任务行（agent 徽标 + goal + 相位标签）；
  展开后缩进活动行；`omittedNodes > 0` 显示"另有 N 个子任务未展示"。
- `Message.tsx`：`dispatch_subagents` 与 `agent` 两种委派工具卡的 extras 里挂
  `<DelegateSubagentTree parentToolCallId={tc.id} sessionId={...} />`
  （agent 合成板按 run 整盘替换，同消息多次 agent 调用只有最近一次命中）。

## 实施步骤

- [x] 步骤 1：`toolCallTree.ts`（树构建/上限/环检测）+ 单测
- [x] 步骤 2：`AgentActivityRow` 抽取 + SubagentLivePanel 复用
- [x] 步骤 3：`DelegateSubagentTree` 组件 + Message 接线 + 测试
- [x] 步骤 4：tsc / eslint / prettier / 定向 vitest
- [x] 步骤 5：评审代理 + 修复（APPROVE WITH NOTES；M1/M2/L1-L7 已处理，M4/M5 注释说明）
- [ ] 步骤 6：main PR → CI → 合并；release/win7 cherry-pick 同步

## 风险评估与依赖

- 树仅两级（委派→子任务→活动），环检测/深度上限是防御性兜底；
  数据量有界（每 run ≤8 任务 × 每任务 20 事件）。
- 组件按 delegate 卡订阅任务板 store：live 事件本来就会触发面板
  重渲染，新增订阅面相同（每消息通常 1-3 张委派卡，节点渲染有界）。
- 依赖：P2-1 `activityProjection`、`SubagentLiveEvent.parent_tool_call_id`、
  live reducer 环形缓冲。
