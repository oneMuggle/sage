# 计划漂移终态审计（P2-W）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（任务规划 · 计划漂移审计）。

## 1. 背景

- `plan_freeze.canonical_plan_digest` 在首次派发将已批准计划冻结进
  `plan_json["approved_plan"]`（digest/tasks/frozen_at/revision），但此前
  只写不比对；
- 运行中 conductor 经 `update_pending_task` / `cancel_pending_task` /
  `add_task_to_plan` 动态调整计划后，终态没有相对已批准基线的漂移审计事件；
- 未完成计划（全部计划任务已派发但仍有非 done 任务）或漂移时，缺少一次
  非递归对账提示（minimax/openclaw `plan_completion_check`）。

## 2. 实现

### 2.1 漂移计算（`backend/orchestration/plan_freeze.py`）

- `build_plan_drift(approved, current_tasks, current_revision)`：对比已批准
  快照 digest 与当前任务 canonical digest；相同/无基线 → None；否则返回
  `{drift, approved_digest, current_digest, approved_revision,
  current_revision, added_task_ids, removed_task_ids, changed_task_ids,
  drift_count}`（按 task_id 逐任务 digest 归类增/删/改）；
- `detect_plan_drift(plan_json)`：解析 `orch_runs.plan_json` 的
  `approved_plan` 与 `tasks` 调 `build_plan_drift`；畸形/缺失全程 fail-open
  返回 None。

### 2.2 终态审计事件（`backend/api/chat_stream_support.py`）

- `RunEventType.PLAN_DRIFT = "plan.drift"`（`backend/domain/orch_events.py`）；
- `_finalize_orch_run` finalize 后读取 run.plan_json，`detect_plan_drift`
  命中时 warning 日志 + `_publish_plan_drift_event` 发布 canonical
  `plan.drift`（payload = drift 字段 + `terminal_status`，经 EventHub，
  EventHub 缺失/fail-open 绝不阻塞收尾）。

### 2.3 一次非递归对账提示（`backend/orchestration/chat_dispatcher.py`）

- `_freeze_approved_plan` 缓存 `_approved_plan_snapshot` /
  `_approved_plan_digest`（含既有 approved_plan 读取）；
- `dispatch()` 收尾调用 `_maybe_append_plan_reconciliation(aggregated)`：
  计划相对已批准基线漂移，或全部计划任务已派发（plan_covered）但仍有
  非 done 任务时，向聚合文本追加一次 `[计划对账]` 提示并置
  `_plan_reconciled = True`（每 run 至多一次、不递归、不额外发工具调用）；
  未命中不改聚合；异常 fail-open。

### 2.4 可观测与前端事件面

- `OrchRunDetail.plan_drift` 可选字段（`GET /orch/runs/{run_id}` 与
  `/orch/runs?session_id=` 返回实时漂移摘要；无漂移 null）；
- 前端 canonical 事件面：`RunEventType` 联合增 `'plan.drift'`、
  `orchEventStream` 白名单、`EventTimeline` 中文标签「计划漂移」。

## 3. 测试

- `backend/tests/unit/test_plan_drift_audit.py`（12 例）：`build_plan_drift`
  同计划/无基线；`detect_plan_drift` 无 authorized / 畸形 / 同任务 / 增删改
  差异；`_finalize_orch_run` 漂移发布 `plan.drift` payload、无漂移不发布；
  dispatcher 对账提示（未完成一次、漂移一次、部分派发不提示、端到端 dispatch
  追加）；`_run_detail.plan_drift`；
- 既有回归：`test_plan_freeze` / `test_orch_run_notifications` /
  `test_chat_stream_support` / `test_orch_rerun_failed` 共 57 + 新增 12；
  `test_chat_dispatcher.py` 44 passed；前端 events/timeline 5 文件 25 passed；
  ruff / py38 扫描 / 架构棘轮（orch_routes 832 / chat_dispatcher 3671）通过。

## 4. 风险与后续

- 审计全链路 fail-open：事件发布/对账提示失败不影响 run 收尾与聚合返回。
- `_persist_plan` 已保留 `approved_plan`；修订快照仅存 digest/frozen_at/
  revision（不重复冻结全量）。
- 对账提示依赖 `_dispatched_plan_ids` 覆盖全计划；部分派发批次不误提示。
