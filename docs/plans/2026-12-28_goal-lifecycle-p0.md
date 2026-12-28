# 目标（闲时目标）生命周期 P0：正确性修补 + 提案/确认/验收闭环

- **日期**：2026-12-28
- **分支**：`feat/goal-lifecycle-p0`（worktree `.worktrees/feat-goal-lifecycle-p0`）
- **范围**：`backend/`（Goal 域）+ `src/features/autonomous-goals/` + `electron/`（通知深链）
- **匹配场景**：用户先与 AI 多轮对话明确目标/约束/计划 → 通过「闲时目标」在空闲时无人值守完成 → 最后直接验收。当前 Goal 只覆盖「执行」一段，本批次补齐「立项 → 确认 → 执行 → 验收」四段式闭环并修掉无人值守模式下最致命的正确性漏洞。

---

## 1. 背景与目标

1. **P0-a 正确性修补**（无人值守模式的硬伤）：
   - A1 续跑路径绕过执行条件复核（`run_single_round` 不调 `_conditions_allow_continuation`）。
   - A2 暂停/取消跨实例失效（`_loop_tasks` 是实例属性，API 每次请求 new `GoalService`）；时间窗等待分支漏检 PAUSED/COMPLETED/FAILED；暂停不能中止在途轮。
   - A3 无检查点目标永不完成（`heuristic_complete` 0/0 → False；UI 创建不传/不生成检查点）。
   - A4 WAITING 悬空（`enter_wait` 后无人唤醒：调度器只扫 PENDING）。
   - A5 无 `session_id` 时 token 预算恒为 0（`session_usage_since(None)` 不记账）。
   - A6 `goal_progress` 通知分桶错位（落进 background_tasks 桶）。
   - A7 契约级：`PUT status` 直写绕过生命周期；列表 `total` 被 limit=50 截断；报告丢 `rounds` 且时长为墙钟口径；wait/continue/disarm/generate-checkpoints 缺幂等回执；generate-checkpoints 静默覆盖；任务中心 resume 对 disarmed/usage_limited 必 400；续跑驱动遇 `deferred` 直接 disarm；时间窗等待丢原因；质量门禁无 cwd；条件/时间窗非法值 500 或把目标置 FAILED；`timezone` 死字段且两端默认不一致；非 fresh 模式 prompt 不含检查点清单。
2. **P0-b 四段式闭环**：
   - B1 **契约五字段**（outcome/verification/constraints/boundaries/stop_when，对标 hermes Completion Contract）落库并进 Planner/verifier prompt。
   - B2 **对话侧 `goal_draft` 提案工具**：输出结构化提案（契约/检查点/门禁/预算/时窗/验收模式），落 `goal_proposals`；前端提案卡（tool renderer）确认立项；默认绑定当前会话。
   - B3 **UI 创建两步化**：`POST /goals/proposals/preview` 生成实施计划预览（Planner 只读分解）+ 归一化告警，确认后创建（含检查点、契约、`require_acceptance`）。
   - B4 **`AWAITING_ACCEPTANCE` 状态**：完成判定满足时不直接 COMPLETED，写确定性交付摘要 → 待验收 → `accept`（→COMPLETED）/ `reject(feedback)`（→PENDING，反馈注入下一轮）；`require_acceptance=false` 保留原自动完成行为。
   - B5 **通知深链**：goal 通知带 `goal_id`，Electron 点击 → `sage:event:goal-notify-click` → 渲染进程跳 `/goals/{id}`。
   - B6 **approved digest** 落库（契约+检查点+门禁+描述+预算+时窗的 sha256；P1 计划漂移护栏的基线）。

**不做**（明确出界）：偏好学习/长期记忆沉淀、事件触发条件（P2）、外部证据验收契约（P2）、LLM wrap-up 收尾回合（P1，本批次用确定性摘要）、handoff 强化（P1）。

---

## 2. 技术方案

### 2.1 数据层（迁移 v56）

`backend/data/migrations/v56_goal_lifecycle.py`（幂等：PRAGMA table_info 判列）：

- `autonomous_goals` 新列：
  - `contract TEXT`（JSON 五字段）
  - `require_acceptance INTEGER DEFAULT 0`
  - `delivery_summary TEXT`
  - `acceptance_feedback TEXT`
  - `approved_digest TEXT`
- 新表 `goal_proposals`：`id TEXT PK, session_id TEXT, payload TEXT, status TEXT('pending'|'confirmed'|'dismissed'), created_goal_id TEXT, created_at TEXT, updated_at TEXT`
- 领域：`GoalStatus.AWAITING_ACCEPTANCE = "awaiting_acceptance"`；`GoalReasonCode.OUT_OF_WINDOW = "out-of-window"`；`GoalContract` dataclass；`Goal` 新字段 + `to_dict/from_dict`；`goal_approved_digest(goal)` 纯函数。
- 仓储：`create/update/update_cas/_row_to_goal` 接新列；新增 `count(status)`；`transition_to_awaiting_acceptance(goal_id, delivery_summary)`（`WHERE status IN ('running','pending','paused')` 原子迁移）。提案 CRUD 放 `backend/data/goal_proposal_repository.py`。

### 2.2 服务层（goal_service.py 等）

- A1：`run_single_round` 在时间窗检查后调 `_conditions_allow_continuation`；不满足 → 置 PENDING + `condition-unmet` + 返回 `"deferred"`。
- A2：`_loop_tasks` 提升为模块级；时间窗等待分支 break 集补 PAUSED/COMPLETED/FAILED；等待时写 `status_reason={"code":"out-of-window",...}`。
- A3：`_review_completion`：无检查点时跳过启发式直接问 verifier（仅 `source=="llm" and is_complete` 算完成）。
- A4：新增 `GoalService.resolve_met_waits()`；调度 tick 每次调用（在 `_restore_usage_limited` 后）。
- A5：`execute_round` 用 `usage_session_id = goal.session_id or f"goal-{goal.id}"` 归因 subagent 与 `session_usage_since`。
- A3-prompt：`_round_request_text` 非 fresh 模式追加「待达成检查点」清单 + 契约块 + 验收驳回反馈块。
- B4：`_execute_loop` / `run_single_round` 完成分支：`require_acceptance` 为真 → `transition_to_awaiting_acceptance` + 交付摘要 + 通知（不置完成）；新增 `accept_goal` / `reject_goal(feedback)`。
- B1：`_contract_text(goal)` 拼进 Planner 请求与 `build_verifier_prompt`；`_fresh_context_text` 带契约。
- 续跑驱动：`deferred` 保持 armed 轮询（不 disarm）；`AWAITING_ACCEPTANCE` 加入不可执行状态集。
- `get_execution_report`：`duration_hours` 改 active-seconds 口径；router 模型补 `rounds`。

### 2.3 API 层（autonomous_goals_router.py）

- 校验：`ExecutionConditionPayload.type` 用 `Literal` + 按类型的 params 校验（idle 分钟 / time_window HH:MM+holidays / resource 0-100 阈值）；`TimeWindowPayload` HH:MM/holidays/时区校验（`local`|`UTC`|IANA），默认改 `local`；`QualityGatePayload` 增 `cwd`；`UpdateGoalIn` 移除 `status` 直写；`CreateGoalIn` 增 `checkpoints`/`contract`/`require_acceptance`。
- 新端点（定义在 `/{goal_id}` 之前）：`POST /goals/proposals/preview`（Planner 只读分解 + 可选生成检查点 + 归一化告警）、`GET /goals/proposals/{id}`、`POST /goals/proposals/{id}/confirm`、`POST /goals/proposals/{id}/dismiss`。
- 新端点：`POST /goals/{goal_id}/accept`、`POST /goals/{goal_id}/reject`（带 `feedback`）。
- 幂等回执补齐：wait / resolve-wait / continue / disarm / generate-checkpoints / accept / reject。
- `generate-checkpoints` 增 `overwrite: bool = False`：已有检查点且未声明覆盖 → 409。
- 列表 `total` 用 `repo.count(status)`。
- `condition_evaluator`：单条件评估异常按未满足（False）处理；timezone 落地（`TimeWindowManager` 按 `time_window.timezone` 计算 now）。
- 门禁 cwd：`normalize_quality_gates` 保留 `cwd`；`run_quality_gates` 用 `gate.cwd or cwd`；`_evaluate_quality_gates` 默认传目标会话工作区绑定（`get_workspace_binding`）。
- 通知：`push_goal_notification` 支持 `awaiting_acceptance`（标题「⏳ 闲时目标待验收」）；`scheduled_router` 把 `goal_progress` 归入 goal 桶 + named_kinds。

### 2.4 工具层

- `backend/tools/goal_tool.py`：`GoalDraftTool`（`goal_draft`，WRITE_LOCAL，coordinator-only）——参数 name/description/contract/checkpoints/quality_gates/budget/time_window/trigger_mode/execution_conditions/fresh_context/require_acceptance；校验并归一 → 落 `goal_proposals`（session 绑定当前会话，跨会话显式传参拒绝）→ 返回 `proposal_id` + 摘要 + display 信封。
- `tool_names.py` 增 `GOAL_TOOLS = ("goal_draft",)` 并进 primary 白名单（子代理不纳入）；`tool_bundles.py` 增 `goal` bundle（eager）。

### 2.5 前端 / Electron

- `types.ts`：状态加 `awaiting_acceptance`；`GoalContract`/新字段；`ExecutionReport.rounds`；`CreateGoalInput` 扩展。
- `goalApi.ts`：`acceptGoal/rejectGoal/previewGoalProposal/confirmGoalProposal/dismissGoalProposal/getGoalProposal`。
- `CreateGoalModal`：两步化（表单 → 预览确认：实施计划/检查点/门禁告警/验收模式）；新字段 `max_tokens`/`stop_on_failure`/`fresh_context`/`require_acceptance`（默认勾选）/契约四字段（折叠区）/`resource` 条件。
- `GoalDetailPage`：待验收面板（交付摘要 + 通过/驳回带反馈）；契约/条件/门禁/`delivery_summary`/`acceptance_feedback` 展示；「生成检查点」按钮（覆盖确认）；`awaiting_acceptance` 状态徽标。
- `GoalListPage`：筛选加「待验收」。
- `GoalProposalRenderer`（tool renderer，注册 `goal_draft`）：解析结果 → 提案卡 + [确认立项]/[忽略]。
- 任务中心：`unifiedTaskModel` 映射 `awaiting_acceptance`；`useTaskCenterActions.resume` 对 disarmed/usage_limited 改调 `resumeGoal`。
- Electron：`PendingNotificationItem.goal_id`；`showPendingNotification` 对带 `goal_id` 的条目绑定点击 → `sage:event:goal-notify-click`；渲染进程监听并导航 `/goals/{id}`。

### 2.6 测试

- 后端：新增/更新 `backend/tests/unit/test_goal_lifecycle.py`、`test_goal_condition_hardening.py`、`test_goal_verifier.py`、`test_condition_evaluator.py`、`test_autonomous_goals_routes.py`、`test_goal_continuation_driver.py`、`test_goal_wait.py`、`test_goal_phase2_*.py`、`test_scheduler*` 相关断言（timezone 默认、PUT status、generate-checkpoints 覆盖、total、report）。
- 前端：`src/features/autonomous-goals/__tests__/`、tool renderer 注册表测试、`unifiedTaskModel` 测试。

---

## 3. 实施步骤

- [x] 步骤 1：迁移 v56 + domain（状态/原因码/GoalContract/新字段/approved_digest）
- [x] 步骤 2：GoalRepository 接新列 + count + transition_to_awaiting_acceptance + 提案仓储
- [x] 步骤 3：GoalService P0-a 正确性修复（A1–A5、prompt 注入、条件复核）
- [x] 步骤 4：GoalService P0-b（契约注入/verifier prompt/验收状态机/accept/reject/交付摘要）
- [x] 步骤 5：router 校验加固 + 新端点 + 幂等回执 + 报告 + total
- [x] 步骤 6：condition_evaluator / time_window_manager / goal_gates cwd / 通知分桶
- [x] 步骤 7：goal_draft 工具 + tool_names/bundles/profile 接线
- [x] 步骤 8：前端 types/goalApi/CreateGoalModal 两步化/GoalDetailPage/GoalListPage
- [x] 步骤 9：GoalProposalRenderer + 任务中心映射修复 + Electron 通知深链
- [x] 步骤 10：后端测试补齐 + 全量相关 pytest 通过 + ruff
- [x] 步骤 11：前端相关 vitest + tsc 通过
- [x] 步骤 12：提交 + push + PR

---

## 4. 风险评估与依赖

- **兼容性**：`UpdateGoalIn.status` 移除是破坏性 API 变更（仅测试代码在用，使用控制端点替代）；`require_acceptance` 默认 False 保持存量行为；`timezone` API 默认由 `Asia/Shanghai` 改为 `local`（与 domain 对齐）。
- **迁移编号**：main 当前最新 v55 → 本批次 v56；win7 分支计数独立，另行适配。
- **测试基线**：先跑 `backend/tests/unit/test_autonomous_goals*.py`、`test_goal_*.py`、`test_condition_evaluator*`、`test_scheduler*`、`test_tool_bundles_parity.py`、`test_tool_groups.py`、`src/features/autonomous-goals/__tests__` 等确认起点与收口。
