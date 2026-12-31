# 268 — 目标（闲时目标）生命周期 P4：收件箱动作矩阵 / 恢复历史持久化 / 事件条件即时触发 / 证据命令白名单

> 前置：P3（§266，main `93bbc8b4c` / win7 `6564d36c5`）。P4 对应 §266 §4 遗留清单四条：收件箱动作与前端视图、恢复对账持久化与历史查询、condition watcher 推送式触发、证据 cmd 白名单与环境脱敏。
> 交付：PR #4108（squash `f806ec81a`）；win7 同步 #4113（cherry-pick，squash `7cbd9409d`）。**无新迁移**（全部复用既有列 / JSON 字段 / 用户目录 JSON 文件）。

## 1. 背景

P0–P3 已把闲时目标的正确性、预算护栏、事件条件、外部证据与结果收件箱补齐，§266 §4 遗留四条为最后缺口：

- 收件箱为只读聚合，条目没有「下一步可做什么」的机器可读声明（accept / resume / cancel 仍要用户回列表自己找）；前端也未接入 inbox 视图
- 对账报告仅内存态（`_last_recovery_report`），进程重启即丢，无历史可查
- 事件条件（FILE / TASK）只能等调度器 5 分钟 tick 评估，缺推送式即时触发
- 证据 `cmd` 在宿主 shell 直接执行，无白名单；子进程环境不脱敏（`SAGE_LOCAL_AUTH_TOKEN` 会随环境透传）

## 2. 改动

### 2.1 G23 收件箱一键处理（`goal_inbox.py` / 前端收件箱视图）

- backend：`_inbox_item` 增 `actions: List[str]`（`_actions_for(goal)` 确定性映射，与既有端点一一对应）：
  - `AWAITING_ACCEPTANCE` → `["accept", "reject"]`（`POST /{id}/accept` / `POST /{id}/reject`，reject 带 feedback）
  - `BLOCKED` / `USAGE_LIMITED` / `PAUSED`（recovered）→ `["resume", "cancel"]`
  - `FAILED` / `COMPLETED` 等终态 → `[]`（不可逆，无可执行动作）
- frontend：
  - `types.ts`：`GoalInboxAction` / `GoalInboxItem`（含 actions）/ `GoalInboxCounts` / `GoalInboxResponse`
  - `goalApi.ts`：`getGoalInbox(recentDays=7, limit=20)` → `GET /goals/inbox`
  - `goalStore.ts`：`inbox` / `inboxLoading` 状态 + `loadInbox()` + `inboxAct(goalId, action, feedback?)`（派发既有 accept/reject/resume/cancel api 后刷新 inbox；成功 toast / 失败置 error + toast）
  - `GoalListPage.tsx`：「列表 / 收件箱」双视图切换（默认列表，行为不变）；收件箱四桶分区（待验收 / 需注意 / 已恢复 / 最近完成）带 counts，按 `actions` 渲染按钮，「驳回」展开内联 feedback 输入框（不走 window.prompt），空桶不渲染

### 2.2 G24 对账报告持久化 + 历史查询（`task_recovery.py` / `autonomous_goals_router.py`）

- `RECOVERY_HISTORY_MAX = 10`；`_default_history_path()` = `sage_home() / "goal_recovery_reports.json"`（`SAGE_HOME` 覆盖链沿用）
- `persist_last_recovery_report(path=None)`：把 `_last_recovery_report` 按 `recovered_at` upsert 进历史（重复 persist 同一报告=替换不追加），截断到最近 10 条；tmp 文件 + `os.replace` 原子替换；读写全部 fail-open。`recover_interrupted_goals` / `recover_orphaned_goal_rounds` 结束处各调用一次
- `get_recovery_history(path=None, limit=20)`：深拷贝按 `recovered_at` 倒序返回
- 路由 `GET /api/v1/goals/recovery/history?limit=1-50` → `{"items": [...], "count": n}`（与 `/inbox` 同处，注册在 `/{goal_id}` 之前）

### 2.3 G25 事件条件即时触发（`goal_condition_watcher.py`（新） / `scheduler.py` / `main.py`）

- `GoalConditionWatcher(scheduler, poll_interval=15.0)`（可注入 `list_pending` / `stat_probe` 桩）：
  - `watch_once()`：取 PENDING 且 `trigger_mode=conditional` 的目标 → 收集 FILE 条件 path → `stat` 快照（存在性 + mtime）→ 与上一快照 diff（出现 / 消失 / mtime 变化）即 `_trigger("file", path)`；**首轮只建快照不触发**（避免把启动前旧状态误判为事件）
  - `notify_task_succeeded(task_id)`：存在带该 task_id 的 TASK 条件的 PENDING conditional 目标 → `_trigger("task", task_id)`
  - `_trigger`：仅当存在 PENDING conditional 目标时 `asyncio.create_task(scheduler.run_scheduler_tick())`（tick 自带单飞）
  - 语义保证：watcher 只做「事件发生 → 提前 tick」，权威判定仍由 `ConditionEvaluator` 在 tick 中执行（AND 语义不变）；5 分钟 cron tick 仍是兜底，触发把延迟从 ≤5 分钟降到 ≤poll_interval；所有异常 fail-open
- 模块级 `start_condition_watcher(scheduler)`（幂等；`SAGE_GOAL_CONDITION_WATCHER=0` 可整体禁用，默认启）/ `notify_task_succeeded(task_id)` 全局入口
- 接线：`main.py` 自主目标调度器注册块内启动 watcher；`scheduler.py::_record_run` 成功写回后调 `notify_task_succeeded(task.id)`（fail-open）

### 2.4 G26 证据 cmd 白名单 + 环境脱敏（`goal_evidence.py`）

- `SAGE_GOAL_EVIDENCE_CMD_ALLOWLIST`（逗号分隔命令前缀）：未配置 / 空 → 不限制（向后兼容）；已配置 → 命令须命中某前缀（`cmd == entry` 或 `cmd.startswith(entry + " ")`），否则不启动子进程直接 `passed=False` + detail 标注白名单（**fail-closed**）
- 子进程环境脱敏：`_sanitized_env()` 剥离 `SAGE_LOCAL_AUTH_TOKEN`，`create_subprocess_shell(..., env=_sanitized_env())`

## 3. 测试与门禁

- 新增 `backend/tests/unit/test_goal_lifecycle_p4.py`（17 例）：G23 actions 状态矩阵 + inbox 条目带 actions / G24 按 `recovered_at` upsert、截断 10 条、无报告静默、倒序 + limit、缺失/损坏 fail-open / G25 FILE 首轮只建基线、新增路径不误触发、无路径清基线、多路径触发有帽、过滤非 PENDING/非 conditional、list_pending 异常 fail-open、TASK 通知匹配、无运行 loop 返回 0、env 禁用、启动幂等与 stop
- `backend/tests/unit/test_goal_evidence.py` 追加（24 例全量）：G26 白名单解析 / 前缀匹配矩阵 / 未配置放行 / 未命中 fail-closed 不起子进程 / 前缀命中放行 / `_sanitized_env` 剥离 token / 子进程不继承 auth token
- `backend/tests/api/test_autonomous_goals_routes.py` 追加 `TestGoalsP4Routes`（3 例）：`/goals/inbox` 条目带 actions / `GET /goals/recovery/history` 结构 / 非法 limit 422
- 新增 `src/features/autonomous-goals/__tests__/GoalListPage.inbox.test.tsx`（4 例）：列表/收件箱视图切换、四桶渲染与计数、动作按钮派发、驳回内联 feedback
- 回归：ruff 0.4.4 干净；architecture-check 通过（main 基线棘轮：router 1741→1755、main.py 2389→2394、scheduler 2075→2089）
- CI：main #4108（stub-smoke 一次 Electron 启动基础设施 flake，`gh run rerun --failed` 后全绿）
- win7（py3.8 + pydantic 1.x）：cherry-pick 仅 `architecture-baseline.json` 冲突（保 win7 实值 + 更新 router 1795 / main 2732 / scheduler 2087）；py38 相关 51 passed（test_goal_lifecycle_p4 + test_goal_evidence）+ 30 passed（autonomous goals routes）；CI 全绿（#4113）
- 附注：win7 #4113 首轮 CI 红于 `test_occurrence_retention.py` 硬编码日期（与环境性修复 #4110 同源；win7 侧另由 #4114 移植），已在 #4113 内补齐动态时间戳

## 4. 遗留

- §266 §4 遗留清单四条至此全部收口（P0–P4 清零）
- G25 watcher 为 15s 轮询 FILE stat（非 OS 级 inotify 推送）；可调 `poll_interval` 或 `SAGE_GOAL_CONDITION_WATCHER=0` 整体关闭
- G26 白名单默认未配置 = 不限制（向后兼容）；需要收紧时须显式设置 `SAGE_GOAL_EVIDENCE_CMD_ALLOWLIST`
- G23 收件箱动作为单条操作（无批量）；reject feedback 为内联单输入框
