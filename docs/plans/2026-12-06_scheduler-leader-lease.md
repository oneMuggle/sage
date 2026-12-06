# 多实例调度 leader lease — 任务系统 Phase 3

> 分支：`feat/scheduler-leader-lease`（worktree `.worktrees/feat-scheduler-leader-lease`，基于 `origin/main 61f5269a7`）
> 上位方案：`docs/plans/2026-12-04_task-system-correctness.md` §后续规划 Phase 3。
> **独立 scheduler 进程按 YAGNI 不做**（本地桌面单机场景；lease 已覆盖重叠实例的重复调度风险）。

## 目标

Phase 0–2 已用 SQL 认领 + occurrence 账本保证任务级 at-most-once，但两个后端实例重叠运行时仍有整层重复副作用：

- 每个实例都会启动 APScheduler、WakeScheduler（15s tick 消费唤醒）、ReviewQueue worker——重复触发/消费；
- 每个实例启动时都会跑"崩溃恢复"（RUNNING 目标→PAUSED、>15min occurrence→unknown、orphan lane→failed……）——这些恢复假设"没有其他活实例"，重叠窗口内会把**存活 leader 的在飞任务**误回收。

本批次引入 **SQLite 服务租约**（跨平台一致，崩溃后靠过期接管，无需 OS 特定锁）：

1. **`service_leases` 表**（迁移 v35）：`lease_name` PK、`holder_id`、`heartbeat_at`、`expires_at`（UTC ISO）。
2. **`LeaderLease` 服务**：`try_acquire / renew / release / is_holder / current_holder`；
   TTL 90s、心跳 30s；定时轮询接管（follower 每 30s 试着拿租约）。
3. **接线**：
   - leader：启动恢复照旧 + 启动 APScheduler / evolution 维护 / WakeScheduler / ReviewQueue + 心跳续约；
   - follower：API 全功能，但**跳过所有"进程假设"恢复**与调度执行组件；watcher 在 leader 退出（租约过期）后接管并补启调度组件；
   - leader 心跳失败（被抢占）→ 停 APScheduler + 标记降级（任务级 SQL 认领仍保证不重复执行）。
4. **可观测**：`GET /api/v1/scheduled/leader` 返回 `{is_holder, holder_id, heartbeat_at, expires_at}`。

## 实施步骤

- [x] T1 迁移 v35 `service_leases` + runner 注册 + schema 版本集合测试更新
- [x] T2 `backend/services/leader_lease.py`（LeaderLease + 单例）
- [x] T3 lifespan：db 就绪后取得租约；follower 跳过 7 处"进程假设"恢复；leader 起心跳
- [x] T4 `_deferred_startup_init`：leader 才 `scheduler_service.start()` / evolution 维护 /
      startup 备份 / `wake_scheduler.start()` / `review_queue.start()`；follower 起 watcher
- [x] T5 接管（promote）与降级（step down）helper；shutdown 释放租约
- [x] T6 `GET /scheduled/leader` 端点
- [x] T7 测试 `test_leader_lease.py`（占领/争用/过期接管/续约/释放/心跳丢失）；
      `init_off_peak_service(recover=)` 参数
- [x] T8 验证：定向 pytest、ruff、py38 compileall、架构基线

## 风险

- 租约 TTL 90s：leader 硬崩溃后最长 90s 无调度执行（接管延迟），可接受；正常退出走 release 立即释放。
- 时钟：租约比较使用同一进程的 `utc_now()` ISO 字符串；单机场景无跨机时钟漂移。
- follower 跳过恢复：若 follower 长期运行而 leader 已死，接管只补启动组件、不重跑恢复脚本
  ——task-level 认领会兜底（RUNNING 目标的 lease 过期由下一次实例启动或 recovery 周期回收）。
- 无依赖变更；win7 可 cherry-pick（迁移版本需按 win7 序列顺延检查）。
