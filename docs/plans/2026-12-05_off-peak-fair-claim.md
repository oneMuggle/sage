# Off-Peak 公平认领与去重 — Phase 1 批次 2a

> 分支：`feat/off-peak-fair-claim`（worktree `.worktrees/feat-off-peak-fair-claim`，基于 `origin/main 6aa176832`）
> 上位方案：任务系统优化建议 Phase 1 的 Off-Peak 优先级/公平性子集。本批次**不新增迁移**（v31 已被 Phase 1 槽位账本占用，v32 留给并行 PR #3508），只做无需 schema 的公平性与去重增强。

## 背景与目标

Off-Peak 当前按 `created_at ASC` 全局 FIFO 认领（默认每次 claim 2 条）：

- 一个会话灌满 5 条 QUEUED 后，会连续占用 dispatch 名额，其它会话任务被饿死；
- LLM 重试/重复提交同标题任务会产生多条重复执行；
- 任务中心/诊断只能按 session 查询，缺少跨会话视图。

**目标**：

1. **跨会话公平**：`claim_due` 改为按会话轮转（round-robin），先保证每个有排队任务的会话各取一条，再按剩余名额补位；会话内仍按 `created_at` 升序。
2. **同键最新胜**：同一会话已存在同标题 QUEUED 任务时，创建接口更新原任务（prompt/idle_level/resume_session/max_retries）而不是插入重复行。
3. **跨会话视图**：新增 `GET /api/v1/off-peak/all?status=&limit=`（任务中心/诊断用途），`OffPeakService.list_all_tasks`。
4. 兼容既有 QUEUED 上限（每会话 5）、idle level 分层、`next_retry_at` 退避过滤。

**不做**：新 `priority` 列（等 v32 空窗后随迁移批次落地）、前端任务中心接线（批次 2b）、通知桶拆分。

## 技术方案

### 1. 公平认领（`OffPeakRepository.claim_due`）

- 在同一 `BEGIN IMMEDIATE` 内取候选：`status='queued'`、idle level 允许、`next_retry_at` 到期，按 `created_at ASC` 取 `limit * FAIRNESS_WINDOW`（窗口默认 50，至少 limit）条；
- Python 侧对候选做「会话轮转」：每轮从每个会话取一条（会话按最早任务 `created_at` 排序），直到 `limit` 或候选耗尽；
- 逐条 CAS `queued → running` 并返回。
- 纯 SQL 修改无法表达轮转，故保留事务 + Python 选择；候选窗口限制避免全表扫描。

### 2. 同键最新胜（`OffPeakService.create_task` + repository）

- 新增 `OffPeakRepository.find_queued_by_title(session_id, title)`；
- `create_task` 命中时调用 `update_queued(task_id, prompt, idle_level_required, resume_session, max_retries)`（状态保持 queued，`created_at` 不变以保持队列位置），返回更新后的任务；
- 未命中走原 `create`。

### 3. 跨会话列表

- `OffPeakService.list_all_tasks(status=None, limit=50)`；
- `GET /off-peak/all`（必须定义在 `/{task_id}` 之前，避免被路径参数吞掉）；返回 `{"tasks": [...]}`，字段同现有响应模型（prompt 截断到 200 字符，避免跨会话界面泄露长内容）。

## 涉及文件

- `backend/data/off_peak_repository.py`
- `backend/services/off_peak_service.py`
- `backend/api/off_peak_router.py`
- `backend/tests/unit/test_off_peak.py`（fairness / dedupe / list_all）
- `backend/tests/integration/test_off_peak_api.py`（若不存在则并入 test_off_peak 端到端用例）
- `docs/plans/2026-12-05_off-peak-fair-claim.md`（本文件）

## 实施步骤

- [x] T1 `claim_due` 会话轮转 + 候选窗口
- [x] T2 `find_queued_by_title` / `update_queued` + `create_task` 最新胜
- [x] T3 `list_all_tasks` + `GET /off-peak/all`
- [x] T4 测试：公平性（A×3 + B×1，limit=2 → 各 1）、同键去重、跨会话列表、既有 claim/retry 回归（定向 319 passed）
- [x] T5 ruff + 定向回归 + 全量 unit（本改动无迁移；ruff/py38/architecture 全绿）

## 风险与兼容

- 公平认领会改变多会话排队时的执行顺序（单会话或无竞争时行为不变）。
- 同键去重会让「同会话同标题重复提交」复用原 task_id；对外可见的总数减少，属预期。
- `GET /off-peak/all` 对 prompt 截断，完整内容仍可按 task 详情（限定 session）获取。
- win7 仅需 cherry-pick 代码（无迁移），按双分支规范同步。
