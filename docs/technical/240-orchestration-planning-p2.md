# 任务规划 P2：模板验收标准贯通 + todo 依赖/阻塞 + fork 一致性 + 可选完成 verifier

> 2026-12-18 · 第五轮对标（round5）「任务规划」维度最后一批 P2 长尾。
> 对标 hermes kanban / pi branch 重建（todo blocked/depends_on + 分叉一致性）、
> ZCode tool-less verifier / `backend.services.goal_verifier` 模式（完成度闸门，默认关）。

## 1. 背景

round5 任务规划缺口里剩下三条 P2：① 计划模板与 LLM 拆解的「完成定义（验收标准）」
此前只拼进任务 description 文本，task-level reviewer / 计划级 reviewer 拿不到
结构化验收标准作为核对清单；② todo 清单没有依赖/阻塞语义，会话回退（RewindDialog
走 `session_fork`）与删除/清理归档会话时 `session_todos` 行不同步；③ 单 agent
run 收尾（无工具调用、即将 DONE）前没有可选的独立完成度审计。

## 2. 实现

### 2.1 模板 / LLM 验收标准（acceptance）贯通

- **`backend/orchestration/plan_templates/__init__.py`**：`build_template_raw_tasks`
  在模板步骤有 `acceptance` 时保留结构化 `acceptance` 字段（`description` 仍含
  「完成定义（验收标准）：…」文本供展示）。
- **`backend/orchestration/planner.py`**：`sanitize_llm_plan_tasks` 接受可选
  `acceptance` 字符串 → `parameters["acceptance"]`；各入口共用
  `normalize_plan_acceptance` 归一口径（非字符串 / 空白 → None；strip + 截断
  `MAX_ACCEPTANCE_CHARS=500`）。模板与 LLM 拆解共用同一清洗纪律。
- **`backend/api/legacy_routes.py`**：plan_items 透传 `acceptance`，override 与
  拆解两条路径都经 `normalize_plan_acceptance` 归一。
- **`backend/api/orch_routes.py`**：`rerun_failed` 重建 `plan_override` 条目时
  保留 `acceptance`（重试失败任务 / 自动续跑不丢验收标准）；`plan_items` 端点与
  修订通道往返 `acceptance`（`PlanItem.acceptance`、两个 prompt 输出 schema 与
  「未提及任务原样保留 acceptance」要求、`raw_items` 从
  `parameters["acceptance"]` 提取）；前端 `TaskPlanItem`
  （`chatAndEventTypes.ts` / `llmStream.ts`）补可选 `acceptance?: string`。
- **`backend/orchestration/chat_dispatcher.py`**：
  - `ChatTaskState.acceptance_criteria`（默认 `None`）；派发时从
    `_plan_by_id[task_id]["acceptance"]` strip 后写入；
  - 任务包 `parameters["acceptance_criteria"]`（`_run_subagent_impl`）；
  - 计划级 reviewer：`build_template_acceptance_block(states)` 生成
    `## 模板验收标准` 区块（逐任务 `- [tid] criteria`，单条 ≤300 字；无任何条目
    返回空串 → 既有 `build_acceptance_block` 输出逐字不变），追加在
    `acceptance_block` 之后传入 `_run_review`。
- **`backend/orchestration/executor.py`**：TDD 复核调用 `task_reviewer` 前用
  `callable_accepts_kwarg` 探测签名——`task.parameters["acceptance_criteria"]`
  存在且 callable 显式接受该 kwarg（或 `**kwargs`）才传，兼容旧窄签名 reviewer。
- **`backend/orchestration/task_review.py`**：
  `build_task_review_prompt(..., acceptance_criteria=None)` 非空时追加
  `### 验收标准` 节，并把 Spec compliance 维度改为「实现是否覆盖任务目标与
  「验收标准」里的全部要求」；空/缺省输出逐字不变。`callable_accepts_kwarg`
  也定义于此（从 executor 外提）。
- **800 行棘轮外提**：`_is_dispatchable_agent` 移入
  `backend/orchestration/dispatchable_agent.py::is_dispatchable_agent`（planner
  以别名导入，行为不变）。

### 2.2 todo depends_on / 阻塞标注 + fork / 删除一致性

- **工具 schema**（`backend/tools/todo_tool.py`）：`todos[].depends_on?: string[]`
  —— 按其它条目的 `content` 引用；`validate_todos` 校验可选字符串数组、≤
  `MAX_TODO_DEPENDS_ON=10` 项、每项非空且 ≤`MAX_TODO_DEP_REF_CHARS=200` 字，
  并拒绝 trim 后重复的 `content`（依赖按 content 引用，content 必须唯一）。
- **`unmet_dependencies(item, todos)`**：按 content 匹配其它条目状态，缺失或非
  `completed` 视为未满足；忽略自指与空串；去重保序。
- **阻塞标注**：`render_checklist` 与 `todo_context._blocked_suffix`（尾部注入块
  `build_todo_block` / 收尾闸门提醒 `build_todo_gate_reminder` 共用）对未完成
  （pending / in_progress）且有未满足依赖的条目追加
  `（被阻塞：等待「a、b、c」…完成）`（最多展示 3 个，超出在引号后加 `…`）；
  completed 条目不加。
- **前端**：`TodoItem.depends_on?: string[]`（`chatAndEventTypes.ts`）；
  `TodoListSection.tsx` 的 `unmetDependencies` 与后端同口径（content 先 trim、
  重复 content 取首次出现状态）计算未满足依赖，渲染 `todo-blocked-<i>` 徽章
  （`阻塞：等待 …`，`text-warning text-ui-2xs`，title 列全量依赖）。
- **`backend/data/session_repo.py`**：
  - `delete(session_id)` 同事务先 `DELETE FROM session_todos WHERE session_id = ?`；
  - `purge_archived()` 同事务清理归档会话对应的 `session_todos` 行；
  - `fork_session()` 同事务 `INSERT INTO session_todos (session_id, todos_json,
    updated_at) SELECT ?, todos_json, ? FROM session_todos WHERE session_id = 源`
    —— RewindDialog 的对话回滚/分叉继承任务板快照，源会话不受影响，源后续变更
    不影响已分叉快照。

### 2.3 可选 tool-less 完成 verifier（默认关）

- **`backend/chat/completion_verifier.py`（新）**：
  - 开关：`SAGE_COMPLETION_VERIFIER`（默认关；`1/true/yes/on` 开启）。
  - `latest_user_goal` / `latest_assistant_answer`（跳过带 `tool_calls` 的中间轮）
    / `summarize_tool_usage`（工具名×次数 + 最近 3 条 tool 结果节选）—— 从 run
    消息序列提取，输出均有界（目标 600 / 答复 2000 / 摘要 800 字）。
  - `build_completion_verifier_prompt(goal, answer, tool_summary)`：只给 verifier
    目标 + 工具摘要 + 最终答复；规则区分执行/产出类与问答类目标；证据不足给
    0.6 以下置信；输出 JSON
    `{"is_complete", "confidence", "reasoning", "next_step"}`。
  - `parse_completion_verdict`：宽容解析（代码围栏 / `JSONDecoder.raw_decode`
    从首个 `{` 提取对象，容忍尾部说明文本与花括号）；严格布尔（`"false"` 字符串
    不再被当 True，非法值视为解析失败）；`confidence` 归一 [0,1]，非有限值
    （NaN/Inf）回落中性 0.5；解析失败返回 None（fail-open）。
  - `CompletionVerdict.vetoes()`：`not is_complete and confidence >= 0.6`
    （`COMPLETION_VERIFIER_CONFIDENCE_THRESHOLD`）。
  - `verify_completion(..., complete=None)`：默认走
    `complete_utility(prompt, task_type="classification")`（可注入 complete 供
    测试）；任何异常返回 None。
  - `build_completion_verifier_reminder(messages, complete=None)`：开关关 / 无
    user 目标 → None；高置信否决 → `build_completion_nudge`（含置信度、理由、
    建议下一步与「无法完成请说明原因与已尝试步骤」）。
- **`backend/core/legacy/agent.py`**：`run_loop` 收尾路径（todo 闸门、验证闸门
  之后）：`_completion_verifier_nudged` 每 run 至多一次；命中则 append system
  提醒并 `continue`；异常放行；默认关零行为变化。

## 3. 测试与门禁

- 后端新增/扩展：`backend/tests/unit/chat/test_completion_verifier.py`（开关 /
  消息解析 / prompt / 解析（含字符串布尔 / NaN / 尾随花括号）/ veto / fail-open /
  提醒）、`backend/tests/unit/test_orch_planning_p2.py`（acceptance 贯通 /
  task_review prompt / 签名探测（含 positional-only）/ `invoke_task_reviewer` /
  `normalize_plan_acceptance` / session_repo delete·purge·fork）、
  `backend/tests/unit/test_todo_tool.py`（depends_on 校验、重复 content 拒绝与阻塞
  渲染）、`backend/tests/unit/chat/test_todo_context.py`（阻塞标注）、
  `backend/tests/unit/test_acceptance_review.py`（`build_template_acceptance_block`）、
  `backend/tests/integration/test_tdd_gate_loop.py`（reviewer 收到
  `acceptance_criteria` + 旧窄签名兼容）、
  `backend/tests/unit/test_agent_run_loop.py`（verifier 闸门默认关 / 命中一次 /
  异常放行）、`backend/tests/api/test_session_fork_api.py`（fork 继承 todo 快照）、
  `backend/tests/api/test_orch_plan_items.py`（plan_items acceptance 往返 +
  prompt 要求）、`backend/tests/unit/test_orch_rerun_failed.py`（rerun_failed 保留
  acceptance）。
- 前端：`src/widgets/chat/__tests__/TodoListSection.test.tsx`（阻塞徽章 / 已满足
  依赖与完成项不标 / 超 3 项截断 / trim 与重复 content 首次出现与后端同口径）。
- 门禁：ruff、`scripts/check_py38_compat.py`、`scripts/architecture-check.mjs`
  （`architecture-baseline.json` 仅更新本次增长的既有条目：legacy_routes 3757 /
  orch_routes 850 / agent 5245 / chat_dispatcher 3756 / test_agent_run_loop 1750 /
  chatAndEventTypes 1294）、prettier / eslint / tsc / vitest / font-scale。

## 4. 相关章节

- 计划模板库与拆解：`docs/technical/` 中 M10 Plan 模板库章节。
- todo 生命周期与完成闸门（P2-K）、编辑感知验证证据账本（P2-V）、会话分叉
  （M4）与 RewindDialog。
- 自主目标完成判定 Verifier（TEC M2 `goal_verifier`）——本模块复用其 tool-less /
  高置信否决 / fail-open 模式。
