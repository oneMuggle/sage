# 任务执行内核（TEC）优化方案

**创建日期**：2026-12-02
**状态**：M0 实施中（P0 止血）
**关联分支**：`feat/task-execution-core`（主）+ `release/win7`（同步）
**参考项目**：`deepseek-harness`、`ZCode`

---

## 背景与目标

参考 `deepseek-harness`（Agent status + runMaintenance 独占声明 + goal-round-driver 续跑）与 `ZCode`（单飞 SQL 认领 + verifier 闸门 + target continuation + 双轴 idle/automation 隔离）的成熟模式，对 sage 的"闲时/后台/目标"任务体系做系统化升级。

**核心矛盾**：sage 当前五套并存的松耦合机制（Autonomous Goals / APScheduler / WakeScheduler / TaskCenter / Evolution）无公共契约层，导致：

- G1：同目标可被并发启动两遍（`start_execution` 无锁）
- G2：崩溃后目标永久卡死在 RUNNING
- G3：终态不可逆未在存储层保证
- G4：预算形同虚设（token 按 `tasks*1000` 估算）
- G5：无会话内目标续跑驱动（最大缺口）
- G6：完成判定无反作弊闸门
- G7：通知重启即丢（进程内 deque）
- G8：空闲检测只在渲染进程
- G9：条件求值半成品（RESOURCE 恒 True）
- G10：无防自派生工具策略
- G11：宕机窗口内任务永久丢失
- G12：无可观测账本

## 总体架构：分层内核 TEC

```
┌─ L5 呈现层 ── src/features/task-center/unifiedTaskModel.ts（扩展 run ledger 时间线）
├─ L4 可观测层 ── TaskRunLedger（新增）+ EventLog + 持久化通知 Outbox
├─ L3 执行层 ── planner / subagent_runner / executor（复用，加工具策略收窄）
├─ L2 调度适配器 ── CronAdapter | IdleConditionAdapter | ContinuationDriver | ManualAdapter
├─ L1 认领层 ── SQL 级单飞认领（claim_running / lease / heartbeat）
└─ L0 任务契约层 ── TaskSpec / TaskState / TaskKind / TaskBudget / TaskEvent
```

## 十个优化项（按优先级）

### P0 — 正确性（M0 止血）

| # | 项 | 关键文件 | 参考模式 |
|---|---|---|---|
| ① | SQL 级单飞认领 + 终态不可逆 | `migrations/runner.py` + `goal_service.py` + `scheduler.py` | ZCode `BEGIN IMMEDIATE`+`claim_running 0→1`；deepseek `first-wins settle` |
| ② | 崩溃恢复扫描 | 新增 `backend/services/task_recovery.py` + 接入 `main.py` | ZCode `recoverInterrupted()` app 单例 |
| ③ | 真实用量核算 | `goal_service.py:409` 替换启发式 | ZCode 真实 `tokens_used/time_used_seconds` + `budget_limited` 自动迁移 |
| ④ | 通知持久化 Outbox | 新增 `notification_outbox` 表 + 替换两个 deque | ZCode settle outbox 幂等 |

### P1 — 能力增量（M1–M2）

| # | 项 | 关键文件 | 参考模式 |
|---|---|---|---|
| ⑤ | 会话内目标续跑驱动（最大增量） | 新增 `goal_continuation_driver.py` | deepseek `goal-round-driver`；ZCode `continueActiveTargetIfIdle` |
| ⑥ | 完成判定升级为独立 Verifier 闸门 | 新增 `goal_verifier.py` | ZCode tool-less verifier + `blockedAfterConsecutiveRounds=3` |
| ⑦ | 工具策略防自派生 | `subagent_runner.py` + 编排器 | ZCode `toolDenylist` + `background:"deny"` |
| ⑧ | 统一 L0 契约层（TEC） | 新增 `backend/services/task_core/` | 后端单一实现，前端消费投影 |

### P2 — 工程完善（M3–M4）

| # | 项 | 关键文件 | 参考模式 |
|---|---|---|---|
| ⑨ | 空闲检测下沉 + 条件补齐 | Electron main + `idle_detector.py` + `condition_evaluator.py` | ZCode 双轴（服务端准入+本地执行） |
| ⑩ | 自演化纳入统一调度 | `scheduler.py` 收编 `evolution.py` / `todo_reminder.py` / `project_health_scheduler.py` | ZCode scheduler 进程统一 |

## 关键设计决策

### D1：两种"错过"语义刻意相反

定时任务 = misfire-skip（过期丢弃，记 missed）；闲时/目标 = 顺延不丢弃（保号续跑）。与 ZCode 一致，scheduler 头注释明确标注避免将来"统一"。

### D2：durable phase vs process-local activation（deepseek 式分离）

目标状态 `active/paused/blocked/complete` 持久化；`armed/disarmed` 只在进程内。**会话恢复/分叉后绝不自动继承续跑权**，必须由人显式 `resume`。

### D3：终态 SQL 层不可逆

`UPDATE ... WHERE status NOT IN ('completed','failed','cancelled')`，迟到写回影响行数为 0 时丢弃，不抛错。

### D4：双分支约束

- main：Python 3.10 + Pydantic v2
- release/win7：Python 3.8 + Pydantic v1（**禁用 PEP 604 `X | None`、PEP 585 `list[str]`**，即使 `from __future__ import annotations` 也过不了严格版）

## 实施步骤

### M0 止血（本次实施）

- [x] M0.1 数据库迁移：`autonomous_goals` 表加 `claim_running` / `claimed_at` / `lease_expires_at` 三列
- [x] M0.2 `goal_service.py::start_execution` 改为单飞认领（`claim_running=0` 校验 + lease 心跳）
- [x] M0.3 `_execute_loop` 终态写入改用 `WHERE status NOT IN (terminal)`
- [x] M0.4 同构处理 `scheduled_tasks`（`scheduler.py`）
- [x] M0.5 新增 `backend/services/task_recovery.py`（扫描 lease 过期 + 进程内无对应 task 的 RUNNING 目标，回退 pending）
- [x] M0.6 `main.py` 启动 hook 调用恢复扫描
- [x] M0.7 `goal_service.py:409` 用真实 LLM usage 替换 `tasks_executed * 1000`
- [x] M0.8 新增 `notification_outbox` 表 + `NotificationOutbox` 类替换两个 deque
- [x] M0.9 Electron 侧适配（pull → 回执 `delivered_at`）
- [x] M0.10 单元/集成测试（单飞并发、恢复扫描、outbox 幂等、崩溃后重试）
- [x] M0.11 win7 分支同步（cherry-pick，py38 兼容适配）

### M1 续跑驱动（后续）

- [x] M1.1 新增 `session_target` 表 + `goal_continuation_driver.py`
- [x] M1.2 接 `agent/status → 'idle'` 事件
- [x] M1.3 会话级独占认领
- [x] M1.4 前端 resume 控件 + 状态显示

### M2 Verifier 闸门（后续）

- [x] M2.1 `goal_verifier.py`（tool-less、独立 max_tokens）
- [x] M2.2 `blockedAfterConsecutiveRounds=3`
- [x] M2.3 prompt：完成审计清单
- [x] M2.4 阻塞阈值 UI

### M3 工具策略（后续）

- [x] M3.1 idle/continuation 派发 toolDenylist
- [x] M3.2 子代理 `background:"deny"`

### M4 统一调度（后续）

- [x] M4.1 收编 `evolution.py` / `todo_reminder.py` / `project_health_scheduler.py`
- [x] M4.2 统一 TaskState 枚举
- [x] M4.3 Run Ledger + 事件时间线 UI

## 风险评估

| 风险 | 缓解 |
|---|---|
| 迁移窗口与现有 goals 数据兼容 | 增量迁移（ADD COLUMN），老数据默认 `claim_running=0` 立即可用 |
| 续跑驱动可能与用户手动回合抢同一会话 | 会话级独占认领 + pause 用户优先 |
| 双分支 py38 约束 | 全程避免 PEP 604/585；`check_py38_compat.py` 作门 |
| idle 判定下沉需 Electron main 上报 | 跨进程 IPC；先用渲染进程+main 双源聚合，后续再做独立 idle daemon |
| 当前分支是 docs 分支 | 已在 `feat/task-execution-core` worktree 工作 |

## 涉及的关键文件（M0 范围）

- `backend/data/migrations/runner.py`（新增迁移）
- `backend/data/goal_repository.py`
- `backend/services/goal_service.py`
- `backend/services/scheduler.py`
- `backend/services/background_notifications.py`
- `backend/services/goal_notifications.py`
- `backend/services/autonomous_goal_scheduler.py`
- `backend/services/task_recovery.py`（**新增**）
- `backend/services/notification_outbox.py`（**新增**）
- `backend/main.py`（启动 hook）
- `backend/api/scheduled_router.py`
- `electron/schedulerNotifications.ts`（outbox 回执）
- 测试：`backend/tests/unit/test_goal_service.py`、`backend/tests/unit/test_scheduler.py`、新增 `test_task_recovery.py` / `test_notification_outbox.py`
