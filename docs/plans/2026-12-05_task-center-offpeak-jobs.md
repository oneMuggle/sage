# 任务中心接入 Off-Peak / JobRegistry — Phase 1 批次 2d

> 分支：`feat/task-center-offpeak-jobs`（worktree `.worktrees/feat-task-center-offpeak-jobs`，基于 `origin/main 891238578`）
> 上位方案：任务系统优化建议 Phase 1 的"任务中心接入 off_peak / JobRegistry"。无迁移。

## 目标

任务中心 `UnifiedTaskSource` 此前只有 registry/chat/lane/subagent/run/goal/todo/scheduled/evolution 九源，Off-Peak 闲时任务与 JobRegistry 后台作业完全不可见。本批次：

1. **后端**：新增 `POST /api/v1/jobs/{job_id}/cancel`（复用 `JobRegistry.cancel`；不存在/已终态 404）。
2. **IPC**：`jobs_list` / `jobs_cancel` / `off_peak_list_all` / `off_peak_cancel` 四条路由。
3. **Client**：`jobsApi`（list/cancel + JobSnapshot）与 `offPeakApi`（listAll/cancel + OffPeakTask）。
4. **统一模型**：`UnifiedTaskSource` 增加 `off_peak` / `job`；状态映射与归一：
   - Off-Peak：queued→queued、running→running、failed→failed；仅 queued 可取消；completed/cancelled 不展示；
   - Job：pending→queued、running→running、failed→failed、killed→cancelled；pending/running 可取消。
5. **Store**：`refresh()` 扩为五源（goals/todos/scheduled/off_peak/jobs），新增 `refreshOffPeak/refreshJobs`。
6. **轮询**：`TaskCenterRuntimeHost` 增加 10s 轮询，仅存在 queued/running off-peak 或 pending/running job 时刷新。
7. **动作**：取消分支 `off_peak`/`job` 调对应 client 并刷新数据源。
8. **图标**：`TaskCenterCard.SOURCE_ICON` 补 `Moon`（off_peak）/`Briefcase`（job）。

## 实施步骤

- [x] T1 后端 jobs 取消端点 + 测试（`test_jobs_routes.py`）
- [x] T2 Electron 四条路由 + `npm run ipc:manifest`
- [x] T3 jobsApi / offPeakApi
- [x] T4 模型归一与状态映射 + 测试
- [x] T5 Store 五源 refresh + RuntimeHost 10s 轮询 + 测试
- [x] T6 actions 取消分支 + 测试
- [x] T7 TaskCenterCard 图标；tsc/eslint/vitest（130 passed）

## 风险

- 任务中心可见行增多（多会话排队任务/后台作业），默认排序按状态优先级 + startedAt，不会挤掉失败任务。
- 作业列表来自进程内 JobRegistry（重启清空）；off-peak 列表为持久化。
- 无迁移、无依赖变更；win7 直接 cherry-pick。
