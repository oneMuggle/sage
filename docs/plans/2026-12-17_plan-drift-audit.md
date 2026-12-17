# 计划漂移终态审计（P2-W）实施计划

> 2026-12-17 · 第五轮对标（round5）批次 D · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标「任务规划缺口 · P1 计划漂移终态审计」：

- `plan_freeze.canonical_plan_digest` 已在首次派发冻结
  `plan_json["approved_plan"]`（digest/tasks/frozen_at），但只写不比对；
- 运行中 LLM 动态调整计划（update_pending_task / cancel_pending_task /
  add_task_to_plan）导致当前计划相对已批准基线漂移时，终态无审计事件；
- 未完成计划（全部计划任务已派发但仍有非 done 任务）或计划漂移时，缺少
  对 conductor 的一次非递归对账提示（minimax/openclaw plan_completion_check）。

目标：

1. `plan_freeze` 增漂移计算：`build_plan_drift(approved, current_tasks,
   current_revision)` / `detect_plan_drift(plan_json)`，输出
   approved/current digest + revision + added/removed/changed task ids；
2. 终态审计：`_finalize_orch_run` 收尾时对比 approved digest，漂移则发布
   canonical `plan.drift` 事件（新增 `RunEventType.PLAN_DRIFT`；payload 含
   digest/revision/diff 列表 + terminal_status），并记 warning 日志；
3. 一次非递归对账提示：`ChatDispatcher.dispatch()` 收尾在计划漂移或
   （全部计划任务已派发且仍有非 done 任务）时，向聚合结果追加一段
   `[计划对账]` 提示（`_plan_reconciled` 每 run 至多一次，不递归、不额外
   发工具调用）；`_freeze_approved_plan` 缓存 approved 快照/digest 供内存比对；
4. 可观测：`GET /orch/runs/{run_id}` 的 `OrchRunDetail` 增可选 `plan_drift`
   字段（由 `detect_plan_drift(run.plan_json)` 计算，无漂移为 null）；
5. 前端 canonical 事件面同步：`RunEventType` 增 `'plan.drift'`、
   `orchEventStream` 白名单、`EventTimeline` 中文标签「计划漂移」。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/orchestration/plan_freeze.py` | `build_plan_drift` / `detect_plan_drift`（digest + per-task 差异） |
| `backend/domain/orch_events.py` | `RunEventType.PLAN_DRIFT = "plan.drift"` |
| `backend/api/chat_stream_support.py` | `_publish_plan_drift_event`（EventHub 发布，fail-open）；`_finalize_orch_run` 收尾调用 |
| `backend/orchestration/chat_dispatcher.py` | 缓存 `_approved_plan_snapshot` + `_plan_reconciled`；dispatch 收尾追加 `[计划对账]` 提示（每 run 至多一次） |
| `backend/api/orch_routes.py` | `OrchRunDetail.plan_drift` 可选字段 + `_run_detail` 计算 |
| `src/shared/api/orchEvents.ts` / `orchEventStream.ts` / `EventTimeline.tsx` | `plan.drift` 类型/白名单/标签 |
| 测试 | 新 `backend/tests/unit/test_plan_drift_audit.py`（build/detect、finalize emit、dispatcher 对账一次、run detail）；既有 `test_plan_freeze.py` / `test_orch_rerun_failed.py` / `test_orch_board_api.py` 回归；前端相关 vitest |
| 文档 | `docs/technical/230-plan-drift-audit.md`（win7 顺延）+ README 行 + 本计划 |

## 实施步骤

- [x] 步骤 1：`plan_freeze` 漂移计算与单测（TDD）
- [x] 步骤 2：`RunEventType.PLAN_DRIFT` + `_finalize_orch_run` 事件发布 + dispatcher 对账提示 + 单测
- [x] 步骤 3：`OrchRunDetail.plan_drift` + 前端事件面同步 + 测试
- [x] 步骤 4：ruff / py38 扫描 / 架构棘轮（实测基线）/ pytest 定向回归
- [ ] 步骤 5：文档章节 + README + PR main → cherry-pick win7 → 双合并 →
      计划删除 PR → worktree/分支清理 → 记忆更新

## 风险评估与依赖

- 漂移计算与事件发布全部 fail-open：审计是观测增强，绝不阻塞 run 收尾/派发。
- `_persist_plan` 保留 `approved_plan` 字段，修订快照不重复存冻结全量；
  `detect_plan_drift` 对无 `approved_plan` / 畸形 JSON / 空计划返回 None。
- 对账提示每 run 至多一次（`_plan_reconciled`），不递归不改变任务语义。
- 基线：`chat_dispatcher.py` / `orch_routes.py` 按 checker 实测值更新；
  win7 章节号按合并时最新顺延。
