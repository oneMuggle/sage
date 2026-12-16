# 持久化协作任务板 + write-ahead claim + 有界自动续跑（P2-T）实施计划

> 2026-12-16 · 第五轮对标（round5）批次 C · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标「编排协作缺口 · P1 持久化协作任务板 + write-ahead claim + 有界自动续跑」：

- `orch_tasks` 已有持久化任务状态，但没有执行 claim 账本：多个执行者/重启后
  并发恢复同一任务无法 CAS 仲裁；
- `lane_recovery.reconcile_orphaned_lanes` 进程重启后把孤儿 lane 一律置
  `failed`、run 置 `interrupted`，全部等用户手工 `rerunFailed`，没有有界
  自动续跑与续跑次数记录；
- 重启后恢复提示缺失（中断工具结果视为未知、先验证再重试副作用）。

目标（对标 DSH TeamTaskBoard CAS / openclaw Workboard / opencode
`claim + resume_attempts` / hermes `claim_auto_resume`）：

1. **持久化任务板 claim 列**（迁移 v47）：`orch_tasks` 增加
   `claim_owner` / `claimed_at` / `claim_expires_at` / `resume_attempts`；
   `OrchTask` 与仓储读写。
2. **write-ahead claim**：子代理真正开跑前先落 claim（owner + 租约），
   终态释放；claim 冲突（其他活跃执行者）任务明确失败
   `task_claim_conflict`；任务行缺失时 fail-open 不阻断既有测试。
3. **有界自动续跑**：`lane_recovery` 对孤儿 lane：
   - `resume_attempts < max_resume_attempts`（默认 2，env
     `SAGE_ORCH_MAX_RESUME_ATTEMPTS`，0 = 关闭）→ 原子递增尝试次数
     （write-ahead，先记账再续跑）、任务行回到 `pending`、释放 claim、
     记录可续跑（`resumed_task_ids`）；run 仍置 `interrupted`（可人工/自动
     触发 rerun）；
   - 超过上限 → 任务行 failed `attempts_exhausted`，记入
     `exhausted_task_ids`，等人工处理；
   - 恢复提示常量 `RESUME_PROMPT`（中断工具结果视为未知先验证再重试）。
4. **任务板 API**：`GET /orch/runs/{run_id}/board`（任务板快照：状态 /
   claim / resume_attempts / counts / max_resume_attempts / resume_prompt）；
   `POST /orch/runs/{run_id}/auto-resume`（仅当存在 `resume_attempts>0` 的
   未完成任务时复用 rerun-failed 生成 plan_override，否则 409）。
5. **可观测**：`_run_detail` 任务项透出 `claim_owner` / `resume_attempts`。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/data/migrations/v47_orch_task_board_claims.py`（新） | `orch_tasks` 增 `claim_owner`/`claimed_at`/`claim_expires_at`/`resume_attempts` 四列 + `idx_orch_tasks_claims(run_id, claim_expires_at)`；幂等、缺表容忍 |
| `backend/data/migrations/runner.py` | 导入并 `register_migration(47, "orch_task_board_claims", ...)` |
| `backend/data/orch_task_repo.py` | `OrchTask` 新字段；`_row_to_task` 兼容旧列；`claim_task` / `release_claim` / `try_claim_auto_resume(force=...)` CAS 方法 |
| `backend/orchestration/task_board.py`（新） | `TaskBoard` 封装（claim/release/try_claim_auto_resume/snapshot）、`RESUME_PROMPT`、`max_resume_attempts()` env 解析、错列 fail-open 策略 |
| `backend/orchestration/lane_recovery.py` | 孤儿 lane 优先有界自动续跑（`claim_auto_resume(force=True)` → release → pending；超限 failed attempts_exhausted）；`ReconciliationResult` 增 `resumed_task_ids`/`exhausted_task_ids` |
| `backend/orchestration/chat_dispatcher.py` | `__init__` 建 `TaskBoard` + `_claim_owner`；`_run_one_inner` preset 早退后 write-ahead claim（冲突 → failed `task_claim_conflict`）；`_persist_task_state` 终态释放 claim |
| `backend/api/orch_board_routes.py`（新） | `GET /orch/runs/{run_id}/board` + `POST /orch/runs/{run_id}/auto-resume`；由 `orch_routes.router` include |
| `backend/api/orch_routes.py` | include `_board_router`；`_run_detail` 任务项加 claim_owner/resume_attempts |
| 测试 | 新 `backend/tests/unit/test_task_board.py`、`test_chat_dispatcher_task_board.py`、`test_orch_board_api.py`；更新 `test_lane_recovery.py`、`test_schema_migrations.py`（47）；既有 dispatcher 回归 |
| 文档 | `docs/technical/227-task-board-auto-resume.md`（win7 §227）+ README 行 + 本计划 |

## 实施步骤

- [x] 步骤 1：迁移 v47 + runner 注册 + schema 测试
- [x] 步骤 2：orch_task_repo 新字段与 CAS 方法 + `task_board.py` + `test_task_board.py`
- [x] 步骤 3：lane_recovery 有界自动续跑 + 更新 `test_lane_recovery.py`
- [x] 步骤 4：chat_dispatcher write-ahead claim/release + `test_chat_dispatcher_task_board.py`
- [x] 步骤 5：任务板 API（board / auto-resume）+ `test_orch_board_api.py` + `_run_detail` 字段
- [x] 步骤 6：ruff / py38 扫描 / 架构棘轮基线（实测）/ pytest 定向回归
- [ ] 步骤 7：PR main → cherry-pick win7（章节 §227）→ 双合并 → 计划删除 PR →
      worktree/分支清理 → 记忆更新

## 风险评估与依赖

- 既有 `test_lane_recovery.py` 断言孤儿任务一律 failed —— 行为按需求变更，
  同步更新测试（覆盖 resume 授予 / exhausted / 关闭开关三条路径）。
- 既有 dispatcher 单测若直接调 `_run_one` 缺 orch_tasks 行 → `claim_task`
  对缺失行返回 True（fail-open），不破坏历史用例。
- 迁移 v47 对精简 fixture 库（无 orch_tasks 表）跳过，与 v32/v43 同款。
- win7：py38 注解、基线独立实测值、章节号 §227。
