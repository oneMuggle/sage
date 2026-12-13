# GOAL 预算收口与终审 — Phase 2 批次 2b

> 分支：`feat/goal-breaker-audit`（worktree `.worktrees/feat-goal-breaker-audit`）
> 上位方案：`docs/plans/2026-12-04_task-system-correctness.md` §后续规划 Phase 2 的剩余子集。
> 前序批次：2a（`8a46e6cec`，无进展熔断 / 每 5 轮审计提示 / 重启→PAUSED / 暂停与阻塞通知）。**无迁移**。

## 目标

Phase 2 还剩三处 GOAL 语义缺口：

1. **wait barrier / active-seconds 预算**：`_should_continue` 的时长预算用墙钟
   `utc_now() - goal.started_at` 计算——时间窗外的等待（最长 3600s 一轮）、
   PAUSED 间隙、轮间 sleep 全部计入 `max_hours`。长目标只要跨过几个闲时窗口，
   即使实际几乎没执行也会"预算耗尽"。改为**累计活跃执行时长**（已完成轮次的
   `completed_at - started_at` 之和）；等待时间不消耗预算。
2. **同因阻塞**：2a 的无进展熔断只按"零成功 + 完成度未涨"计数。若每轮都因
   **同一个原因**失败（例如同一端点持续 401、同一依赖持续缺失），即使偶尔有
   部分任务成功，轮次也会一直空转到 `max_rounds`。补充：连续 3 轮同一错误
   签名 → 立即 BLOCKED（`block_reason.code=same-error`）。
3. **每 5 轮独立终审**：2a 的审计轮只向 Planner 注入提示文本，不调用独立
   verifier。审计轮改为在启发式未完成时**真正调用** `GoalVerifier.verify`
   （tool-less、独立 token 预算），把判定写入该轮 `llm_review` 供事后追责；
   verifier 仍不能把未达成目标抬成完成（否决语义不变），失败一律 fail-open。

## 实施步骤

- [x] T1 `GoalService._active_seconds`：轮次时长累计；`_should_continue` 时长
      预算改用它（wall-clock 不再参与）
- [x] T2 `execute_round` 部分失败时把首个任务错误写入 `round.error_message`
      （截断 200 字符），为同因判定提供证据
- [x] T3 `_error_signature / _repeated_error_streak` 纯函数；`_execute_loop`
      同因 ≥ 3 → BLOCKED（code=same-error）+ 通知；`run_single_round` 同规则
      提前收口（不再等续跑驱动累计）
- [x] T4 `mark_blocked` 不覆盖已是 BLOCKED 的目标（保留原 block_reason，
      避免续跑驱动把 same-error 降级成 no-progress）
- [x] T5 `_audit_round`：每 `AUDIT_EVERY_ROUNDS` 轮调用 `GoalVerifier.verify`
      并 `_record_verdict`；两条执行路径都接入；异常 fail-open
- [x] T6 新增 `test_goal_phase2_budget_audit.py`（10 项）
- [x] T7 验证：定向 pytest（sage-backend）、ruff、py38 compileall、架构基线

## 风险

- 时长预算语义变化：存量目标如果已经"墙钟超时"，改动后会恢复可执行；
  用户可通过预算设置继续限制。`max_hours` 字段名不变（语义=活跃执行时长），
  无需迁移。
- `round.error_message` 现在在部分失败时也会被填充，会进入 verifier/LLM 审查
  prompt 的"最近轮次"段落——这是有意的（给审计更多证据），不改变任何完成判定。
- 同因判定用错误文本前 200 字符小写归一化；不同错误的文本差异会中断连续计数。
- 无迁移、无依赖变更；win7 直接 cherry-pick（注意 py38：不得用 PEP 585 运行时注解）。
