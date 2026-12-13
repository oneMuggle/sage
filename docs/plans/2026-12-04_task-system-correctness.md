# 任务系统正确性修复（定时 / 闲时 / 后台 / 目标）实施计划

> **状态**：实施中（Phase 0）
> **分支**：`fix/task-system-correctness`（worktree：`.worktrees/fix-task-system-correctness`）
> **上位方案**：2026-12-04 与参考项目（hermes-agent / openclaw / ZCode / minimax-code / deepseek-harness / opencode / claw-code）对比后产出的任务体系优化建议方案。本计划只覆盖其中的 **Phase 0：正确性缺陷**，后续 Phase 1–3 另立计划。

## 背景与目标

Sage 的定时任务、闲时任务（Off-Peak）、后台任务、目标任务（GOAL）已经具备统一底座：四路径 `TaskRunLedger`、`notification_outbox`、SQL 认领 + lease、`GoalContinuationDriver`。但逐条审计发现一批**会直接导致丢任务 / 重复执行 / 状态错乱 / 无法观测**的正确性缺陷：

- GOAL 自动启动在 APScheduler 线程里 `asyncio.run()`，返回即关闭临时 loop，`_execute_loop` 的 task 被取消（目标卡在 RUNNING，等 120s lease 过期才回收）。
- `pause / block / disarm` 只改状态，不停止正在跑的执行循环；`_should_continue` 把 PAUSED/BLOCKED/DISARMED 当"继续"。
- `trigger_mode / execution_conditions / block_reason` 不落库：CONDITIONAL 目标重启后退化为 IMMEDIATE，条件触发实际不生效。
- 定时任务失败"指数退避"只写 `next_run` 字段，不重排 APScheduler 作业；且 misfire 判定用这个字段，普通 cron 点会被误判为迟到。
- 后台 shell 不绑定 owner 会话，删除会话不会终止其后台 shell；后台子代理在 JobRegistry 超限时被静默放行。
- Off-Peak 的 `resume_session` 从未被消费（真假都复用原会话），重试无退避、崩溃恢复不计次。
- `ConditionEvaluator` 对 async 的 `list_goals()` 未 await，异常被吞后 NO_ACTIVE_TASKS 恒真。
- Goal 手动执行路径只在每轮结束后心跳，单轮 >120s 会被 recovery 误判过期。
- JobRegistry 终态记录永不清理，且没有查询 API。

**目标**：在不改变产品语义的前提下消除上述缺陷，全部配套单元测试；为 Phase 1 的 occurrence 账本 / 准入背压 / 验证式目标打好地基。

**不做**（留给 Phase 1+）：槽位级 occurrence 账本、catch-up 策略、全局优先级队列、wait barrier、独立 verifier、前端任务中心扩展、多实例 leader lease。

## 技术方案

以"最小语义修正"为原则：不新建调度框架，不改变现有表的主键与状态机，只补齐缺失语义并修复错误路径。

### 数据层

新增 migration **v30** `_v30_task_system_correctness`：

- `autonomous_goals` 增加三列：
  - `trigger_mode TEXT NOT NULL DEFAULT 'immediate'`
  - `execution_conditions TEXT NOT NULL DEFAULT '[]'`（JSON）
  - `block_reason TEXT`（JSON：`{"code": ..., "detail": ...}`）
- `off_peak_tasks` 增加两列：
  - `next_retry_at TEXT`（退避后可再次被 claim 的时间，NULL = 立即可领取）
  - `result_session_id TEXT`（非恢复模式执行时创建的新会话 ID）

幂等：`PRAGMA table_info` 判列存在性（同 v24 风格）。

### 执行层

1. **GOAL 自动启动**：`AutonomousGoalScheduler.register_to_scheduler(..., loop=main_loop)` 用 `asyncio.run_coroutine_threadsafe` 把检查协程投递到 lifespan 主循环；无 loop 时保留 `asyncio.run` 兜底并告警（仅测试/异常路径）。
2. **GOAL 停止语义**：`GoalService` 维护 `_loop_tasks: Dict[goal_id, asyncio.Task]`；`pause/block/cancel/disarm` 取消对应 task；`_should_continue` 把 PAUSED/BLOCKED/DISARMED 视为终止；循环正常退出时若仍是 RUNNING（预算耗尽）落 PAUSED + 释放 claim。
3. **GOAL 心跳**：`_execute_loop` 起独立心跳 task（30s 续约），`finally` 取消；时间窗等待分支先释放 claim，睡醒后重新 `try_claim`。
4. **定时退避**：失败且未达上限时把 APScheduler 作业重排为该任务的 `DateTrigger(backoff 时间)`；成功后恢复 `CronTrigger`；启动时若 `last_status == "failed"` 且 `next_run` 在未来，按该时间登记重试。
5. **Off-Peak**：`ChatExecutor` 契约改为 `(session_id, prompt, resume_session, title) -> Awaitable[str]`（返回实际执行的会话 ID；`resume_session=False` 时由装配层新建会话）；`increment_retry` 写 `next_retry_at` 指数退避；`claim_due` 过滤未到期任务；`recover_interrupted` 计次并按上限转 FAILED。
6. **后台任务**：`BashSession` 增加 `owner_session_id`（含 `bash_sessions` 表动态加列）；`BashSessionRegistry.terminate_owner_sessions()`；两条会话删除路由调用；`agent_background` 先注册 JobRegistry 再起 task，超限返回失败；JobRegistry 增加终态 TTL 清理与 `GET /api/v1/jobs`。
7. **ConditionEvaluator**：新增 async 评估路径（`evaluate_async / evaluate_all_async`），scheduler 使用之；同步路径对无法判定场景保守返回 False。
8. **Hex 路由**：`/chat` 补齐 `notify_user_run_started` / `notify_session_settled` 钩子，与 legacy 一致。

## 涉及文件

| 类型 | 文件 |
|---|---|
| 新增 | `backend/data/migrations/v30_task_system_correctness.py`、`backend/api/jobs_router.py`、`backend/tests/unit/test_task_system_correctness_phase0.py`（可拆多文件） |
| 修改 | `backend/data/migrations/runner.py`、`backend/data/goal_repository.py`、`backend/services/goal_service.py`、`backend/services/autonomous_goal_scheduler.py`、`backend/services/condition_evaluator.py`、`backend/services/scheduler.py`、`backend/domain/off_peak.py`、`backend/data/off_peak_repository.py`、`backend/services/off_peak_service.py`、`backend/api/off_peak_router.py`、`backend/api/autonomous_goals_router.py`、`backend/tools/off_peak.py`、`backend/tools/agent_background.py`、`backend/tools/bash_session.py`、`backend/tools/bash_session_persistence.py`、`backend/tools/bash_tool.py`、`backend/services/job_registry.py`、`backend/api/hex_routes.py`、`backend/api/legacy_session_routes.py`、`backend/main.py` |
| 测试 | `backend/tests/unit/test_schema_migrations.py`、`test_goal_*`、`test_off_peak*.py`、`test_misfire_backoff.py`、`test_job_registry.py`、`test_agent_tool_background.py`、`test_idle_deferred_execution.py`、`backend/tests/api/*` |

## 实施步骤

### T1 迁移 v30 + schema 测试
- [x] 新建 `v30_task_system_correctness.py`，沿用 v24 的 `PRAGMA table_info` 幂等风格。
- [x] `runner.py` 注册 v30。
- [x] `test_schema_migrations.py` 期望版本集合加入 30。
- 验证：`pytest backend/tests/unit/test_schema_migrations.py -q`

### T2 GOAL 持久化字段
- [x] `GoalRepository.create/update/_row_to_goal` 读写 `trigger_mode / execution_conditions / block_reason`。
- [x] `UpdateGoalIn` 支持 `trigger_mode / execution_conditions`（可选）。
- [x] 新增 repository 往返测试（真实 SQLite fixture）：CONDITIONAL + conditions + block_reason 读回一致；旧行缺列时回落默认。

### T3 GOAL 执行控制
- [x] `GoalService._loop_tasks` + 启动登记 / done 回调清理。
- [x] `pause_execution / block_execution / cancel_execution / disarm_execution` 取消在飞 task。
- [x] `_should_continue` 终止状态加入 PAUSED/BLOCKED/DISARMED。
- [x] `_execute_loop` 心跳 task（30s）+ 正常退出预算收口（RUNNING → PAUSED + 释放 claim）。
- [x] 时间窗等待分支：释放 claim → sleep → `try_claim` 重新认领，失败则退出。
- 测试：pause 后循环停止（fake repo + 可控 execute_round）；预算耗尽落 PAUSED；heartbeat 在长轮中被调用；窗口外唤醒重认领。

### T4 调度器 async 投递 + ConditionEvaluator
- [x] `ConditionEvaluator` 增加 `evaluate_async / evaluate_all_async`，NO_ACTIVE_TASKS 走 `await goal_service.list_goals(status=RUNNING)`；异常保守 False。
- [x] `AutonomousGoalScheduler.check_and_start_pending_goals` 使用 async 评估；修正 `started_count` 被覆盖为 0 的问题。
- [x] `register_to_scheduler(..., loop=...)` 用 `run_coroutine_threadsafe`；main.py `_deferred_startup_init` 传入 `main_loop`。
- 测试：async 条件评估 fake service；调度器回调在注入 loop 时不使用 `asyncio.run`（用 MagicMock loop 断言 `run_coroutine_threadsafe` 被调用）。

### T5 定时任务退避重排
- [x] `_record_run` 失败分支：recurring 且未达上限时 `_schedule_retry(task, next_run)`（DateTrigger）；禁用时移除。
- [x] 成功分支：recurring 且仍 enabled 时恢复 CronTrigger（`_schedule_job`）。
- [x] `_schedule_job`：若 `last_status == "failed"` 且 `next_run > now`，按 DateTrigger 登记（跨重启保留退避）。
- 测试：失败后 APScheduler 作业为 DateTrigger 且触发时间≈backoff；随后成功恢复 CronTrigger；重启场景（新 service 加载 failed 任务）登记 DateTrigger。

### T6 Off-Peak 执行语义
- [x] 域模型 + repository：`next_retry_at / result_session_id` 字段、claim 过滤、`increment_retry` 退避、`recover_interrupted` 计次/超限 FAILED、`mark_completed(result_session_id)`。
- [x] `OffPeakService` 新 executor 契约（4 参，返回会话 ID）；no-executor 分支不变。
- [x] `main.py` executor：`resume_session=True` 复用原会话；False 调 `chat_service.create_session(title=...)` 新会话执行并返回新 ID。
- [x] API 响应 / LLM 工具输出补 `result_session_id / next_retry_at`。
- 测试：claim 过滤未来 `next_retry_at`；退避递增与上限；崩溃恢复计次；resume_session 两分支（fake executor 记录参数与返回值）；新会话 ID 落库并可查询。

### T7 后台任务统一
- [x] `agent_background`：注册前置；`RuntimeError` → `ToolResult(success=False)`；注册异常不再静默吞掉并发拒绝。
- [x] `JobRegistry`：记录 `ended_at`；`prune_terminal(ttl_seconds=3600)`；register 时顺带清理；测试。
- [x] `jobs_router.py`：`GET /jobs?owner=` 返回快照；main.py 挂载 `/api/v1`；测试直接调用路由函数。
- [x] `BashSession.owner_session_id`；`register(..., owner_session_id=)`；bash_tool 传 tool context session；持久化加列并恢复；`terminate_owner_sessions()`；hex + legacy 删除会话路由调用（fail-open）。
- 测试：JobRegistry 清理；后台子代理超限返回失败；terminate_owner_sessions 只杀目标会话（用假注册表或 monkeypatch terminate）。

### T8 Hex 续跑钩子
- [x] hex `/chat`：run_turn 前置 `notify_user_run_started`，成功后 `notify_session_settled`（fail-open）。
- 测试：monkeypatch driver 断言调用顺序（成功路径），异常路径不调用 settled。

### T9 回归验证
- [x] `ruff check` 改动文件。
- [x] 运行受影响单测集合 + 全量 `backend/tests/unit`（或 CI 同款子集）：全量 unit 17495 passed / 36 skipped / 4 failed；4 个失败在干净 main 基线同样复现（git_tool ×3 + retry_resilience ×1，环境性预存），与本次改动无关。
- [x] `test_schema_migrations.py` 全绿；`--tighten` 棘轮如涉及另行处理。

## 风险评估与依赖

- **行为变更**：`resume_session=False` 从"复用原会话"变为"新建会话"，这是设计文档既定语义（`backend/domain/off_peak.py:74`），但存量用户无感（此前字段没生效）。新会话失败时任务仍走重试，`result_session_id` 仅成功后落库。
- **定时任务语义**：退避重排会改变 APScheduler job 的 trigger 类型（Cron → Date → Cron），不影响持久化字段与 UI；`run_now` 不受影响。
- **迁移**：v30 只加列，SQLite 无重写；win7 分支 cherry-pick 时版本号需顺延（win7 当前独立序列，实施后同步确认）。
- **双分支**：全部代码需 cherry-pick 到 `release/win7`，遵守 py38 约束（禁 PEP 585 运行时注解、pydantic v1/v2 shim、`datetime.UTC` 不可用）。
- **测试环境**：一律使用 `conda run -n sage-backend` 或 `/home/fz/anaconda3/envs/sage-backend/bin/python`。

## 后续规划（不在本计划）

1. **Phase 1**：occurrence 账本（`scheduled_occurrences`，run_id 幂等 = `job_id:scheduled_at`）、先推进后派发 + pending slot、misfire catch-up 三态记账、投递状态分离；Off-Peak 凭据化认领 + 优先级 + 公平性；任务中心接入 off_peak / JobRegistry；`/scheduled/doctor`、`/scheduled/runs` 前端接线。
2. **Phase 2**：GOAL 独立 verifier、wait barrier、预算熔断（token / turn / active-seconds、连续同因阻塞 3 轮才 block、每 5 轮终审）、重启不自动 arm（boot 标识）；后台输出环与进度式卡死检测；通知聚合 / 静默 / per-kind 开关。
3. **Phase 3**：多实例 leader lease / 独立 scheduler 进程（仅当产品需要多端并发）。
