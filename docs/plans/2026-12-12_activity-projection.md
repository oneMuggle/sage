# 子代理活动中央投影 + 回合相位机（P2-1）

> 2026-12-12 · 第三轮四维对标 P2 体验批（第 1 批）
> 对标：OpenClaw 单一 `AgentActivityItem` + 中央 projector；opencode
> turn-phase-machine（retrying / failed / interrupted 不算 live）。

## 背景与目标

子代理实时事件（`subagent_event` 镜像）字段已完备（task_id / agent_id /
parent_tool_call_id / phase / tool_name / args_summary / preview /
tool_call_id / duration_ms / ts），但前端只有两条消费路径：
`live.liveStep`（最新一行文案）与 `live.events` 环形缓冲 —— 各组件
（实时面板 / 任务树 / 详情）各自拼装展示逻辑，且行内脉冲动画对
"等待审批 / 已失败"同样闪烁（假 live）。

目标（**纯前端**，后端载荷字段零改动）：

1. **中央投影** `projectAgentActivity(events)`：把镜像事件流折叠为
   `AgentActivityItem[]` —— tool_call ↔ tool_result 按 `tool_call_id` 配对
   （状态 running→completed|error，耗时徽章），审批（requested→resolved）
   生命周期，提问 / 失败 / 预算延长成条；环形缓冲截断导致结果孤立时
   结果独立成条不丢信息；条目上限 20。
2. **回合相位机** `deriveTurnPhase(events)`：`idle | acting | observing |
   waiting | failed`（opencode 同款：failed / waiting 不算 live；
   approval_resolved 视为恢复活动）。`isActivityLive()` 供脉冲动画门控。
3. **消费收敛**：`SubagentLivePanel` 每组展示最近 3 条活动（状态图标 /
   工具名 / 摘要 / 耗时），`TaskTreeSection` 行内实时步骤仅对真 live
   相位脉冲（等待审批不再假闪烁）。

非目标：嵌套工具树（ToolCallTree）与展示档位策略表属后续批次；本批不
引入树结构（镜像事件无嵌套工具调用，parent_tool_call_id 指向委派卡片）。

## 技术方案（全部 `src/` 前端）

- 新模块 `src/features/send-message/activityProjection.ts`（纯函数）：
  - 类型：`AgentActivityKind`（tool/approval/question/failed/budget）、
    `AgentActivityStatus`（running/completed/error/waiting/info）、
    `AgentActivityItem`、`AgentTurnPhase`；
  - `trimDetail`：单行折叠 + 160 字符截断；
  - `projectAgentActivity(events)`：保序折叠（tool_call_id 配对，map 持有
    可变引用，事件即从环形缓冲拷贝，就地更新安全），`MAX_ACTIVITY_ITEMS=20`
    尾部保留；
  - `deriveTurnPhase(events)` / `isActivityLive(phase)`；
  - `projectLiveActivity(live)`：`{items, phase, live, runningTool}` 汇总
    入口（任务树/面板共用）。
- `src/widgets/chat/SubagentLivePanel.tsx`：agent 组内新增活动列表
  （`subagent-activity-item`，状态 glyph/配色走主题 token，耗时复用
  `progressFormat.formatDuration`）；既有 header/分组/任务行 testid 全部
  保留。
- `src/widgets/chat/progress/TaskTreeSection.tsx`：行内 live 行改用
  投影相位 —— `liveActivity.live` 才 `animate-pulse`；非 live（等待/
  失败）降为静态 muted 文案。

## 实施步骤

- [x] 步骤 1：`activityProjection.ts` 纯函数 + 单测（配对/截断/审批生命周期/相位矩阵/上限）
- [x] 步骤 2：SubagentLivePanel 活动列表 + 测试
- [x] 步骤 3：TaskTreeSection 相位门控 + 测试
- [x] 步骤 4：tsc / eslint / prettier / 定向 vitest
- [ ] 步骤 5：评审代理 + 修复
- [ ] 步骤 6：main PR → CI → 合并；release/win7 cherry-pick 同步

## 风险评估与依赖

- 纯展示投影，不改变事件产生/消费契约与 reducer 状态形状；旧 run 的
  环形缓冲缺字段（无 tool_call_id）走合成 id / 结果独立成条兜底。
- 配对 map 持有 item 引用并就地更新：events 数组来自 reducer 新数组，
  item 仅存在于本次投影结果，不跨调用复用 —— 无共享可变状态泄漏。
- 依赖：`SubagentLiveEvent`（chatAndEventTypes.ts）、live reducer 环形缓冲。
