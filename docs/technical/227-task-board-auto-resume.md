# 持久化协作任务板 + write-ahead claim + 有界自动续跑（P2-T）

> 2026-12-16 · 第五轮对标（round5）批次 C 之一（编排协作 · 任务板/续跑）。

## 1. 背景

- `orch_tasks` 持久化任务状态，但缺少执行 claim 账本：并发执行者/崩溃恢复
  无法 CAS 仲裁同一任务，重启后 `lane_recovery` 一律把孤儿任务置 `failed`
  等人工 `rerunFailed`，没有有界自动续跑与尝试次数记录；
- 重启恢复时缺少提示：中断时的工具结果视为未知，需先验证效果再重试副作用。

对标：DSH `TeamTaskBoard` CAS / openclaw Workboard / opencode
`claim + resume_attempts` / hermes `claim_auto_resume`（先记账再续跑）、
「中断工具结果视为未知先验证」。

## 2. 实现

### 2.1 持久化任务板 claim 列（迁移 v47）

`backend/data/migrations/v47_orch_task_board_claims.py`（注册为迁移 47）：
`orch_tasks` 增加 `claim_owner TEXT` / `claimed_at INTEGER` /
`claim_expires_at INTEGER` / `resume_attempts INTEGER NOT NULL DEFAULT 0`
四列 + `idx_orch_tasks_claims(run_id, claim_expires_at)` 索引；幂等、缺表跳过。
`OrchTask` 与 `OrchTaskRepository._row_to_task` 兼容旧库读侧。

### 2.2 TaskBoard（`backend/orchestration/task_board.py`）

- `claim(run_id, task_id, owner)`：write-ahead claim（CAS）——仅非终态任务可
  claim；无 claim / 同 owner 重入 / 租约过期（默认 30 分钟 > 子任务 900s
  超时）可写入；其他 owner 持有活跃 claim → False；任务行不存在 → fail-open
  True；
- `release(run_id, task_id, owner)`：仅清理匹配 owner 的 claim；
- `try_claim_auto_resume(...)`：有界自动续跑 CAS —— **write-ahead** 递增
  `resume_attempts`（先记账再续跑，续跑途中再次崩溃仍消耗次数）、任务回到
  `pending`、清 error/finished_at、写 recovery claim；上限默认 2（env
  `SAGE_ORCH_MAX_RESUME_ATTEMPTS`，0 = 关闭），`force=True` 供启动期 leader
  抢占已死执行者 claim；非 force 时受活跃 claim 约束防并发双跑；
- `snapshot(run_id)`：任务板快照（状态 / claim / resume_attempts / counts：
  total、done、failed、pending、active_claims、resume_pending、
  resume_attempts_total 等）、`max_resume_attempts`、`RESUME_PROMPT`
  （「中断时的工具结果视为未知（UNKNOWN），先检查 git status 与上一次工具
  调用实际效果再继续」）。

### 2.3 调用点接线

| 调用点 | 行为 |
|---|---|
| `ChatDispatcher._run_one_inner` | preset 回放早退后、真正开跑前 `claim`（owner=`dispatcher:<run>:<id>`）；冲突 → 任务 failed `task_claim_conflict`（不执行、不清他人 claim）；任务板故障 fail-open |
| `ChatDispatcher._persist_task_state` | 终态（done/failed/cancelled/skipped）释放本 owner claim |
| `lane_recovery.reconcile_orphaned_lanes` | 孤儿 lane 仍置 failed；对 run 仍 running 且任务行存在的孤儿：`try_claim_auto_resume(force=True)` 授权 → 释放 claim、任务回 `pending`、记 `resumed_task_ids`；超限/关闭 → 任务 failed `orphaned_after_restart: resume_attempts_exhausted`、记 `exhausted_task_ids`；run 置 `interrupted`；`ReconciliationResult` 增 `resumed_task_ids` / `exhausted_task_ids` / `resume_prompt` |
| `backend/main.py` 启动对账日志 | 输出孤儿 lane/run/自动续跑/续跑耗尽计数 |

### 2.4 任务板 API（`backend/api/orch_board_routes.py`，由 `orch_routes` include）

- `GET /orch/runs/{run_id}/board`：任务板快照（run_status + counts + tasks +
  max_resume_attempts + resume_prompt）；未知 run → 404；
- `POST /orch/runs/{run_id}/auto-resume`：仅当存在 `resume_attempts > 0` 的
  未完成任务（lane_recovery 已记账）时复用 rerun-failed 生成
  `plan_override`（`auto_resume: true`）；run 仍 running / 无待续跑任务 → 409；
- `GET /orch/runs/{run_id}` 任务项透出 `claim_owner` 与 `resume_attempts`。

## 3. 测试

- `backend/tests/unit/test_task_board.py`（10 例）：claim owner/租约/过期抢占/
  owner 专属释放/缺行 fail-open/done 拒绝/自动续跑 write-ahead attempts 递增
  与上限/force 抢占/CAS 尊重活跃 claim/snapshot counts/env 解析；
- `backend/tests/unit/test_lane_recovery.py`（8 例）：无孤儿、有界续跑、
  耗尽、limit=0 关闭、run 非 running 不续跑、多 lane 同 run、
  二次重启消耗第二次尝试、任务行缺失容错；
- `backend/tests/unit/test_chat_dispatcher_task_board.py`（3 例）：运行中持有
  claim + done 释放、冲突任务 failed `task_claim_conflict` 且不执行/不清他人
  claim、失败任务释放 claim；
- `backend/tests/unit/test_orch_board_api.py`（5 例）：board 快照 + run detail
  字段、404、auto-resume plan_override、无 attempts 409、running 409；
- `test_schema_migrations.py`：版本集合含 v47；定向回归 58 + 既有
  `test_chat_dispatcher.py` 44 passed；ruff / py38 扫描 / 架构棘轮通过。

## 4. 风险与后续

- 有界自动续跑默认 2 次（`SAGE_ORCH_MAX_RESUME_ATTEMPTS` 可调/关闭）；续跑
  仍复用既有 `rerun-failed` / `auto-resume` 通路派发，不改变任务语义。
- claim 租约默认 30 分钟，长于默认子任务超时 900s；若调大超时需同步考虑
  租约。
- 后续：权限快照（批次 C 剩余）；其余批次 D 项按需。
