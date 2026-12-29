# 261 — 目标（闲时目标）生命周期 P0：正确性修补 + 提案/确认/验收闭环（v56）

> 来源：用户场景驱动 ——「先与 AI 多轮对话定案 → 立项确认 → 闲时无人值守执行 → 最后直接验收」。此前 Goal 只覆盖「执行」一段（对话定案 / 立项确认 / 最终验收三段缺失）。对标 deepseek-harness goal 子系统（reservation/admission、human attestation）、hermes Completion Contract + review 流（accept/request_changes）、dsh-Go one-use consent。
> 交付：PR #4087（squash `6cceb7967`）；win7 同步 #4091（cherry-pick + pydantic 1.x 适配，squash `dfbed218a`）；CI 修复 `0fb745b53` 随 squash 进入。

## 1. 背景

**P0-a：无人值守模式下的正确性漏洞**

- `run_single_round`（续跑驱动入口）不调 `_conditions_allow_continuation` → conditional 目标经续跑绕过 idle/resource 复核
- `_loop_tasks` 是 `GoalService` 实例属性，而路由每次请求 new 实例 → API 的 pause/block/cancel 找不到真循环 task（长轮无法中断）；时间窗等待分支睡醒只查 CANCELLED/BLOCKED/DISARMED，漏 PAUSED/COMPLETED/FAILED
- 无检查点目标永不完成：`heuristic_complete` 0/0 → False，且 UI 创建不传/不生成检查点
- WAITING 悬空：`enter_wait` 后无循环停泊时无人唤醒（调度器只扫 PENDING）
- 无 `session_id` 时 token 预算恒 0（`session_usage_since(None)` 不记账）→ `max_tokens` 永不触发
- `_execute_loop` 完成分支直接写终态、**不落最终轮**（rounds/checkpoints 最终态丢失）
- 契约级：`goal_progress` 通知落进 background 桶；报告丢 `rounds` 且时长为墙钟口径；列表 `total` 被 limit=50 截断；`PUT status` 直写绕过生命周期；`generate-checkpoints` 静默覆盖；wait/continue/disarm/generate-checkpoints 缺幂等回执；质量门禁无 cwd；续跑驱动遇 `deferred` 直接 disarm；条件/时间窗非法值 500 或把目标置 FAILED；`timezone` 死字段且 API/domain 默认不一致；非 fresh prompt 不含检查点清单

**P0-b：四段式闭环缺失**

- 对话中敲定的目标/约束/计划无法结构化带入目标定义（contract 缺失）
- 立项没有「先确认后执行」阶段（创建即 PENDING，Planner 计划事后才看得到）
- 完成是启发式+verifier 自动收口，没有「待验收 → 通过/驳回（带反馈）」环节
- 通知点击无深链（scheduled/off-peak/goal 均无）

## 2. 改动

### 2.1 数据层（迁移 v56 `goal_lifecycle`）

- `backend/data/migrations/v56_goal_lifecycle.py`（幂等 PRAGMA 判列）：`autonomous_goals` +5 列 —— `contract`（JSON 五字段）/ `require_acceptance`（0/1）/ `delivery_summary` / `acceptance_feedback` / `approved_digest`；新表 `goal_proposals(id, session_id, payload, status(pending|confirmed|dismissed), created_goal_id, created_at, updated_at)` + 状态/会话索引
- 领域 `backend/domain/autonomous_goals.py`（保持 domain 纯净，`json/hashlib` 不进 domain）：`GoalStatus.AWAITING_ACCEPTANCE`、`GoalReasonCode.OUT_OF_WINDOW`、`GoalContract`（outcome/verification/constraints/boundaries/stop_when，全空归一 None）、`Goal` 新字段 + `to_dict/from_dict`
- 指纹 `backend/services/goal_digest.py`（v56 起从 domain 移出）：`compute_approved_digest(goal)` = canonical JSON sha256 前 16 位，覆盖名称/描述/契约/检查点定义（不含 verified）/门禁/预算/时窗/触发模式/条件/fresh_context；`create_goal`/`update_goal` 刷新（P1 计划漂移护栏基线）
- 仓储 `backend/data/goal_repository.py`：create/update/update_cas/_row_to_goal 接新列；新增 `count(status)`（分页 total 用真实 COUNT）与 `transition_to_awaiting_acceptance(goal_id, delivery_summary)`（`WHERE status IN ('running','pending','paused') AND require_acceptance=1` 原子迁移）；提案 CRUD 独立 `backend/data/goal_proposal_repository.py`

### 2.2 服务层（`backend/services/goal_service.py` 等）

**P0-a 正确性**

- 续跑条件复核：`run_single_round` 在时间窗检查后调 `_conditions_allow_continuation`，不满足 → PENDING + `condition-unmet` 返回 `"deferred"`
- 循环句柄：模块级 `_LOOP_TASKS`（API 跨实例 pause/cancel 生效）；时间窗等待分支 break 集补 PAUSED/COMPLETED/FAILED/AWAITING + **revision 复核**（睡梦中被用户暂停不会再被重新 claim 翻回 RUNNING）；等待时写 `status_reason={"code":"out-of-window"}`；resume 时清 status_reason
- 无检查点完成：`_review_completion` 在 `checkpoint_report.total == 0` 时跳过启发式直接调 verifier（仅 `source=="llm" and is_complete` 算完成；拿不到判定保守不完成）；`build_verifier_prompt` 补「无检查点」判定规则
- WAITING 扫荡：`resolve_met_waits()`（屏障满足 → PENDING 清 wait_on），调度 tick 在 `_restore_usage_limited` 后调用（`autonomous_goal_scheduler._resolve_met_waits` fail-open 包装）
- token 归因：`execute_round` 用 `usage_session_id = goal.session_id or f"goal-{goal.id}"`（usage_events 无外键），subagent 与 `session_usage_since` 都用它
- 完成持久化：新增 `_complete_or_await_acceptance` —— 完成判定满足时先 CAS 持久化本轮（最终轮），再按 `require_acceptance` 分流；`_execute_loop` 与 `run_single_round` 共用
- 续跑驱动：`deferred` 不再 disarm —— 保持 armed 按 `deferred_poll_seconds`（默认 max(poll, 60s)）低频轮询；`AWAITING_ACCEPTANCE` 入不可执行状态集
- 通知：`push_goal_notification` 支持 `awaiting_acceptance`（标题「⏳ 闲时目标待验收」，正文取 `delivery_summary`）；`scheduled_router` 把 `goal_progress` 归 goal 桶 + `named_kinds`
- 报告：`get_execution_report` 的 `duration_hours` 改 active-seconds 口径（与预算一致，不再墙钟）；`ExecutionReportOut` 补 `rounds`

**P0-b 契约与验收状态机**

- prompt 注入（`_round_request_text`）：非 fresh 模式拼「描述 + `[完成契约]` 块 + `[检查点清单]`（仅未通过项，≤10 条，带验证命令/文件）」；非 fresh/fresh 都注入 `[验收驳回]` 反馈块（`acceptance_feedback`，消费后由结算清空）；fresh 的 `_fresh_context_text` 亦带契约块
- verifier prompt：`goal_verifier.build_verifier_prompt` 增「## 完成契约」段（五字段非空项）与无检查点规则
- 验收状态机：`_complete_or_await_acceptance`（`require_acceptance=true` → `transition_to_awaiting_acceptance` + `_build_delivery_summary`（纯证据汇编：完成度/检查点 ✓✗/质量门禁/复核意见/最后错误 + 子任务与 tokens）→ AWAITING_ACCEPTANCE + 通知；false → 原 COMPLETED 路径）；`accept_goal`（AWAITING → COMPLETED 终态 + 通知）；`reject_goal(feedback)`（AWAITING → PENDING，feedback ≤2000 注入下一轮、清 delivery_summary，空反馈拒绝）

**条件评估与时间窗**

- `condition_evaluator.evaluate`：单条件评估异常按「未满足」处理（此前冒泡到执行循环外层把目标置 FAILED）；`evaluate_with_details` 详情文本异常兜底
- `time_window_manager`：`_resolve_now` 按 `time_window.timezone`（local|UTC|IANA）解析当前时刻（此前恒 local_now，timezone 是死字段）；`should_execute_now` 移除恒真定价等级比较、时长预算改 `_active_hours`（已完成轮次耗时；此前用 started_at 墙钟，跨夜恢复被误拦）
- `goal_gates`：`normalize_quality_gates` 保留可选 `cwd`；`_run_one_gate` 用 `gate.get("cwd") or cwd`；`_evaluate_quality_gates` 默认 cwd = 目标会话工作区绑定（`get_workspace_binding`）；`run_quality_gates(goal, cwd=...)`

### 2.3 API 层（`backend/api/autonomous_goals_router.py`）

- **校验加固**：`ExecutionConditionPayload.type` 用 `Literal`（枚举）+ 按类型 params 校验（idle `min_idle_minutes` (0,1440]；time_window HH:MM/布尔/holidays YYYY-MM-DD；resource 三阈值 (0,100]）→ 422（此前非法值 500 或运行期 FAILED）；`TimeWindowPayload` HH:MM pattern + holidays 校验 + timezone 校验（local|UTC|IANA，默认改 `local` 与 domain 对齐）、`min_pricing_tier` 收紧 Literal；`QualityGatePayload.cwd`；`CreateGoalIn` 增 `checkpoints`/`contract`/`require_acceptance`；`UpdateGoalIn` **移除 `status` 直写**（生命周期走控制端点）
- **新模型**：`CheckpointIn`（id 自动生成、command 需 verification_command、file 需 file_path、weight 1..100）、`ContractPayload`（五字段 → `to_domain`）、`ProposalPreviewIn/Out`、`ProposalOut`、`ConfirmProposalOut`、`RejectGoalIn`
- **提案端点**（定义在 `/{goal_id}` 之前）：`POST /goals/proposals/preview`（纯只读：归一化门禁告警、检查点（可 AI 生成去重）、Planner 只读实施计划、时间窗内判定 + next_window_start；Plan 失败 fail-open 为告警）、`GET /goals/proposals/{id}`、`POST /goals/proposals/{id}/confirm`（幂等：重复确认返回首次目标；dismissed → 409）、`POST /goals/proposals/{id}/dismiss`
- **验收端点**：`POST /goals/{id}/accept`、`POST /goals/{id}/reject`（body {feedback}）
- **幂等回执补齐**：wait / resolve-wait / continue / disarm / generate-checkpoints / accept / reject 全部接 `X-Operation-Id`（`_execute_mutation`）
- `generate-checkpoints` 增 `overwrite: bool = False`（已有检查点且未覆盖 → 409，不静默丢弃已确认验收标准）
- 列表 `total` 用 `service.count_goals`（repo COUNT，旧测试桩退化列表长度）

### 2.4 工具层（`backend/tools/goal_tool.py`）

- `goal_draft`（`GoalDraftTool`，WRITE_LOCAL，coordinator-only）：参数 name/description/contract/checkpoints/quality_gates/budget/time_window/trigger_mode/execution_conditions/fresh_context/require_acceptance/session_id；**草稿不落目标** —— 校验并归一（`goal_proposal_service.build_proposal_payload`）→ 落 `goal_proposals` → 返回 `proposal_id` + 摘要 + `display` 信封；对话立项默认 `require_acceptance=true`
- 会话恒绑定当前 `ToolExecutionContext.session_id`（跨会话显式传参拒绝，不回显真会话 id）；**闲时轮禁递归**（`is_off_peak_turn` 拒绝）
- 治理接线：`tool_names.GOAL_TOOLS` + `ALL_BUILTIN_TOOL_NAMES`/`__all__`；`profiles.py` primary 白名单 `*GOAL_TOOLS`（子代理不纳入）；`tool_bundles` 新增 `goal` bundle（eager）；`permissions.TOOL_CAPABILITIES["goal_draft"] = WRITE`；`test_specialist_tool_packs_drift._INTENTIONALLY_UNPACKED` 显式排除（同 enqueue_off_peak）；黄金快照 parity 140 项 + bundle 41 + cli_harness 计数同步
- `backend/services/goal_proposal_service.py`：`build_proposal_payload` / `store_proposal` / `create_goal_from_proposal_payload`（创建 Goal 并把已批准计划落 `goal_plan_revisions` 基线）/ `confirm_proposal`（幂等；session_id 回退提案行绑定）/ `preview_plan_steps`（Planner 只读分解，失败返回 []）；上限 30 检查点 / 30 计划步

### 2.5 前端 / Electron

- `types.ts`：`GoalStatus` 加 `awaiting_acceptance`；`GoalContract`/`CheckpointInput`/`GoalProposalPayload`/`GoalProposal`/`ProposalPreviewInput/Response`/`ConfirmProposalResponse`；`Goal` 新字段；`ExecutionReport.rounds`；`QualityGate.cwd`
- `goalApi.ts`：`acceptGoal`/`rejectGoal`/`previewGoalProposal`/`getGoalProposal`/`confirmGoalProposal`/`dismissGoalProposal`；`generateCheckpoints(goalId, overwrite)`
- `CreateGoalModal`（两步化重写）：第一步表单新增 关联会话/最大 tokens/完成后人工验收（默认勾选）/失败即停止/每轮隔离上下文/完成契约折叠区（五输入）/resource 条件（CPU≤/内存≤）/`AI 生成检查点`；footer「下一步：预览确认」调 preview → 第二步展示 实施计划（有序列表）/验收检查点（可再点 AI 生成）/归一化门禁/告警/时间窗判定/验收模式 →「确认创建」带预确认检查点提交（`submittingRef` 防重入；回车同路径保持）
- `GoalDetailPage`：待验收面板（交付摘要 + 驳回反馈 textarea + 通过验收/驳回并继续执行）；驳回反馈条；契约/执行条件/质量门禁展示；检查点卡常驻 + 「AI 生成检查点 / AI 重新生成」按钮（覆盖走内联两步确认：「确认覆盖/取消」，禁用 `window.confirm`）；状态表加「待验收」
- `GoalLifecyclePanels.tsx`（新，拆自详情页守 800 行棘轮）：`GoalAcceptancePanel`/`GoalAcceptanceFeedbackBanner`/`GoalContractCard`/`GoalConditionsCard`/`GoalGatesCard`
- `GoalProposalRenderer.tsx`（新，tool renderer 注册 `goal_draft`）：解析结果结构化 JSON（兜底正则 `goalprop_[0-9a-f]{12}` + args）→ 提案卡（契约/检查点/门禁/验收模式）+「确认立项」（幂等，成功后出现「查看目标」跳 `/goals/{id}`）/「忽略」
- 任务中心：`GOAL_STATUS_MAP` 加 `awaiting_acceptance → awaiting_approval`、meta 带原始 `goalStatus`；`useTaskCenterActions.resume` 对 disarmed/usage_limited 改调 `resumeGoal`（此前 startGoal 必 400）
- 通知深链：`PendingNotificationItem.goal_id`；`orchNotifications.showPendingNotification` 对带 `goal_id` 条目绑定点击 → 聚焦窗口 + 发 `sage:event:goal-notify-click {goalId}`（`GOAL_NOTIFY_CLICK_EVENT`）；渲染进程 `onGoalNotifyClick` + `App.tsx` `GoalNotifyBridge` → `navigate('/goals/{id}')`
- 列表页筛选加「待验收」；GoalCard 状态标签/变体加「待验收」

### 2.6 win7 同步适配（PR #4091）

- cherry-pick 仅 `architecture-baseline.json` 冲突（两分支既有数值差异），取 win7 侧并适配后按实值更新（profiles 1338 / router 1677 / goal_service 2899）
- `autonomous_goals_router`：`field_validator` 改走 `backend.compat.win7.pydantic_compat` 垫片（v2 下 no-op）；两个 `model_validator(mode="after")` 改 `PYDANTIC_V2` 双分支（v1 走 `root_validator` dict 形态，与 `office_ai_review_routes` 同惯用法）；`Field(pattern=)` 由 compat Field shim 自动转 `regex`；时区 `zoneinfo` import 加 backports 兜底（py38 hazard scan 0）
- 迁移编号：win7 同为 v56（54/55 已在位）；pydantic 1.10 冒烟：非法条件/时间窗/时区/检查点均 ValidationError → 422

## 3. 测试与门禁

- 新增：`backend/tests/unit/test_goal_lifecycle_p0.py`（契约/指纹/验收状态机/交付摘要/prompt 注入/无检查点 verifier/等待扫荡/续跑条件复核/条件容错/时区/活跃时长/goal_draft 工具）+ `backend/tests/api/test_goal_lifecycle_p0_routes.py`（校验加固/PUT status 拒绝/覆盖保护/报告 rounds/total/accept-reject/提案 preview-confirm-dismiss）；前端 `GoalProposalRenderer.test.tsx`（parse + 确认立项）、`CreateGoalModal.create.test.tsx` 重写为两步化 9 例
- 更新：`test_goal_continuation_driver`（deferred 保持 armed 重试）、`test_autonomous_goals_routes.test_pause_goal`（经仓储造 running）、`test_tool_bundles_parity`（140/bundle 41/cli_harness 计数）、`test_schema_migrations`（v56）、`test_task_execution_core`（手写 DDL +5 列）、`test_hive_migration`（最新 56）、`unifiedTaskModel.test`（11 态映射）、`GoalListPage.test`（选项 12）、electron `orchNotifications.test`（goal_id 点击深链）
- 回归：main 后端相关 457 passed / 目标 vitest 314 passed / tsc / eslint / architecture-check；CI run 52261939466 全绿（含 1619 测试文件前端全量）
- win7（py3.8 + pydantic 1.10.13）：相关 pytest 386 passed、py38 危险扫描 0、CI run 52419491675 全绿（Backend py3.8 25m / Frontend 18m）
- 首轮 CI 暴露并修复：domain 纯净（digest 移 `services/goal_digest.py`）、TOOL_CAPABILITIES 登记、py38 zoneinfo、手写 DDL、原生 `confirm(` 守卫（GoalProposalRenderer 函数改名 + 详情页内联两步确认）

## 4. 遗留 / P1 后续

- 计划漂移护栏（approved digest 轮边界比对 + `plan.drift` 停止确认）
- verifier 证据窗口（近轮工具活动/后台作业/交付物摘要）、verifier 连续解析/传输失败分开熔断 + notMetStreak
- 轮内预算硬栅栏（每工具调用前查预算 + grace steer）、LLM wrap-up 收尾回合（本批次交付摘要为确定性汇编）
- 无进展两阶段（nudge/pause）、自动 WAIT 生成 + 活动续期、continuation rearm generation 不变量、失败 incident 归并、显式预算识别
- 事件触发条件（standing intents / condition watcher / source→trigger→agent）、外部证据验收契约、结果收件箱
