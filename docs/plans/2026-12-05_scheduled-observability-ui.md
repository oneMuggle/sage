# 定时任务诊断面板 — Phase 1 批次 2c

> 分支：`feat/scheduled-observability-ui`（worktree `.worktrees/feat-scheduled-observability-ui`，基于 `origin/main fa6a2a258`）
> 上位方案：任务系统优化建议 Phase 1 的 S8（可观测性闭环）前端部分。本批次把已存在的 `/scheduled/doctor`、`/scheduled/runs`、`/scheduled/occurrences` 三个只读端点接到桌面端 UI。

## 背景与目标

Phase 0/1 已建成：doctor 快照（含 occurrence 账本）、`GET /scheduled/runs`、`GET /scheduled/occurrences`，但前端/Electron 均未消费——用户无法回答"为什么任务没跑"。本批次：

1. **IPC**：`scheduled_doctor` / `scheduled_runs` / `scheduled_occurrences` 三条只读 GET 路由（`electron/commandRoutes/settings.ts`）。
2. **Client**：`scheduledClient.doctor()/runs()/occurrences()` + TS 类型（`ScheduledDoctorSnapshot` / `ScheduledRunRecord` / `ScheduledOccurrence`）。
3. **UI**：定时任务页底部新增可折叠「运行诊断」面板（`ScheduledDiagnostics.tsx`）：
   - 摘要 chips：调度器/执行器状态、任务数、APScheduler 作业数、连续失败合计、occurrence 状态计数；
   - 未来 24h 触发列表、最近 misfire（前 5 条）；
   - 最近 occurrence 与 ledger runs 两张小表（各前 10 条）；
   - 展开时懒加载，支持手动刷新；错误内联提示。
4. 后端补充：`scheduler_doctor._empty_scheduler_snapshot` 增加 `recent_occurrences/occurrence_status_counts` 空值，保证降级快照形状一致。

**不做**：任务中心 off_peak/JobRegistry 数据源（批次 2d）、图表/时间线可视化、移动端布局优化。

## 实施步骤

- [x] T1 Electron commandRoutes 三条只读路由（query 拼接 limit/task_kind/state/task_id）
- [x] T2 scheduledClient 类型与方法
- [x] T3 ScheduledDiagnostics 组件（懒加载/刷新/错误态）
- [x] T4 接入 ScheduledTasks 页面（默认折叠，不触发请求）
- [x] T5 zh/en i18n 键
- [x] T6 测试：client 3 项 + 组件 3 项 + 既有页面/client 回归（vitest 22 passed）
- [x] T7 tsc / eslint / 后端 doctor 测试 / ruff

## 风险与兼容

- 纯前端 + 一个后端空快照字段；无迁移、无依赖变更。
- 默认折叠不产生 IPC 请求，页面首屏行为不变。
- win7 仅需 cherry-pick（无迁移）。
