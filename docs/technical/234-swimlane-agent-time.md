# Agent × 时间泳道：进度面板泳道子视图（swimlaneModel + SwimlaneTimeline）

> 2026-12-17 · 第五轮对标（round5）批次 D 收官项（调用展示 · agent×时间泳道）。
> 对标 deepseek-harness `TrajectoryTimeline`（时间轴 + 区间条）/
> ZCode `WorkflowTimeline`（状态色词汇）/ hermes `GanttStrip`（行式 Gantt +
> 实时 ticker）。

## 1. 背景

聊天右栏进度面板此前有「概览 / 任务 / 完整轨迹」三个子视图：任务树（`TaskTreeSection`）
只是列表，看不出并行子代理任务的时间重叠、工具步骤分布与等待卡点。
canonical 事件流（`useRunControlStore.eventsByRunId`）已带 `occurred_at`（epoch ms）
与 `entity.task_id/agent_id/step_id/step_name`，可在前端确定性投影出
agent×时间泳道，无需后端改动。

## 2. 实现

### 2.1 纯投影（`src/widgets/chat/progress/swimlaneModel.ts`）

`buildSwimlaneModel(events, hints, now)`：只读、确定、零副作用。

- 事件过滤：仅消费任务生命周期（`task.queued/started/resumed/retrying/paused/blocked/
waiting_approval/waiting_input/approval_resolved` + 终态
  `succeeded/completed/failed/cancelled/skipped`）与步骤事件
  （`task.step.started/completed/failed`）；`lane.*` / `run.*` /
  `task.step.output_delta`（洪泛）/ `task.step.progress` / `task.reported`（观测型）忽略。
- 行 = 子代理任务（`task_id`），按 `seq` 升序处理：
  - **任务区间**：start = 首个 `task.started`（无则首个 `task.step.started`，
    再退化 `hint.runningSince`）；end = 终态事件 `occurred_at`（未闭合延伸到 now）。
  - **步骤区间**：`task.step.started` 开、`task.step.completed/failed` 按
    `step_id`（`entity.step_id ?? payload.step_id`）配对，`name` 取
    `entity.step_name ?? payload.step_name ?? step_id`（回放丢 `entity.step_name`
    时兜底），`preview` 取自完成/失败载荷。
  - **等待区间**：`waiting_approval`/`waiting_input` 开，`task.started`
    （resume）/`task.approval_resolved`/终态/任务 end 关闭。
  - 终态任务中仍开放的步骤/等待以任务 end 收口，状态随任务失败标 failed。
- **任务板提示（hints）**：`TaskBoard.plan`（agent/goal）+ `TaskBoard.statuses`
  （status/runningSince/duration_ms）补全 label/agent；无事件任务用
  `runningSince` 起条、终态且 `duration_ms` 回退 `end = start + duration_ms`。
- **状态仲裁**：事件终态 > hint 终态（事件流可能截断丢终态事件）> 事件状态 >
  hint 状态 > 兜底（有 start 或步骤 → running，否则 queued；终态只来自明确终态信号）。
- **排序**：start 升序（无 start 排尾），同 start 按 taskId。
- **时间域**：`min(start) .. max(end ?? now)`；全部终态不含 now；无带 start 行时
  以 `[now-1s, now]` 兜底；域宽不足 1s 按 1s 计。
- 辅助导出：`swimlaneSpanPct(start, end, model)`（clamp 0–100）、
  `computeSwimlaneTicks(domainStart, domainEnd, maxTicks=5)`（固定步长表
  1s/2s/5s/10s/15s/30s/1m/2m/5m/10m/15m/30m/1h/2h/1d，刻度自 `domainStart`
  相对偏移生成、首个刻度恒为 0%「0s」，标签为相对偏移）、
  `SWIMLANE_STATUS_LABEL`（10 个状态中文文案）。

### 2.2 组件（`src/widgets/chat/progress/SwimlaneTimeline.tsx`）

- Props：`board: TaskBoard`、`onSelectTask?: (taskId) => void`。
- 事件取数：`useRunControlStore((s) => s.eventsByRunId.get(board.runId))`
  （缺省常量数组避免选择器返回新引用）；`hints` 由 `board.plan/statuses` memo 合成。
- `model.hasRunning` 时 1s `setInterval` 更新 `now`（组件卸载/终态即停）。
- 渲染（纯 DOM + 百分比定位，无第三方图表库）：
  - 图例（运行中/完成/失败/等待/已取消）；轴行相对偏移刻度
    （`swimlane-tick-<i>`，0%/100% 边界防裁剪 transform）。
  - 每任务行（`swimlane-row-<taskId>`，`div role="button"` + `tabIndex=0`，点击 /
    Enter / Space → `onSelectTask`，aria-label 含 agent/目标/状态/耗时）：
    行头 = agent 徽章 + goal 截断（title 全量）+ 状态文案 + 耗时
    （终态 `formatDuration` / 运行中 `formatElapsed`）；
    轨道（`swimlane-track-<taskId>`，h=22px）内：
    任务条（`swimlane-bar-<taskId>`，状态色，minWidth 2px，title 含起止时刻/耗时）、
    等待条（`swimlane-wait-*`，amber 半透明）、步骤细条（`swimlane-step-*`，
    bottom 2px；done 灰 / running 主色脉冲 / failed 红）、
    now 游标线（`swimlane-now-line-*`，仅 `hasRunning` 时渲染，右缘贴边处理）。
  - 空态：`swimlane-empty`「暂无编排任务数据」。
- 懒加载：`ProgressSection` 以 `lazy(() => import('./SwimlaneTimeline'))` 引入
  （与 `LazyTaskDetailView` 同模式），不增大主 chunk。

### 2.3 接入（`src/widgets/chat/progress/ProgressSection.tsx`）

- `ProgressSubTab` 增 `'swimlane'`；子 tab 按钮「泳道」
  （`progress-subtab-swimlane`，位于「任务」与「完整轨迹」之间）。
- 已派发（`taskBoard.dispatchedAt`）→ `<Suspense>` 渲染
  `LazySwimlaneTimeline board={taskBoard} onSelectTask={openTaskDetail}`；
  未派发 →「暂无已派发的编排任务」。

## 3. 测试与门禁

- `__tests__/swimlaneModel.test.ts`（30 例）：任务区间/终态映射/状态迁移/步骤配对
  （含 step_name 回退）/等待区间关闭/任务板提示回退（runningSince、duration_ms、
  plan-only queued）/事件优先级/忽略非渲染事件/排序/时间域兜底/百分比 clamp/刻度
  步长与对齐/状态文案覆盖。
- `__tests__/SwimlaneTimeline.test.tsx`（9 例）：行渲染顺序/状态与耗时/步骤条与
  tooltip/now 游标出现与消失/点击回调/等待条 tooltip/无事件 hint 回退/空态/1s
  ticker 增长。
- `src/widgets/chat/__tests__/ProgressSection.test.tsx`（+2）：泳道 tab 懒加载渲染 +
  点击行进任务详情；未派发空态。
- 门禁：`tsc --noEmit`、eslint（0 error）、prettier、`architecture-check`
  （新文件 452/321 行 < 800）、`check_py38_compat.py`（无 Python 改动）、
  定向 vitest 76 passed（含 RightPanel 回归 28）。
- 审查修复：无终态信号且步骤全闭合不再误推导 done（视为运行中）；无终态时间戳时
  以最晚步骤/等待端点收口且时间域聚合步骤/等待端点；`swimlaneSpanPct` 改为先裁剪
  后计算（左侧越界不再右移右边缘）；刻度改为自 `domainStart` 相对偏移生成
  （首个刻度恒为 0%「0s」）；切入运行态/切 run 时立即刷新 now；`task.step.progress`
  不再创建幽灵行；行容器改 role=button + 键盘可达。

## 4. 边界与限制

- 事件历史上限 1000 条（`eventsByRunId`）且重载后经 `after_seq` 回放；缺失部分由
  `TaskBoard.statuses` 兜底，仍缺则仅渲染行头不画条（fail-open）。
- 窄栏（右栏 ~360px）采用「行头一行 + 轨道一行」的两行布局，无横向滚动/缩放。
- 仅消费任务/步骤事件的时间戳；不做后端聚合，不新增 REST 端点。
