# 任务规划 P2：模板验收标准贯通 + todo 依赖/阻塞 + fork 一致性 + 可选完成 verifier

## 背景与目标

round5 对标「任务规划」维度的最后一批 P2 长尾（其余 P0/P1 与多数 P2 已在 P2-J~P2-Z、泳道、侦察稳健性、stall 分级等批次落地）：

1. **模板 acceptance 贯通 task_review**：计划模板（`plan_templates/*.json`）与 LLM 拆解早已产出「完成定义（验收标准）」文本，但只拼进了任务 description 文本，task-level reviewer / 计划级 reviewer 拿不到结构化验收标准作为核对清单。
2. **todo blocked / depends_on + rewind 一致性**：对标 hermes kanban / pi branch 重建。todo 条目支持可选 `depends_on`（按 content 引用），未满足依赖的未完成条目在工具输出 / 注入块 / 前端任务板显式标注「被阻塞」；会话回退（`RewindDialog` 走 `session_fork`）时新分叉会话继承源会话 todo 清单；删除会话 / 清理归档会话时同事务清理 `session_todos` 行。
3. **单 agent 可选 tool-less 完成 verifier（默认关）**：复用 `goal_verifier` 模式，在单 agent run 收尾（无工具调用、即将 DONE）时可选调用 tool-less utility LLM 判定「用户目标是否真的达成」；未达成且置信度 ≥0.6 时注入一次 system 提醒继续（不硬阻断，每 run 至多一次，任何异常 fail-open）。开关 `SAGE_COMPLETION_VERIFIER=1`，默认关闭。

## 涉及文件与模块

后端：

- `backend/orchestration/plan_templates/__init__.py`：`build_template_raw_tasks` 保留结构化 `acceptance`。
- `backend/orchestration/planner.py`：`sanitize_llm_plan_tasks` 将 `acceptance` 写入 `parameters["acceptance"]`（≤500 字）。
- `backend/api/legacy_routes.py`：plan_items（override 与拆解路径）透传 `acceptance`。
- `backend/orchestration/chat_dispatcher.py`：`ChatTaskState.acceptance_criteria`；`build_template_acceptance_block` 注入计划级 reviewer 验收区块；任务包 `parameters["acceptance_criteria"]`。
- `backend/orchestration/executor.py`：`_callable_accepts_kwarg` 签名探测，把 `acceptance_criteria` 传给接受该 kwarg 的 `task_reviewer`（兼容旧窄签名）。
- `backend/orchestration/task_review.py`：`build_task_review_prompt(acceptance_criteria=...)` 追加「验收标准」节并调整 Spec compliance 维度文案。
- `backend/tools/todo_tool.py`：`depends_on` 校验 + `unmet_dependencies` + checklist 阻塞标注 + schema。
- `backend/chat/todo_context.py`：尾部注入块与收尾闸门提醒带阻塞标注。
- `backend/data/session_repo.py`：`delete` / `delete_archived` 清理 `session_todos`；`fork_session` 复制源会话 todo 快照。
- `backend/chat/completion_verifier.py`（新）与 `backend/core/legacy/agent.py`（run_loop 收尾闸门接线）。

前端：

- `src/shared/api/types/chatAndEventTypes.ts`：`TodoItem.depends_on`。
- `src/widgets/chat/progress/TodoListSection.tsx`：阻塞徽章 `todo-blocked-<i>`。

测试：

- `backend/tests/unit/chat/test_completion_verifier.py`（新）
- `backend/tests/unit/test_todo_tool.py`、`backend/tests/unit/chat/test_todo_context.py`
- `backend/tests/api/test_session_fork_api.py` / `backend/tests/unit/test_session_repo.py`
- `backend/tests/unit/test_task_review.py`、`backend/tests/unit/test_plan_templates.py`
- `backend/tests/unit/test_acceptance_review.py`（`build_template_acceptance_block`）
- `backend/tests/integration/test_tdd_gate_loop.py`（已有两条用例）
- `src/widgets/chat/__tests__/TodoListSection.test.tsx`

文档：

- `docs/technical/240-orchestration-planning-p2.md`（main/win7）+ `docs/technical/README.md` 行 240。

## 技术方案

### 1. 模板 acceptance 贯通

- `build_template_raw_tasks`：模板步骤有 `acceptance` 时在原始任务 dict 上保留 `acceptance` 字段（`description` 仍含「完成定义」文本供展示）。
- `sanitize_llm_plan_tasks`：接受可选 `acceptance` 字符串 → `parameters["acceptance"]`（strip + 截断 `MAX_ACCEPTANCE_CHARS=500`）。模板与 LLM 拆解共用清洗。
- `legacy_routes` 构建 plan_items 时透传 `acceptance`（override 可选 / 拆解从 `t.parameters["acceptance"]`）。
- `chat_dispatcher` 从 `_plan_by_id[task_id]["acceptance"]` 得到 `ChatTaskState.acceptance_criteria`：
  - 计划级 reviewer：`build_template_acceptance_block(states)` 追加到 `acceptance_block` 末尾（无条目返回空串，旧行为逐字不变）；
  - 任务级：任务包 `parameters["acceptance_criteria"]` → `LaneExecutor` 通过签名探测决定是否把 `acceptance_criteria` kwarg 传给 `task_reviewer`；`build_task_review_prompt` 有 criteria 时追加「验收标准」节并把 Spec compliance 维度改为同时核对验收标准。

### 2. todo depends_on / 阻塞 / fork 一致性

- `validate_todos`：`depends_on` 可选；须为字符串数组、≤10 项、每项非空且 ≤200 字。
- `unmet_dependencies(item, todos)`：按 content 匹配其它条目状态，缺失/未完成即未满足；忽略自指与空串；去重保序。
- `render_checklist` / `todo_context._render_items`：未完成条目有未满足依赖时追加 `（被阻塞：等待「a、b、c…」完成）`（最多展示 3 个，超出加 `…`）。
- `TodoListSection`：未完成且有未满足依赖时渲染 `todo-blocked-<i>` 徽章（`text-warning text-ui-2xs`）。
- `session_repo`：
  - `delete(session_id)` 同事务 `DELETE FROM session_todos WHERE session_id = ?`；
  - `delete_archived` 同事务清理归档会话对应的 `session_todos`；
  - `fork_session` 同事务 `INSERT INTO session_todos ... SELECT ... FROM session_todos WHERE session_id = 源`，新分叉继承 todo 快照、源不受影响。

### 3. 可选 tool-less 完成 verifier

新模块 `backend/chat/completion_verifier.py`（不依赖执行路径，纯函数 + 可注入 complete）：

- 开关：`SAGE_COMPLETION_VERIFIER`（默认关，`1/true/yes/on` 开启）。
- `CompletionVerdict(is_complete, confidence, reasoning, next_step, source)`；`vetoes()` = `not is_complete and confidence >= 0.6`。
- `latest_user_goal(messages)` / `latest_assistant_answer(messages)` / `summarize_tool_usage(messages)`：从 run 消息序列提取目标、最终答复、工具调用摘要（截断有界）。
- `build_completion_verifier_prompt(goal, answer, tool_summary)`：只给 verifier 目标 + 工具摘要 + 最终答复；规则区分动作类/问答类目标；弱证据给低置信；输出 JSON。
- `parse_completion_verdict(raw)`：宽容 JSON 解析（围栏/嵌入对象），解析失败返回 None（fail-open）。
- `verify_completion(goal, answer, tool_summary, complete=None)`：默认走 `complete_utility(prompt, task_type="classification")`；任何异常返回 None。
- `build_completion_verifier_reminder(messages, complete=None)`：开关关 → None；调 verifier；`vetoes()` 时返回 system 提醒文本。
- `agent.py` `run_loop` 收尾路径（todo 闸门、验证闸门之后）：每 run 至多一次，命中则注入 system 提醒并 `continue`；异常放行；默认关零行为变化。

## 实施步骤

- [x] 步骤 1：模板 acceptance 贯通（plan_templates / planner / legacy_routes / chat_dispatcher / executor / task_review）
- [x] 步骤 2：todo depends_on / 阻塞标注（todo_tool / todo_context / 前端 TodoListSection）
- [x] 步骤 3：session_repo delete/delete_archived/fork 的 session_todos 一致性
- [x] 步骤 4：completion_verifier 模块 + agent.py 接线
- [x] 步骤 5：补全单测 / 集成测试（后端 + 前端）
- [x] 步骤 6：门禁（ruff / py38 / architecture-check / tsc / eslint / prettier / vitest）+ 独立 code review
- [ ] 步骤 7：技术文档 §240（main / win7）+ PR 合并 + 清理 + 记忆

## 风险评估与依赖

- 默认关的 completion verifier 对既有 run_loop 行为零影响（env 未开启直接返回 None）；开启后也只注入一次提醒、绝不硬阻断；LLM 调用失败/解析失败 fail-open。
- `legacy_routes` / `chat_dispatcher` / `executor` / `agent.py` / `session_repo` 为架构基线大文件，新增行需同步更新 `architecture-baseline.json` 对应分支计数。
- `build_task_review_prompt` 新增可选参数，旧调用（不传 criteria）输出逐字不变。
- win7 cherry-pick：`legacy_routes.py`、`chat_dispatcher.py` 行号冲突需人工解；`session_repo.py` / `todo_tool.py` 应可干净套用；基线数值按 win7 实际测量。
- 编号协调：main 最新 §238（网关 M2）、win7 最新 §238（pending interaction），本批占用 §240；已向 sage-dd / sage-b2 发编号通知。
