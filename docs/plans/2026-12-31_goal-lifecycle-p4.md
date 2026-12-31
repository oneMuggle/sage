# 闲时目标生命周期 P4 计划（G23–G26）

## 背景与目标

输入 = `docs/technical/266-goal-lifecycle-p3.md` §4 遗留清单四条（P0–P3 已全量收官）：

1. 事件条件仅 file/task 两种；condition watcher 的推送式触发（免轮询）未做，仍依赖调度器 5 分钟 tick 评估。
2. 收件箱为只读聚合，无「一键处理」动作（accept / resume / dismiss 动作仍走既有端点）；前端未接入 inbox 视图。
3. 对账报告仅内存态（进程重启后首次恢复写入），不做持久化与历史查询；`orphaned_rounds` 结算不改目标状态。
4. 证据 `cmd` 在宿主 shell 执行，无沙箱与白名单；secret 注入面由既有 session 权限模型覆盖。

P4 目标（G23–G26）把四条遗留逐条收口，遵循既有约束：**无新迁移**（全部复用既有列 / JSON 字段 / 用户目录 JSON 文件）、py38 兼容（release/win7 cherry-pick 零适配或最小适配）、fail-closed 确定性优先、所有新增能力默认不破坏既有行为。

## 涉及的文件与模块

| 文件 | 改动 |
|---|---|
| `backend/services/goal_inbox.py` | G23：`_inbox_item` 增 `actions` 字段（按桶确定性推导） |
| `backend/services/task_recovery.py` | G24：对账报告持久化（`sage_home()/goal_recovery_reports.json`，保留最近 10 条）+ `get_recovery_history()` |
| `backend/api/autonomous_goals_router.py` | G24：`GET /goals/recovery/history`（注册在 `/{goal_id}` 之前） |
| `backend/services/goal_condition_watcher.py`（新） | G25：事件条件即时触发 watcher（FILE stat 快照 diff + TASK 成功通知 → 提前触发调度 tick） |
| `backend/services/scheduler.py` | G25：`_record_run` 成功路径调用 `notify_task_succeeded(task.id)`（fail-open） |
| `backend/main.py` | G25：自主目标调度器注册块内启动 watcher |
| `backend/services/goal_evidence.py` | G26：cmd 白名单（`SAGE_GOAL_EVIDENCE_CMD_ALLOWLIST`）+ 子进程环境脱敏（剥离 `SAGE_LOCAL_AUTH_TOKEN`） |
| `src/entities/autonomous-goals/types.ts` | G23：`GoalInboxItem` / `GoalInboxResponse` / `GoalInboxAction` 等类型 |
| `src/entities/autonomous-goals/goalApi.ts` | G23：`getGoalInbox()` |
| `src/entities/autonomous-goals/goalStore.ts` | G23：inbox 状态 + `loadInbox()` + `inboxAct()` |
| `src/features/autonomous-goals/GoalListPage.tsx` | G23：「列表 / 收件箱」视图切换 + 四桶渲染 + 动作按钮（驳回内联反馈输入，不用 window.prompt） |
| `backend/tests/unit/test_goal_lifecycle_p4.py`（新） | G23–G25 单测 |
| `backend/tests/unit/test_goal_evidence.py` | G26 白名单 / 环境脱敏测试 |
| `backend/tests/api/test_autonomous_goals_routes.py` | `TestGoalsP4Routes`：收件箱 actions + recovery history 路由 |
| `src/features/autonomous-goals/__tests__/GoalListPage.inbox.test.tsx`（新） | G23 前端测试 |

architecture 基线需棘轮更新：`backend/main.py`（2389→+N）与 `backend/api/autonomous_goals_router.py`（1741→+N）；`scheduler.py` 只加 1–2 行（微调，按实际）。`goal_service.py` 不动。

## 技术方案

### G23 收件箱一键处理（actions 字段 + 前端收件箱视图）

**后端**（`goal_inbox.py`）：`_inbox_item(goal, needs_action, actions)` 增 `actions: List[str]`，`_actions_for(goal)` 确定性映射（动作 id 与既有端点一一对应，前端按钮直接调既有端点）：

| 桶 | 状态 | actions |
|---|---|---|
| awaiting_acceptance | AWAITING_ACCEPTANCE | `["accept", "reject"]` |
| needs_attention | BLOCKED / USAGE_LIMITED | `["resume", "cancel"]` |
| needs_attention | FAILED | `[]`（终态不可逆，无可执行动作） |
| recovered | PAUSED + restart | `["resume", "cancel"]` |
| recent_completed | COMPLETED | `[]` |

resume = `POST /{id}/resume`；accept/reject = `POST /{id}/accept` / `POST /{id}/reject`（reject 需 feedback）；cancel = `POST /{id}/cancel`。

**前端**：
- `types.ts`：`GoalInboxAction = 'accept' | 'reject' | 'resume' | 'cancel'`；`GoalInboxItem`（goal_id / name / status / reason_code / reason_detail / summary / updated_at / completed_at / needs_action / actions）；`GoalInboxCounts`；`GoalInboxResponse`（generated_at / counts / awaiting_acceptance / needs_attention / recovered / recent_completed / recovery）。
- `goalApi.ts`：`getGoalInbox(recentDays = 7, limit = 20)` → `GET /goals/inbox?...`。
- `goalStore.ts`：状态 `inbox: GoalInboxResponse | null`、`inboxLoading`、`loadInbox(recentDays?)`；动作 `inboxAct(goalId, action, feedback?)` 派发到既有 api（acceptGoal / rejectGoal / resumeGoal / cancelGoal）后刷新 inbox，成功 toast，失败置 error + toast。
- `GoalListPage.tsx`：页头下方「列表 / 收件箱」双视图切换（默认列表，行为不变）。收件箱视图四桶分区（待验收 / 需注意 / 已恢复 / 最近完成），桶头带 counts，条目显示 name / 状态 / reason_detail / summary，按 `actions` 渲染按钮（验收通过 / 驳回 / 恢复 / 取消）；点「驳回」展开内联 feedback 输入框 + 确认。空桶不渲染区块。

### G24 对账报告持久化 + 历史查询

`task_recovery.py`：
- `RECOVERY_HISTORY_MAX = 10`；`_default_history_path()` = `sage_home() / "goal_recovery_reports.json"`（`SAGE_HOME` 覆盖链沿用 `backend/utils/sage_home.py`）。
- `_load_history(path)` / `_write_history(history, path)`：读失败→[]；写用 tmp 文件 + `os.replace` 原子替换；全部 fail-open（IO 错误只告警）。
- `persist_last_recovery_report(path=None)`：把 `_last_recovery_report` 按 `recovered_at` upsert 进历史（重复 persist 同一报告=替换，不追加），截断到最近 MAX 条，写盘。`recover_interrupted_goals()` 与 `recover_orphaned_goal_rounds()` 结束处各调用一次（try/except fail-open）。
- `get_recovery_history(path=None, limit=20)`：深拷贝返回按 `recovered_at` 倒序列表。

`autonomous_goals_router.py`：`GET /goals/recovery/history?limit=1-50`（与 `/inbox` 同处，注册在 `/{goal_id}` 之前）→ `{"items": [...], "count": n}`。

### G25 事件条件即时触发（GoalConditionWatcher）

新 `backend/services/goal_condition_watcher.py`：

- `GoalConditionWatcher(scheduler, poll_interval=15.0, list_pending=None, stat_probe=None)`：
  - `watch_once()`：取 PENDING 且 `trigger_mode=conditional` 的目标 → 收集 FILE 条件 path → `stat_probe(path)` 快照 `{path: (exists, mtime)}` → 与上一快照 diff（出现 / 消失 / mtime 变化）→ 有变化即 `_trigger("file", path)`。首轮只建快照不触发。
  - `notify_task_succeeded(task_id)`：若存在带该 task_id 的 TASK 条件的 PENDING conditional 目标 → `_trigger("task", task_id)`。
  - `_trigger(source, key)`：调度器 tick 自带单飞（`_check_inflight`），这里 `asyncio.create_task(scheduler.run_scheduler_tick())` 即可；仅当存在 PENDING conditional 目标时才触发（无目标不打扰）。
  - `run()`：`while True: await watch_once(); await asyncio.sleep(poll_interval)`。
- 模块级：`start_condition_watcher(scheduler, loop=None)`（环境变量 `SAGE_GOAL_CONDITION_WATCHER=0` 可禁用；默认启）/ `stop_condition_watcher()` / `notify_task_succeeded(task_id)`（fail-open 全局入口）。
- 接线：`main.py` 自主目标调度器注册块内 `start_condition_watcher(autonomous_scheduler, loop=main_loop)`；`scheduler.py::_record_run` 两处成功写回（manual 与常规）后 `notify_task_succeeded(task.id)`（try/except fail-open）。

语义保证：watcher 只做「事件发生 → 提前 tick」，权威判定仍由 `ConditionEvaluator` 在 tick 中执行（AND 语义 / 异常视为未满足不变）；tick 间隔不变（5 分钟兜底），事件触发只是把延迟从 ≤5 分钟降到 ≤poll_interval。

### G26 证据 cmd 白名单 + 环境脱敏

`goal_evidence.py`：
- `EVIDENCE_CMD_ALLOWLIST_ENV = "SAGE_GOAL_EVIDENCE_CMD_ALLOWLIST"`（逗号分隔命令前缀，如 `pytest,npm test`）。
- 白名单未配置 / 空 → 不限制（向后兼容）；已配置 → 命令必须命中某前缀（`cmd == entry` 或 `cmd.startswith(entry + " ")`），否则**不启动子进程**直接返回 `passed=False, detail="命令不在白名单内（SAGE_GOAL_EVIDENCE_CMD_ALLOWLIST）"`（fail-closed）。
- 子进程环境脱敏：`_sanitized_env()` = `os.environ` 副本剥离 `SAGE_LOCAL_AUTH_TOKEN`（本地授权 token 绝不透传给证据命令），`create_subprocess_shell(..., env=_sanitized_env())`。

## 实施步骤

- [x] 步骤 1：后端 G23 —— `goal_inbox.py` actions 字段 + 单测
- [x] 步骤 2：后端 G24 —— 持久化 + 历史查询 + router 端点 + 单测/路由测
- [x] 步骤 3：后端 G25 —— watcher 服务 + scheduler/main 接线 + 单测
- [x] 步骤 4：后端 G26 —— 白名单 + 环境脱敏 + 单测
- [x] 步骤 5：前端 G23 —— types/goalApi/goalStore/GoalListPage 收件箱视图 + 测试
- [x] 步骤 6：全量测试 + 门禁（ruff 0.4.4 / architecture-check 棘轮 / py38 hazard scan）
- [ ] 步骤 7：PR（main）→ CI 绿 → squash-merge → win7 cherry-pick 同步 PR → 归档 §267+ → memory

## 风险评估与依赖

- **架构棘轮**：`main.py` / `autonomous_goals_router.py` / `scheduler.py` 行数增长 → 按协议只更新各文件自己的基线条目（win7 冲突保 win7 实值）。
- **py38**：新文件全部 `from __future__ import annotations` + `# ruff: noqa: UP006, UP007, UP035`；`asyncio.create_task` / `os.replace` / pathlib 均 py38 安全；用 `sage-backend-py38` 环境跑 py38 疑似扫描与关键测试。
- **持久化文件**：`~/.sage/goal_recovery_reports.json` 仅本进程写；原子替换容错；损坏时按空历史处理（fail-open）。
- **watcher 稳定性**：poll 只做 `list_goals(PENDING)`（索引查询）+ stat，成本低；无 PENDING conditional 目标时不 stat；任何异常吞掉不拖垮事件循环；`SAGE_GOAL_CONDITION_WATCHER=0` 可整体禁用。
- **白名单兼容**：默认未配置 = 不限制，不破坏既有目标；配置后 fail-closed 是收紧方向（安全）。
- **前端**：GoalListPage 增视图切换不改默认行为；驳回反馈用内联输入（Electron 无 `window.prompt`）。
