# 后台输出环与进度式卡死检测 — Phase 2 批次 2c

> 分支：`feat/job-output-ring`（worktree `.worktrees/feat-job-output-ring`，基于 `origin/main c0d479dc7`）
> 上位方案：`docs/plans/2026-12-04_task-system-correctness.md` §后续规划 Phase 2 的
> "后台输出环与进度式卡死检测"子集。**无迁移**（JobRegistry 是进程内注册表）。

## 目标

JobRegistry 目前只有状态快照（status/elapsed/result_summary），无法回答两个问题：

1. **后台任务现在做到哪了？** —— 没有任何输出可看，用户只能等完成通知。
2. **任务是不是卡死了？** —— RUNNING 状态可能持续数小时，无进度信号也没有告警入口。

本批次：

1. **输出环**：每个 job 维护最近 `OUTPUT_RING_LINES=50` 行输出（单行截断 500 字符），
   新增 `GET /api/v1/jobs/{job_id}/output?lines=N` 只读端点。
2. **进度信号**：`record_output` 自动刷新 `last_progress_at`；`record_progress`
   供生产者显式心跳。
3. **进度式卡死检测**：快照新增 `progress_age_s` 与 `stalled`（RUNNING 且
   ≥ `STALL_AFTER_SECONDS=600s` 无进度信号）；`GET /jobs?stalled=true` 过滤；
   注册表提供 `list_stalled(owner)`。
4. **生产者接线（agent 后台任务）**：
   - 启动时写入 `[start] <描述>` 行；收尾时写 `[done] <摘要>`；
   - 进度心跳用**真实信号**：每 `PROGRESS_POLL_SECONDS=60s` 读一次该 owner 会话
     的累计 token（`UsageTracker.session_usage_since`），token 有增长才
     `record_progress`。没有活动就不续命——stalled 标记才可信。

## 实施步骤

- [x] T1 `JobSnapshot` 增 `progress_age_s` / `stalled`（含 to_dict）
- [x] T2 `JobRegistry`：输出环 deque、`record_output/record_progress/output_tail`、
      `_snapshot` 计算 stalled、`list_stalled`
- [x] T3 `jobs_router`：`GET /jobs?stalled=` 过滤；`GET /jobs/{id}/output`
- [x] T4 `agent_background`：start/done 输出行 + 会话 token 增量 watchdog
- [x] T5 测试：registry 输出环/卡死 8 项、路由 3 项、watchdog 1 项
- [x] T6 验证：定向 pytest（sage-backend）、ruff、py38 compileall、架构基线

## 风险

- `stalled` 是派生标志，不改变状态机；作业仍由用户/owner 生命周期终止。
- 输出环在进程内存中，重启丢失——与 JobRegistry 整体语义一致（持久化由
  各子系统自己负责）。
- agent 进度心跳依赖 UsageTracker 的 token 增量：LLM 慢响应期间（>10 分钟无
  新 usage 事件）可能误报 stalled，这是有意的保守阈值（误报可见 > 漏报静默）。
- 无迁移、无依赖变更；win7 可 cherry-pick（py38 注意 runtime 注解）。
