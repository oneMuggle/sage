# Agent × 时间泳道（Swimlane）实施计划

> **For agentic workers:** 按步骤勾选跟踪进度。

**Goal:** 在聊天右栏进度面板新增「泳道」子视图：以 agent×时间 Gantt 泳道展示当前编排 run 中各子代理任务的执行区间、工具步骤区间与等待区间，含时间轴、实时 now 游标、点击进入任务详情。

**Architecture:** 纯投影模块 `swimlaneModel.ts` 从 canonical `RunEvent` 流（`task.*` / `task.step.*`）与任务板快照（`TaskBoard.plan/statuses`）确定性推导行/区间/时间域/刻度；`SwimlaneTimeline.tsx` 组件以绝对百分比定位渲染（无第三方图表库），懒加载接入 `ProgressSection` 第四个子 tab。前端纯增量，无后端改动。

**Tech Stack:** React + TypeScript + Zustand（`useRunControlStore.eventsByRunId`）+ Tailwind token + Vitest/Testing Library。

## 背景与目标

- round5 对标批次 D 最后一项：agent×时间泳道（DSH TrajectoryTimeline / ZCode WorkflowTimeline / hermes GanttStrip）。
- sage 现状：任务板（TaskTreeSection）只有树形列表，看不出并行任务的时间重叠与卡点；`runControlStore.eventsByRunId` 已有完整 canonical 事件历史（`occurred_at` ms + `entity.task_id/agent_id/step_id/step_name`），足以前端确定性投影。
- 目标：新增「概览 / 任务 / 泳道 / 完整轨迹」中的「泳道」子视图：
  - 每个子代理任务一行：状态色任务条（task.started→终态，运行中延伸到 now）+ 下方细条工具步骤区间（task.step.started→completed/failed）+ 等待区间（waiting_approval/waiting_input→恢复）斜纹叠加。
  - 时间轴刻度（相对 0s 偏移）+ 运行中 1s ticker 的 now 游标线。
  - 行头：agent 徽章 + 目标摘要 + 状态 + 耗时；点击行进入 TaskDetailView。
  - 无事件/未派发时降级为空态（fail-open）。

## 涉及文件与模块

| 文件                                                            | 动作 | 说明                                                                     |
| --------------------------------------------------------------- | ---- | ------------------------------------------------------------------------ |
| `src/widgets/chat/progress/swimlaneModel.ts`                    | 新增 | 纯投影：事件配对→行/任务区间/步骤区间/等待区间/时间域/刻度，全部导出可测 |
| `src/widgets/chat/progress/SwimlaneTimeline.tsx`                | 新增 | 懒加载组件：刻度、行、条、now 线、图例、tooltip、点击                    |
| `src/widgets/chat/progress/ProgressSection.tsx`                 | 修改 | 子 tab 增 `swimlane`（泳道），懒加载渲染组件                             |
| `src/widgets/chat/progress/__tests__/swimlaneModel.test.ts`     | 新增 | 投影单测                                                                 |
| `src/widgets/chat/progress/__tests__/SwimlaneTimeline.test.tsx` | 新增 | 组件渲染/交互测试                                                        |
| `src/widgets/chat/__tests__/ProgressSection.test.tsx`           | 修改 | 新增泳道 tab 切换测试                                                    |
| `docs/technical/231-swimlane-agent-time.md`（win7 §234）        | 新增 | 技术章节 + README 行                                                     |

## 技术方案

### swimlaneModel.ts

```ts
buildSwimlaneModel(events: readonly RunEvent[], hints: readonly SwimlaneTaskHint[], now: number): SwimlaneModel
```

- 过滤 `lane.*`/`run.*`/`task.step.output_delta`/`task.reported`（观测型）等非渲染事件。
- 按 `entity.task_id` 聚合：
  - 首次 `task.started`（含 resume 的 started 取最早）→ start；无 started 时取最早 `task.step.started`；再退化到 hint.runningSince。
  - 终态事件（`task.succeeded/completed/failed/cancelled/skipped`）→ end=occurred_at 与 status。
  - `task.queued/retrying/paused/resumed/blocked/waiting_*` → status 迁移；waiting\_\* 开等待区间，`task.started`（resumed_from）/`task.approval_resolved`/终态关闭。
  - `task.step.started` 开步骤（step_id = entity.step_id ?? payload.step_id；name = entity.step_name ?? payload.step_name ?? step_id）；`task.step.completed/failed` 按 step_id 关闭（done/failed + preview）。
- hints（`board.plan` + `board.statuses`）补 label/agent/状态；无事件任务用 `runningSince → start=…, end=null`、终态且 `duration_ms` 回退 `end=start+duration_ms`。
- 终态任务中未关闭的步骤/等待以任务 end 收口；运行中保持 null（渲染到 now）。
- 排序：start 升序（无 start 排尾），再 task_id。
- 时间域：min(start)..max(end ?? now)；无运行行且无 end 时不含 now；域宽 <1s 以 1s 兜底。
- 辅助：`swimlaneSpanPct(start, end, model)` → `{left, width}`（clamp 0–100）；`computeSwimlaneTicks(domainStart, domainEnd, maxTicks=5)`（步长表 1s/2s/5s/10s/15s/30s/1m/2m/5m/10m/15m/30m/1h，对齐倍数，标签相对偏移 `formatElapsed`）。

### SwimlaneTimeline.tsx

- Props：`board: TaskBoard`、`onSelectTask?: (taskId: string) => void`。
- 事件：`useRunControlStore((s) => s.eventsByRunId.get(board.runId))`（缺省常量数组防重渲染）。
- `model.hasRunning` 时 1s ticker 更新 `now`。
- 渲染：图例（运行中/完成/失败/等待/取消）→ 轴行（刻度绝对定位，`swimlane-tick-<i>`）→ 每任务行（`swimlane-row-<id>` 按钮）：
  - 行头：agent 徽章 + goal 截断（title 全量）+ 状态文案 + 耗时（终态 `formatDuration`，运行中 `formatElapsed`）。
  - 轨道（`swimlane-track-<id>`，relative）：任务条（`swimlane-bar-<id>`，状态色 `bg-primary/bg-success/bg-error/bg-warning/bg-text-muted`，`minWidth 2px`）；等待区间（`swimlane-wait-<id>-<n>`，`bg-warning/30 border-warning/60`）；步骤细条（`swimlane-step-<id>`，bottom 2px 高 5px，失败 `bg-error`）；now 线（`swimlane-now-line`，`bg-error` 1px）。
  - `title` tooltip：agent/task/状态/起止时刻/耗时；步骤名/耗时/错误预览。
  - 点击行 → `onSelectTask(taskId)`。
- 空态：`swimlane-empty`。
- 体积：组件懒加载（与 LazyTaskDetailView 同模式）避免主 chunk 增长。

### ProgressSection.tsx

- `ProgressSubTab` 增 `'swimlane'`；按钮「泳道」（`progress-subtab-swimlane`，排在 任务 与 完整轨迹 之间）。
- 已派发 → `<Suspense><LazySwimlaneTimeline board={taskBoard} onSelectTask={openTaskDetail} /></Suspense>`；未派发 → 空态「暂无已派发的编排任务」。

## 实施步骤

- [x] 步骤 1：写计划文档（本文件）
- [x] 步骤 2：`swimlaneModel.ts` + 单测（投影/步骤配对/等待区间/回退/domain/刻度）
- [x] 步骤 3：`SwimlaneTimeline.tsx` + 组件测试（渲染/now 线/点击/空态）
- [x] 步骤 4：`ProgressSection.tsx` 接入泳道 tab + 测试
- [ ] 步骤 5：门禁：tsc / eslint / prettier / 定向 vitest / architecture-check / ruff / py38 扫描
- [ ] 步骤 6：技术章节（main §231 / win7 §234）+ README
- [ ] 步骤 7：双分支 PR（main + release/win7 cherry-pick）→ CI 绿 → squash 合并
- [ ] 步骤 8：清理计划文档 PR + worktree/分支清理 + 记忆更新

## 风险评估与依赖

- **FSD 边界**：widget 不得跨 widget 导入 —— 组件/模型内不导入 `widgets/orchestration/*`；`progressFormat` 同目录可用。
- **事件回放缺口**：`eventsByRunId` 上限 1000 条且重载后从 after_seq 回放；缺失事件由 `TaskBoard.statuses`（runningSince/duration_ms）回退兜底；仍缺则仅渲染行头不出条（fail-open）。
- **replay 丢 entity.step_name**：以 `entity.step_name ?? payload.step_name ?? step_id` 兜底。
- **窄栏布局**：右栏 ~360px，行头与轨道分两行避免标签压条。
- **主 chunk 体积门禁**：组件懒加载（`lazy(() => import('./SwimlaneTimeline'))`）。
- **架构行数门禁**：新文件 <800 行；`ProgressSection.tsx` 266 行 +~30 行仍远低于。
- **双分支**：win7 cherry-pick；章节号 main §231 / win7 §234（peer sage-dd 已确认无冲突）。
