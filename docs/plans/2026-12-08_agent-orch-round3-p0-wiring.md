# 智能体编排第三轮对标 · P0 接线收口

> 日期：2026-12-08
> 分支：`feat/agent-orch-round3-p0`（worktree `.worktrees/feat-agent-orch-round3-p0`）
> 来源：`/home/fz/project/agent` 8 项目第三轮源码级对标（调用展示 / 编排协作 / 事实侦察 / 任务规划）的 P0 批次，详见记忆 `sage-agent-orch-survey-round3-2026-12-08`。
> 范围：仅 P0「接线收口」——不做 P1 闭环（结果交付账本、恢复 recipe、计划级 verifier、深调研泛化）与 P2 体验（ActivityItem 中央投影、嵌套工具树、展示档位）。

## 1. 背景与目标

第三轮盘点确认：sage 四维基础设施已成型，但大量能力存在「生产端/消费端不闭环」的半接线。本批次目标：

1. **lane 域事件真正驱动看板**：`lane.*` 不再被订阅过滤丢弃，`task.step.progress` 不再被误判为步骤完成，看板有事件驱动的刷新。
2. **暂停态全链路可见**：`task.paused/task.resumed/run.resumed` 补齐前端类型、投影与文案。
3. **事件枚举收口**：`task.skipped` 成为规范事件；`run.created/run.started/task.retrying` 补生产端；`task.blocked/run.recovered` 标注 reserved。
4. **心跳对聊天编排生效**：dispatcher 与 HeartbeatMonitor 共享同一 `LaneRegistry`；stalled/dead 以 `lane.stalled` canonical 事件外显（不改 lane 状态机，恢复动作留给 P1）。
5. **工具卡中止态**：流结束仍未返回结果的工具卡显示「已中止」，不再永久 spinner。
6. **依赖图数据源修复**：task 生命周期事件与快照携带 `blocked_by/label`，`TaskDependencyGraph` 恢复依赖边。
7. **effective board 统一**：SubagentLivePanel / RunSummaryPanel / WaveBar / SubagentCatalog / AgentsPanel 全部消费 `effectiveTaskBoard`（canonical 兜底板）。
8. **计划修订完整**：初始计划落 revision 1，修订面板可看到「原始计划」。

不做：任何迁移、任何新表；不改动 P1 设计（pending_deliveries 等）。

## 2. 涉及文件

后端：

- `backend/domain/orch_events.py`（TaskEventType 增 `task.skipped`；LaneEventType 增 `lane.stalled`）
- `backend/orchestration/snapshot_store.py`（skipped 状态；TaskSummary 增 blocked_by/label）
- `backend/orchestration/chat_dispatcher.py`（run.created/run.started/retrying 生产端；skipped 生命周期；payload 增 blocked_by/label；init_orch_run 写初始 revision）
- `backend/orchestration/subagent_runner.py`（`run_lane_with_retry` 增 `on_retry` 回调）
- `backend/orchestration/lane_health.py`（新建：lane.stalled 事件构造）
- `backend/main.py`（HeartbeatMonitor 装配回调）
- `backend/api/chat_stream_support.py` + `backend/api/legacy_routes.py`（dispatcher 复用 `app.state.lane_registry`）

前端：

- `src/shared/api/orchEvents.ts`（类型联合：task.skipped / task.paused / task.resumed / run.resumed / lane.stalled；TaskSummary.status 增 paused/skipped）
- `src/shared/api/orchEventStream.ts`（EVENT_TYPES 放行 task.skipped / lane.stalled）
- `src/entities/orchestration/runControlStore.ts`（状态映射 paused/resumed/skipped；payload blocked_by/label 写入）
- `src/entities/orchestration/laneBoardStore.ts`（lane.* 投影；step.progress 不置终态；stalled 标记；blocked_by/label 透传）
- `src/widgets/chat/progress/EventTimeline.tsx`（新增事件文案）
- `src/widgets/orchestration/LaneBoard.tsx`（stalled 徽章）
- `src/pages/Orchestration.tsx`（订阅过滤放行 `lane.*`；定时 refresh 兜底）
- `src/widgets/chat/toolRenderers/toolStatus.ts` + `ToolCallCard.tsx` + `GenericToolCard.tsx` + `src/shared/lib/store.ts`（ToolStatus 增 `aborted`；ToolCall.metadata.aborted）
- `src/features/send-message/useChat.ts`（finishStream 标记未完成工具调用为 aborted）
- `src/widgets/chat/SubagentLivePanel.tsx` / `RunSummaryPanel.tsx` / `WaveBar.tsx` / `SubagentCatalog.tsx` / `AgentsPanel.tsx` / `RightPanel.tsx` / `ChatHeaderBar.tsx` / `src/pages/Chat.tsx`（board prop 贯通）
- `src/widgets/chat/progress/TaskDependencyGraph.tsx`（确认数据源可用，可能无需改动）

测试：

- 后端：`tests/unit/test_snapshot_store.py`、`test_chat_dispatcher_plan_events.py`、`test_chat_dispatcher_task_skip.py`、`test_plan_revisions.py`、`test_agent_retry_heartbeat.py`、新增 `test_lane_health_events.py`
- 前端：`laneBoardStore.canonical.test.ts`、`runControlStore.test.ts`、`toolStatus.test.ts`、组件测试按需

## 3. 技术方案

### T1 lane 域事件接线

- `Orchestration.tsx` 订阅过滤改为：`task.*` ∨ `lane.*` ∨ `run.plan.updated`。
- `laneBoardStore.applyCanonicalEvent`：
  - 新增 `lane.*` 投影：按 `entity.lane_id` 精确命中现存 lane，更新 `status`（ready→ready / running→running / succeeded→succeeded / failed→failed / stopped→stopped），终态写 `completed_at`；`lane.stalled` 只写 `healthByLane`，**不改 status**。
  - `applyStepEvent`：仅 `task.step.completed/failed` 视为终态；`task.step.progress/output_delta/created/waiting` 只更新预览/保活，不置 done。
- `Orchestration.tsx` 在订阅 reconcile 之外增加 10s 轮询 `refresh()`（存在活动订阅时），兜底 REST 快照。
- `laneBoardStore` 新增 `healthByLane: Record<string, {status:'stalled'|'dead'; at:number}>`，lane.running/succeeded/failed/stopped 时清除；`LaneBoard` lane 卡显示「心跳停滞/心跳中断」徽章。

### T2 paused/resumed 全链路

- 前端类型补 `task.paused/task.resumed/run.resumed`；`TaskSummary.status` 增 `paused`。
- `runControlStore`：`task.paused→paused`、`task.resumed→running`、`run.resumed→running`；终态判定不含 paused。
- `laneBoardStore` 的 `CANONICAL_TASK_STATUS`：`task.paused→blocked`（语义借位，保持看板可见）、`task.resumed→running`、`task.skipped→cancelled`。
- `EventTimeline` 文案：任务暂停/恢复、运行恢复、任务跳过。

### T3 事件枚举收口

- `TaskEventType.TASK_SKIPPED = "task.skipped"`；`snapshot_store` 置 `skipped` + `finished_at`；前端映射与文案。
- `chat_dispatcher` 新增 `_publish_run_lifecycle(event_type, payload)`：`init_orch_run` 发 `run.created`；`dispatch()` 首次派发（`_first_dispatch_at is None` 分支）发 `run.started`。
- `run_lane_with_retry(..., on_retry=None)`：executor 返回 `retrying` 时调用 `on_retry(result)`；dispatcher 传入回调，更新 `state.retry_count` 并发布 `task.retrying`。
- `task.blocked`/`run.recovered` 保留枚举但在 `orch_events.py` 注释标注 **reserved（暂无生产端，消费端为前瞻兼容）**。

### T4 心跳生效

- `_build_orchestration_dispatcher` 增 `lane_registry` 参数，`legacy_routes` 传 `request.app.state.lane_registry`，聊天 lane 与 HeartbeatMonitor 共用注册表。
- 新建 `backend/orchestration/lane_health.py::make_lane_health_callback(kind)`：回调内惰性取 EventHub，构造 `lane.stalled` canonical 事件（entity: task_id/lane_id/agent_id；payload: status=stalled|dead、heartbeat_status、last_ping_at、age_ms），异常只记 debug。
- `main.py` 装配 `on_stalled=make_lane_health_callback("stalled")`、`on_dead=make_lane_health_callback("dead")`。

### T5 工具卡中止态

- `ToolCall.metadata` 增 `aborted?: boolean`；`ToolStatus` 增 `'aborted'`。
- `inferToolStatus`：`metadata.aborted === true` → `aborted`（优先于 running）。
- `useChat.finishStream`：写入消息前把 `result === undefined` 的工具调用复制为 `{...tc, metadata: {...tc.metadata, aborted: true}}`（不修改原槽位）。
- 卡片：`GenericToolCard`/`ToolCallCard` 状态表增 `aborted`（灰色图标，文案「已中止」）。

### T6 依赖图数据源

- `_publish_task_lifecycle` payload 增 `blocked_by`（计划项 `depends_on`，list[str]）与 `label`（goal 截断 120 字）。
- `snapshot_store`：`_TaskSnapshot` 增 `blocked_by/label`，`task.planned/queued` 时从 payload 读取；`TaskSummary` 输出。
- `runControlStore.applyEventToSnapshot`：任务事件到达时把 `payload.blocked_by/label` 写入 task。

### T7 effective board 统一

- 各组件新增可选 `board?: TaskBoardState | null` prop：`const storeBoard = useChatStreamStore(...); const taskBoard = board !== undefined ? board : storeBoard;`
- `Chat.tsx` 传 `board={effectiveTaskBoard}` 给 SubagentLivePanel / RunSummaryPanel / WaveBar；WaveBar 渲染条件改为 `effectiveTaskBoard`。
- `ChatHeaderBar` 增 `taskBoard` prop → `SubagentCatalog board={taskBoard}`。
- `RightPanel` 已接收 `taskBoard`；`<AgentsPanel board={taskBoard} />`。
- 内部 tick/订阅 hooks 不变（只换数据源）。

### T8 计划修订初始版本

- `init_orch_run` 成功后调用 `record_plan_revision(self.run_id, plan_json, reason="initial")`，fail-open；若 `plan_json` 为空或已存在 revision 则跳过（幂等：先查 `list_plan_revisions`）。

## 4. 实施步骤

- [x] T1 lane 域事件接线（Orchestration 过滤 / laneBoardStore 投影 / step.progress 修正 / 定时 refresh / stalled 徽章）
- [x] T2 paused/resumed 类型、投影与文案
- [x] T3 事件枚举：task.skipped 规范 + run.created/started/retrying 生产端 + reserved 注释
- [x] T4 心跳：共享 LaneRegistry + lane.stalled 事件 + main 装配
- [x] T5 工具卡中止态（finishStream 标记 + 状态/图标/文案）
- [x] T6 blocked_by/label 数据源（dispatcher payload + snapshot + runControlStore）
- [x] T7 effective board 统一（五组件 + 两个调用点）
- [x] T8 计划修订初始版本
- [x] 测试：后端定向 + 前端定向；ruff / tsc / prettier / 架构棘轮
- [x] 代码评审代理复审并修复 HIGH 及以上（结论 APPROVE：0 CRITICAL / 0 HIGH；5 项 MEDIUM 与 3 项 LOW 已在本批次修复）

## 5. 风险评估与依赖

| 风险 | 应对 |
| --- | --- |
| 共享 LaneRegistry 改变 API lane 行为 | 仅替换默认实例来源，dispatcher 原有语义不变；API 路径本就使用同一实例 |
| `task.step.progress` 修正影响既有步骤时间线测试 | 定向跑 `laneBoardStore.canonical.test.ts`；仅终态事件改变 done/failed |
| 新增事件可能触发 snapshot/前端未知类型 | snapshot 对未知 task.* 已有兜底（忽略）；前端 allowlist 同步新增 |
| 架构棘轮行数红线 | 修改后运行 `node scripts/architecture-check.mjs`，超限则更新基线 |
| py38（win7 同步）兼容 | 后端只用 typing.Optional/Dict/List，不用 PEP 585；本批次先 main，win7 后续 cherry-pick |
| 心跳回调在测试装配缺失时抛错 | 回调内全部 try/except + debug，事件构造惰性导入 |

## 6. 验收标准

- 后端定向测试全绿；前端 `src/entities/orchestration`、`src/widgets/chat` 定向测试全绿；tsc/ruff 通过；架构检查通过。
- 行为验收：
  - `/orchestration` 看板在 lane 状态推进时实时更新，`task.step.progress` 不再把步骤置 done；
  - 暂停 run 后任务树与 canonical 时间线均显示暂停；
  - 中止流后未返回的工具卡显示「已中止」；
  - lane 交付抽屉依赖图出现真实依赖边；
  - 未在本窗加载的 canonical run 也能看到实时面板/运行摘要/智能体目录。
