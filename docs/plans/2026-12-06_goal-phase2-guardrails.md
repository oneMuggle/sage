# GOAL 执行护栏 — Phase 2 批次 2a

> 分支：`feat/goal-breaker-audit`（worktree `.worktrees/feat-goal-breaker-audit`，基于 `origin/main f9ac06435`）
> 上位方案：任务系统优化建议 Phase 2 的 GOAL 预算熔断/周期终审/重启语义子集。**无迁移**。

## 目标

GOAL 长任务此前存在三类问题：无进展轮次会持续烧预算直到 max_rounds；预算暂停/阻塞对用户静默；崩溃重启后 RUNNING 目标回退 PENDING，可能立即被调度器自动重启，形成崩溃循环。本批次：

1. **无进展熔断**：
   - 手动执行循环：连续 3 轮「无成功子任务且完成度未提升」→ 自动 BLOCKED（`block_reason.code=no-progress`）+ 通知 + 停止循环；
   - 续跑驱动：达到 `BLOCKED_AFTER_CONSECUTIVE_ROUNDS` 时同步 `GoalRepository.mark_blocked` + 通知（此前只落 session_target 相位）。
2. **预算/阻塞通知**：`push_goal_notification` 支持 `blocked` / `paused`（⏸ 标题，payload status 同名）；手动循环与 `run_single_round` 的预算暂停都会推送。
3. **周期终审**：每 5 轮（`AUDIT_EVERY_ROUNDS`）在 Planner 请求末尾注入「终态审计」提示（对照检查点证据，禁止把轮次/心跳当进展），并在上下文标记 `audit_required`。
4. **重启不自动续跑**：崩溃恢复 `recover_interrupted_goals` 改为 RUNNING→**PAUSED**（新增 `reset_running_to_paused`），并推一条暂停通知；调度器只扫 PENDING，因此不会自动重启，用户需显式 resume。
5. `block_execution` 允许 PAUSED→BLOCKED（续跑轮间 PAUSED 是合法态），并统一推送通知。

## 实施步骤

- [x] T1 `GoalRepository.reset_running_to_paused` / `mark_blocked`
- [x] T2 `push_goal_notification` 支持 blocked/paused
- [x] T3 手动循环无进展熔断 + 预算暂停通知
- [x] T4 `run_single_round` 预算暂停通知
- [x] T5 续跑驱动阈值 → mark_blocked + 通知
- [x] T6 每 5 轮审计提示（`_round_request_text` 可单测）
- [x] T7 崩溃恢复 → PAUSED + 通知（更新既有测试断言）
- [x] T8 新增 `test_goal_phase2_guardrails.py`（7 项）；ruff/py38/架构基线（goal_service 1147）

## 风险

- 崩溃恢复语义变更：恢复出的目标不再自动重启，需要用户 resume；UI 侧 PAUSED 状态已有展示与 resume 入口。
- 熔断只依据机械信号（成功子任务数 / 完成度），不调用 LLM，避免模型把"卡住"说成"还在努力"。
- 无迁移、无依赖变更；win7 直接 cherry-pick。
