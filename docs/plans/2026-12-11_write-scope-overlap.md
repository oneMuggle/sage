# 并行任务写范围重叠警告（P1-5）

> 2026-12-11 · 第三轮四维对标 P1 批次收尾（第 5 批）
> 对标：deepseek-harness `TeamTaskBoard.writeScopes` + `projectTaskView`
> 的路径前缀重叠告警 —— **仅告警，不做硬锁**。

## 背景与目标

编排计划里同一波次（wave）的任务是并行执行的，若两个并行任务声明了
互相重叠的写范围（同一文件/目录，或一个目录包含另一个），会产生隐蔽的
写冲突（互相覆盖、半成品中间态）。当前 sage 的计划项没有任何写范围
信息，planner 与调度器对此完全无感知。

目标：

1. planner 可选地为每个任务声明 `writes`（仓库相对路径/目录前缀），
   计划项全链路透传（task_plan / plan_json / update_plan / 修订通道）。
2. 纯函数按 wave 计算重叠（路径组件前缀包含，与 DSH `scopesOverlap`
   同语义），把 `write_overlap_with` 注解写回计划项。
3. 前端计划卡与聊天任务树显示「写范围重叠」徽章（title 列出对端任务）。
4. **绝不改变调度/执行行为** —— 不封锁、不报错、不自动加依赖。

## 技术方案

### 后端

- 新模块 `backend/orchestration/write_scope.py`（纯函数，无 IO）：
  - `normalize_write_scope(value)`：`\`→`/`、去前导 `./`、去尾部 `/`；
    拒绝空串、绝对路径、盘符、`.`/`..` 段 → 返回 None。
  - `normalize_write_scopes(values)`：逐项归一 + 去重（保序），上限 16。
  - `scopes_overlap(left, right)`：`left == right` 或一方以另一方 + `/`
    开头（组件级前缀包含，避免 `src/foo` 误吞 `src/foobar`）。
  - `detect_wave_overlaps(waves, scopes_by_id)`：波内两两比较，
    返回 `task_id -> [对端 task_id...]`（按 wave 顺序、去重）。
  - `annotate_plan_write_overlaps(plan_items)`：从计划项 `depends_on`
    构图分波（`build_waves`，成环 fail-open 返回空），把
    `write_overlap_with` 写回计划项（无重叠则移除该键）。
- `planner.py`：decomposition prompt 增加可选 `writes` 字段说明与示例；
  `sanitize_llm_plan_tasks` 解析 `raw["writes"]` → `parameters["writes"]`。
- `legacy_routes.py`：decompose 路径把 `t.parameters["writes"]` 带入
  plan_items；override 路径对 `it["writes"]` 重新归一；层级归一化后调
  `annotate_plan_write_overlaps(plan_items)`（fail-open），让计划卡在
  派发前即可见徽章。
- `orch_routes.py`：`/plan-items`（结构化 + 修订 prompt）说明 `writes`
  可选字段；响应 `PlanItem` 增 `writes`。
- `chat_dispatcher.py`：`dispatch()` 分波成功后，按 `_plan_by_id` **全量
  计划**重算波内重叠（与 legacy_routes 静态注解同源；覆盖运行中动态调整
  的计划），注解写回计划项并 `_persist_plan("write_overlap")` +
  `_publish_plan_updated(action="write_overlap")`；`_ensure_plan_loaded`
  用已落库注解播种快照，快照未变化不重复发布（fail-open）。

### 前端

- `TaskPlanItem`（`chatAndEventTypes.ts` / `llmStream.ts` 双处）增
  `writes?: string[]`、`write_overlap_with?: string[]`。
- `PlanCard.tsx`：行内「写范围重叠」徽章（仅当对端任务仍在计划中）。
- `TaskTreeSection.tsx`：任务树行内同款徽章（读 `board.plan` 注解）。

## 实施步骤

- [x] 步骤 1：`write_scope.py` 纯函数模块 + 单测
- [x] 步骤 2：planner prompt/sanitize + 单测
- [x] 步骤 3：legacy_routes / orch_routes 全链路透传 + 注解
- [x] 步骤 4：dispatcher 波内重算 + 事件发布
- [x] 步骤 5：前端类型 + PlanCard/TaskTreeSection 徽章 + 测试
- [x] 步骤 6：定向测试（pytest / vitest）+ ruff / tsc / py38 门禁
- [x] 步骤 7：评审代理 + 修复（APPROVE，0 C/H；3 MEDIUM + 3 LOW 已修）
- [ ] 步骤 8：main PR → CI → 合并；release/win7 cherry-pick 同步

## 风险评估与依赖

- **零执行影响**：注解只是计划项附加字段，调度语义不变（不做硬锁是
  刻意选择：planner 的 writes 可能不完整，硬锁会误伤）。
- **LLM 输出不可靠**：writes 为可选字段，非法路径逐项丢弃；缺省只是
  少一个告警，不影响计划执行。
- **陈旧注解**：用户在计划卡删任务后，其他任务的 `write_overlap_with`
  可能引用已删任务 —— 前端渲染时过滤不在计划内的对端；dispatcher 在
  派发时按当前批重算覆盖。
- 依赖：本轮 P1 已合并批次（plan_updated 事件 / 计划卡 / 任务树）。
