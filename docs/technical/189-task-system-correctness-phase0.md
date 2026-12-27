# 任务系统正确性修复（Phase 0）

> 2026-12-04。对标 hermes-agent / openclaw / ZCode / minimax-code / deepseek-harness / opencode / claw-code 的任务机制审计后，对 Sage 定时任务 / 闲时任务 / 后台任务 / 目标任务（GOAL）的一批正确性缺陷修复。本文是实现的权威记录；后续 Phase 1–3（occurrence 账本、准入背压、验证式目标等）见文末规划。

## 1. 背景

四类任务已有统一底座（`TaskRunLedger` 四路径、`notification_outbox`、SQL 认领 + lease、`GoalContinuationDriver`），但审计发现以下会直接导致**丢任务 / 重复执行 / 状态错乱 / 不可观测**的缺陷：

1. GOAL 自动启动在 APScheduler 线程里 `asyncio.run()`，返回即关闭临时 loop，`_execute_loop` 的 task 被取消（目标卡 RUNNING，等 lease 过期才回收）。
2. `pause / block / disarm` 只改状态，不停止执行循环；循环把 PAUSED/BLOCKED/DISARMED 当"继续"。
3. `trigger_mode / execution_conditions / block_reason` 不落库：CONDITIONAL 目标重启后退化为 IMMEDIATE。
4. 定时任务失败退避只写 `next_run` 字段，不重排 APScheduler 作业；misfire 判定用该字段导致正常 cron 点被误判。
5. 后台 shell 不绑定 owner 会话；后台子代理在 JobRegistry 超限时被静默放行。
6. Off-Peak 的 `resume_session` 从未被消费；重试无退避、崩溃恢复不计次。
7. `ConditionEvaluator` 对 async `list_goals()` 未 await，NO_ACTIVE_TASKS 恒真。
8. Goal 手动执行路径只在每轮结束后心跳，单轮 >120s 被 recovery 误判过期。
9. JobRegistry 终态记录永不清理，无查询 API。

## 2. 数据层（schema v30）

`backend/data/migrations/v30_task_system_correctness.py`，幂等 `PRAGMA table_info` + `ALTER TABLE ADD COLUMN`：

| 表 | 新增列 | 含义 |
|---|---|---|
| `autonomous_goals` | `trigger_mode TEXT NOT NULL DEFAULT 'immediate'` | `immediate` / `conditional` |
| | `execution_conditions TEXT NOT NULL DEFAULT '[]'` | JSON 条件数组 |
| | `block_reason TEXT` | JSON `{"code","detail"}` |
| `off_peak_tasks` | `next_retry_at TEXT` | 失败退避后可再次 claim 的时刻（NULL=立即） |
| | `result_session_id TEXT` | 实际执行会话 ID（新会话模式） |

`GoalRepository.create/update/_row_to_goal` 与 `OffPeakTask` 域模型、REST/工具输出同步补齐这些字段；`UpdateGoalIn` 支持 `trigger_mode / execution_conditions`。

## 3. 四类任务的修复

### 3.1 目标任务（GOAL）

- **自动启动线程安全**：`AutonomousGoalScheduler.register_to_scheduler(..., loop=main_loop)` 通过 `asyncio.run_coroutine_threadsafe` 把检查协程投递回主事件循环（`main.py:_deferred_startup_init` 传入 lifespan 的 `main_loop`）。无 loop 时保留 `asyncio.run` 兜底并告警。
- **停止语义**：`GoalService` 维护进程内 `_loop_tasks`；`pause / block / cancel / disarm` 调用 `_cancel_loop_task`（跨线程用 `call_soon_threadsafe`）。`_execute_loop` 每轮开始重新读取状态，遇到 PAUSED/BLOCKED/DISARMED/终态立即退出。
- **预算收口**：循环因预算耗尽正常退出且仍是 RUNNING 时，落 PAUSED + `last_error` + 释放 claim（不再等 lease 过期回退 PENDING）。
- **长轮心跳**：独立心跳 task 每 30s（`LOOP_HEARTBEAT_INTERVAL_SECONDS`）续约，避免单轮 >120s 被 `task_recovery` 误判；`finally` 取消心跳。
- **窗口外重认领**：时间窗外释放 claim 等待，睡醒后 `try_claim` 重新 CAS 认领，失败（被其它执行者持有）则退出。
- **取消收口**：`execute_round` 被取消时给本轮 ledger 记 `cancelled` 终态后再上抛。
- **续跑路径**：`run_single_round` 对 BLOCKED/DISARMED 返回 `skipped`（PAUSED 仍允许，这是轮间落库态）。

### 3.2 定时任务

- **退避真实重排**：`_record_run` 失败且 recurring 未达重试上限时，`_schedule_retry` 用 `DateTrigger(next_run)` 重排作业；成功后 `_restore_cron_if_retry` 恢复 `CronTrigger`。
- **跨重启保留退避**：`_schedule_job` 遇到 `last_status == "failed"` 且 `next_run` 在未来，按该时刻用 `DateTrigger` 登记。
- **修复 replace 失效**：APScheduler 在调度器未启动等路径下不会用 `replace_existing` 覆盖同 id 作业，`_schedule_job/_schedule_retry` 改为先显式 `remove_job` 再 `add_job`。
- **迟到判定**：作业登记 `misfire_grace_time=None`，让 `MisfirePolicy` 成为唯一迟到判定者。

### 3.3 闲时任务（Off-Peak）

- **执行器契约**：`ChatExecutor = async (session_id, prompt, resume_session, title) -> 实际会话 ID`。`main.py` 装配：`resume_session=True` 复用原会话；`False` 调 `ChatService.create_session(title="[闲时] …")` 新会话执行。返回的会话 ID 落 `result_session_id`。
- **失败退避**：`increment_retry` 写 `next_retry_at = now + 30s·2^(n-1)`（上限 15 分钟）；`claim_due` 过滤未到期任务。
- **崩溃计次**：`recover_interrupted` 把每次进程崩溃计为一次 attempt，超 `max_retries` 直接 FAILED，否则带退避回 queued。
- **观测面**：REST 响应与 `enqueue_off_peak` 工具输出增加 `result_session_id / next_retry_at`。

### 3.4 后台任务

- **JobRegistry 超限显式失败**：后台子代理先登记 JobRegistry 再 `create_task`；owner 并发超限返回 `ToolResult(success=False, error="background_agent_job_limit: …")`，不再产生脱离注册表的孤儿作业。
- **终态清理**：`JobRegistry` 记录 `ended_at`，`prune_terminal(ttl_seconds=3600)` 在 `register` 时摊销清理；新增 `GET /api/v1/jobs?owner=` 只读快照（`backend/api/jobs_router.py`）。
- **后台 shell owner 绑定**：`BashSession.owner_session_id` + `register(..., owner_session_id=)`（`bash_tool` 从工具上下文取）；`bash_sessions` 表动态加 `session_id` 列并随恢复回填；新增 `BashSessionRegistry.terminate_owner_sessions()`；hex/legacy 两条 `DELETE /sessions/{id}` 路由在 `JobRegistry.on_owner_disposed` 之后级联终止该会话的后台 shell（fail-open）。

### 3.5 条件评估与路由

- `ConditionEvaluator` 新增 `evaluate_async / evaluate_all_async`：NO_ACTIVE_TASKS 通过 `await goal_service.list_goals(status=RUNNING)` 查询；查询失败保守返回 False（无法证明"无活动任务"就不自动启动）。同步路径对无法等待的场景也返回 False（未注入 service 时保持旧的乐观 True）。
- `AutonomousGoalScheduler` 改用异步评估，并修正 `started_count` 被覆盖为 0 的问题（Off-Peak 计数不再丢失）。
- hex `/chat` 补齐 `notify_user_run_started`（run_turn 前）与 `notify_session_settled`（成功后）钩子，与 legacy `/chat/stream` 一致。

## 4. 行为变更

| 变更 | 说明 |
|---|---|
| `resume_session=False` | 从"复用原会话"变为**新建独立会话**（设计语义见 `backend/domain/off_peak.py`；此前该字段未生效，存量用户无感） |
| 定时任务 trigger 类型 | 失败退避期间为 `DateTrigger`，成功后恢复 `CronTrigger`；持久化字段与 UI 不变 |
| `/api/v1/jobs` | 新增只读端点，返回 JobRegistry 快照 |
| `bash_sessions.session_id` | 动态加列，旧库自动迁移 |

## 5. 测试

新增 `backend/tests/unit/test_task_system_correctness_phase0.py`（21 项），覆盖：

- GOAL 持久化往返、pause 停循环、预算收口、心跳续约、窗口外重认领；
- ConditionEvaluator 异步三态（有 RUNNING / 无 / 查询失败保守 False）；
- 调度器主循环投递（`run_coroutine_threadsafe`）；
- 定时失败 DateTrigger → 成功 CronTrigger、跨重启保留退避；
- Off-Peak 退避递增与 cap、claim 过滤、崩溃计次、`resume_session=False` 记录新会话；
- JobRegistry 清理、后台子代理超限显式失败、shell owner 级联；
- hex `/chat` 续跑钩子顺序（started → run_turn → settled）。

同时更新既有测试以适配新契约（`test_task_execution_core` 手工 schema 补 v30 列；Off-Peak 执行器 4 参；退避期内不再立即重试）。回归集合 491 项通过。

## 6. 后续规划

1. **Phase 1**：`scheduled_occurrences` 槽位账本（`run_id = job_id:scheduled_at` 幂等）、先推进后派发 + pending slot、misfire catch-up 三态记账、投递状态分离；Off-Peak 凭据化认领 + 优先级/公平性；任务中心接入 off_peak / JobRegistry；doctor/runs 前端接线。
2. **Phase 2**：GOAL 独立 verifier、wait barrier、预算熔断（token/turn/active-seconds、连续同因阻塞 3 轮才 block、每 5 轮终审）、重启不自动 arm（boot 标识）；后台输出环与进度式卡死检测；通知聚合/静默/per-kind 开关。
3. **Phase 3**：多实例 leader lease / 独立 scheduler 进程。
