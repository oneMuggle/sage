# 智能体编排展示优化方案（LaneBoard 可观测性 + 规划可视化）

> 日期：2026-12-02
> 分支：feat/agent-orchestration-optimization
> 参考：deepseek-harness 项目 SubagentCatalog / GoalBar / PlanModeControl
> 关联：2026-12-01_orchestration-ux-enhancement.md（工具调用耗时/分组/SubagentCatalog，本方案不重复）

## 1. 背景与目标

对比 deepseek-harness 的 agent 展示体系，sage 在 **编排页面（Orchestration page）** 的可观测性存在差距：

| 维度 | deepseek-harness | sage 现状 |
|------|-----------------|-----------|
| Lane 可观测性 | SubagentCatalog 树形视图（状态点+token+耗时+键盘导航） | LaneCard 仅状态徽章+心跳 |
| 运行指示 | TurnStatus 脉冲动画+已用时间 | LaneCard 无脉冲、无耗时 |
| 板级汇总 | 无专门组件 | FreshnessBadge 仅显示心跳健康度 |
| 规划可视化 | PlanModeControl chip + exit_plan_mode 工具 | PlanningTimeline 阶段点+无累计耗时 |
| 事实侦察 | Goal 多轮自动延续+置信度 | FactReconBlock 单轮 fact 列表+无来源分类 |

**目标**：聚焦 Quick Wins —— 利用已有数据（事件已携带 `used_tokens`/`duration_ms`/`runningSince`）提升可观测性，无需后端改动。

## 2. 实施范围

### Phase 1：LaneCard 可观测性增强（前端）✅

**涉及文件**：
- `src/widgets/orchestration/LaneBoard.tsx`（LaneCard 组件内联于此）

**改动**：
- [x] LaneCard 增加 **耗时徽章**（运行中从 `Lane.started_at` 实时计算，终态从 `completed_at - started_at` 取固定值）
- [x] 运行中 LaneCard 增加 **脉冲指示器**（`data-testid="lane-pulse"`）
- [ ] ~~Token 徽章~~ / ~~重试计数~~ / ~~当前 step 摘要~~ — 延后：canonical RunEvent 载荷不携带这些字段，需要后端先扩展 `_publish_task_lifecycle`（见 §6 后续路线）

### Phase 2：板级汇总条（前端）✅

**涉及文件**：
- `src/widgets/orchestration/LaneBoard.tsx`（BoardSummaryBar 新组件）

**改动**：
- [x] LaneBoard 顶部增加 **BoardSummaryBar**：总任务数 | 完成数 | 失败数 | 运行中数（`data-testid="board-summary-bar"`）
- [x] 从 `useLaneBoardStore` 的 lanes 数组聚合计算
- [ ] ~~总 token / 总耗时~~ — 延后：同上，需后端扩展 canonical payload

### Phase 3：PlanningTimeline 增强（前端）✅

**涉及文件**：
- `src/widgets/chat/PlanningTimeline.tsx`

**改动**：
- [x] 头部增加 **总耗时**（所有阶段 `elapsedMs` 累加，`data-testid="planning-timeline-total-elapsed"`）
- [x] 每阶段已显示实际耗时（原有实现保留）

### Phase 4：FactReconBlock 增强（前端）✅

**涉及文件**：
- `src/widgets/chat/FactReconBlock.tsx`

**改动**：
- [x] Fact 条目增加 **来源类型图标**（`classifySource` 推断 file/web/memory/tool/other，`data-source-kind` 属性区分）
- [ ] 空状态引导提示 — 延后：侦察未触发时整个区块不渲染（`if (!liveStage && facts.length === 0) return null`），无需空状态

## 6. 后续路线（未在 Quick Wins 范围内）

- 后端 `backend/orchestration/chat_dispatcher.py` 的 `_publish_task_lifecycle` 需在 canonical RunEvent 载荷中携带 `used_tokens` / `used_cost_usd` / `duration_ms` / `retry_count`，前端 LaneCard 才能补全 token / 重试 / 当前 step 三项。
- BoardSummaryBar 可在后端扩展后追加 `总 token / 总耗时` 聚合。

## 3. 数据来源分析

已有数据路径（无需后端改动）：

| 数据 | 来源 | 提取方式 |
|------|------|----------|
| 耗时 | `task_status.runningSince` (ms timestamp) | `Date.now() - runningSince`，运行中用 `useEffect`+interval 每秒刷新 |
| Token | `subagent_event` payload → `live[taskId].tokens` | 从 `useChatStreamStore` 的 `taskBoard.live` 读取 |
| 重试计数 | `task_status` payload → `retry_count` | 直接从 TaskStatusEvent 提取 |
| Step 摘要 | `subagent_event` payload → `live[taskId].currentStep` | 从 live state 读取 |

## 4. 风险评估

- **性能**：LaneCard 的 `useEffect` 定时器在 lane 数量多时可能造成渲染压力。缓解：仅在 `status === 'running'` 时启用 interval
- **数据缺失**：旧 run 的 historical restore 可能没有 `runningSince`。缓解：缺失时不显示耗时徽章
- **向后兼容**：新增 UI 元素为渐进增强，缺失数据时优雅降级

## 5. 实施顺序

1. Phase 1（LaneCard）—— 价值最高，改动集中
2. Phase 2（SummaryBar）—— 与 Phase 1 同文件，一起改
3. Phase 3（PlanningTimeline）—— 独立组件，简单
4. Phase 4（FactReconBlock）—— 独立组件，简单
