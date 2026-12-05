# 定时任务 Occurrence（槽位）账本 — Phase 1 批次 1

> 分支：`feat/scheduled-occurrence-ledger`（worktree `.worktrees/feat-scheduled-occurrence-ledger`，基于 `origin/main a73dd7115`）
> 上位方案：任务系统优化建议（2026-12-04）Phase 1 的 S1–S3 + S8 子集。本文只覆盖**定时任务槽位账本**；Off-Peak 优先级/公平性与前端接线留作批次 2。

## 背景与目标

Phase 0 已修复：自动启动线程安全、GOAL 停止语义、定时失败退避真实重排（DateTrigger → CronTrigger）、Off-Peak 退避/崩溃计次等。定时任务仍缺少**槽位级原子语义**：

- 只有任务级 SQL 认领（claim_running），没有"这个 scheduled_at 是否已执行"的账本；
- 进程崩溃/重启窗口内可能重复 fire 或静默漏跑；
- misfire skip/expire 当前被计入失败计数并触发退避重试（Phase 0 遗留语义），诊断上分不清"错过"与"失败"；
- 失败重试没有 attempt 计数，无法回答"该槽位重试了几次"。

**目标**：引入 `scheduled_occurrences` 账本，实现：

1. **槽位级 at-most-once**：`run_id = task_id:scheduled_at` 主键；已完成/已跳过/未知的槽位永不重跑；
2. **重试归属同一槽位**：失败退避重试沿用原 `run_id`，仅 attempt 递增；成功后槽位 completed；
3. **misfire 三态落账**：skip → occurrence `skipped`、expire → `missed`，均**不计失败**、不触发退避；run_late 正常执行；
4. **重启恢复**：崩溃时滞留在 running 的槽位启动期标记 `unknown`；已持久化的 pending 槽位随重试时间继续使用；
5. **可观测**：`scheduled_occurrences` 暴露于 doctor 快照与新 REST 端点；启动期清理 30 天前记录。

**不做**：跨实例 leader lease、catch-up 折叠策略（latest-only/逐槽补跑）的完整实现、投递状态独立建模（outbox 已 at-least-once）、Off-Peak 优先级、前端 UI。

## 技术方案

### 数据层（schema v31）

`backend/data/migrations/v31_scheduled_occurrences.py`：

```sql
CREATE TABLE IF NOT EXISTS scheduled_occurrences (
  run_id       TEXT PRIMARY KEY,   -- f"{task_id}:{scheduled_at}"（manual: f"{task_id}:manual:{ms}"）
  task_id      TEXT NOT NULL,
  scheduled_at INTEGER NOT NULL,   -- 计划触发时刻（epoch ms）
  status       TEXT NOT NULL CHECK(status IN
                 ('claimed','running','completed','failed','missed','skipped','unknown')),
  attempt      INTEGER NOT NULL DEFAULT 0,
  error        TEXT,
  created_at   TEXT NOT NULL,      -- ISO-8601 UTC
  updated_at   TEXT NOT NULL,
  finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_scheduled_occurrences_task
  ON scheduled_occurrences(task_id, scheduled_at DESC);
CREATE INDEX IF NOT EXISTS idx_scheduled_occurrences_status
  ON scheduled_occurrences(status);
```

同迁移为 `scheduled_tasks` 增加：

- `pending_occurrence_run_id TEXT`
- `pending_occurrence_scheduled_at INTEGER`

（失败退避重试跨重启仍归属原槽位。）

### 领域模型

`ScheduledTask` 增加可选字段并在 `to_dict/from_dict`、`ScheduledTaskRepository._COLUMNS` 中透传：

- `pending_occurrence_run_id: Optional[str] = None`
- `pending_occurrence_scheduled_at: Optional[int] = None`

### 槽位仓储

`backend/data/scheduled_occurrence_repository.py`（`ScheduledOccurrenceRepository`，复用 `_SQLITE_LOCK` + `BEGIN IMMEDIATE`）：

- `begin(task_id, scheduled_at, run_id=None) -> Optional[dict]`：
  `INSERT OR IGNORE (status='claimed')`，再 CAS `claimed|failed → running, attempt+1`；
  返回 row 表示认领成功；`completed/missed/skipped/unknown/running` 返回 None。
- `finish(run_id, *, status, error=None)`：写 `completed|failed` + finished_at。
- `record_terminal(task_id, scheduled_at, run_id, status, error)`：misfire skip/expire 等未执行槽位直接落终态。
- `fail_stale_running(cutoff_iso) -> int`：启动恢复，running 且 `updated_at < cutoff` → unknown。
- `prune(before_iso, limit=5000) -> int`：清理 30 天前记录。
- `list_recent(task_id=None, limit=20)`、`counts_by_status()`：诊断用。

### 调度器接线（`services/scheduler.py`）

1. `SchedulerService.__init__` 在 `db` 存在时构建 occurrence 仓储；`None` 时退化为无账本（JSON/单测模式）。
2. `_fire_scheduled(task)`：
   - 计算槽位：优先 `current.pending_occurrence_*`；否则 `scheduled_at = current.next_run or now_ms`，`run_id = f"{id}:{scheduled_at}"`；
   - misfire：
     - `skip`：`record_terminal(status='skipped')` + `_record_missed_slot`（推进 next_run、清 pending、**不计失败**、保持 CronTrigger）；
     - `expire`：`record_terminal(status='missed')` + 现有 `_expire_task`；
     - `run_late`：照常 `_fire`（槽位仍用原 scheduled_at）。
   - 调用 `_fire(current, occurrence_run_id=..., scheduled_at=...)`。
3. `_fire(task, occurrence_run_id=None, scheduled_at=None)`：
   - 任务级认领后，`begin` 槽位；返回 None → 释放任务认领并跳过（不写 last_status/不推通知）；
   - 执行收尾时 `finish(run_id, status=completed|failed, error)`；
   - `_record_run` 透传槽位信息：失败可重试时持久化 `pending_occurrence_*`；成功/终态失败时清空。
4. `run_now()` 手动触发：每次生成 `task_id:manual:<ms>` 槽位，不做去重，但同样记账。
5. `get_doctor_snapshot()` 增加 `recent_occurrences`（最近 20 条）与 `occurrence_status_counts`。

### 崩溃恢复（`services/task_recovery.py`）

`recover_interrupted_occurrences(occurrence_repo=None, cutoff_seconds=900)`：把 15 分钟前仍为 `running` 的槽位标记 `unknown`；由 main 启动期在 scheduled task recovery 之后调用。`recover_interrupted_scheduled_tasks` 同时清理 stale pending 字段（对应槽位若已终态则由 `begin` 去重）。

### API

`GET /api/v1/scheduled/occurrences?task_id=&limit=`（只读；按 `scheduled_at` 倒序），`scheduled_router.py` 暴露。

## 涉及文件

| 类型 | 文件 |
|---|---|
| 新增 | `backend/data/migrations/v31_scheduled_occurrences.py`、`backend/data/scheduled_occurrence_repository.py`、`backend/tests/unit/test_scheduled_occurrence_ledger.py` |
| 修改 | `backend/data/migrations/runner.py`、`backend/domain/scheduler.py`、`backend/services/scheduler_repository.py`、`backend/services/scheduler.py`、`backend/services/task_recovery.py`、`backend/api/scheduled_router.py`、`backend/main.py`、`backend/tests/unit/test_schema_migrations.py`、`backend/tests/unit/test_misfire_backoff.py` |

## 实施步骤

- [x] T1 v31 迁移 + schema 测试版本集合 31
- [x] T2 `ScheduledTask` / `ScheduledTaskRepository` 挂 pending occurrence 字段
- [x] T3 occurrence 仓储（begin/finish/record_terminal/fail_stale/prune/list）
- [x] T4 调度器槽位接线（`_fire` / `_fire_scheduled` / `_record_run` / `_record_missed_slot`）
- [x] T5 启动恢复 + 清理 + main 装配
- [x] T6 doctor / REST 端点
- [x] T7 测试：槽位去重、重试同槽位 attempt、misfire 三态、崩溃恢复、prune、迁移（`test_scheduled_occurrence_ledger.py` 12 项）
- [x] T8 ruff + 定向回归 + 全量 unit（确认无新增失败）：ruff 全绿；定向 363 passed；全量 unit 17623 passed/36 skipped/5 failed，其中 4 项为已知环境性预存（git_tool ×3 + retry_resilience ×1），新增的 `test_scheduled_task_m3_fields` 断言已随新字段修复并复跑通过。

## 风险与兼容

- **行为变更**：misfire skip 不再计入失败/不触发退避重试（改为推进下一个 cron 并落 `skipped` 账），与 hermes "错过不补"语义一致；`expire` 仍禁用任务。既有 `test_misfire_backoff` 中 skip 断言需更新。
- **存储增长**：每次触发一行；30 天清理 + 索引，量级可控（分钟级任务约 4.3 万行/月）。
- **JSON 模式**：无 db 的旧路径（单测/兼容）不启用槽位账本，行为与 Phase 0 一致。
- **win7**：v31 与主分支同号（win7 当前 v30）；cherry-pick 时按 win7 序列确认，py38 语法已考虑。
- **并行 PR**：main 上其他任务系统改动若触碰 `scheduler.py`/`scheduled_router.py`，合并时按两侧并集处理。
