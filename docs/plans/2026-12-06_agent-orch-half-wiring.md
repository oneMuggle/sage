# 智能体编排半接线收口（第一批）方案

> 日期：2026-12-06
> 分支：`feat/agent-orch-half-wiring`
> 基线：`main` @ `c0d479dc7`
> 来源：2026-12-06 四维增量调研（`/home/fz/project/agent` 8 项目源码级对标）第一批建议

## 1. 背景与目标

上一轮（B1–B8 / C1–C7 / D1–D2+A1–A2）已把编排骨架补齐。本轮源码核对的
主要发现是**半接线**——通道已存在、消费端已就绪，但生产端或 UI 端点缺失：

1. `LaneRegistry.update_heartbeat` 无生产调用方 → `HeartbeatMonitor` 虽已装配，
   `last_ping_at` 只在 `mark_running` 时初始化一次，运行超过 5 分钟的 lane 会被
   误判 STALLED；
2. `task.waiting_input` 事件在 `snapshot_store`、`laneBoardStore`、`EventTimeline`
   均有消费/展示，但后端无生产者（子代理提问只发聊天镜像）；
3. 计划修订历史端点（`GET /runs/{run_id}/plan/revisions` + Electron IPC +
   `orchRunClient.getPlanRevisions`）全链路已就绪，但**无 UI 调用**，用户只能看到
   「计划已调整 rev N」徽章，看不到改了什么；
4. `run.plan.updated` 仅在 `laneBoardStore` 投影，`runControlStore` 不消费，
   同一事件的投影逻辑无单一来源。

本批目标：**只做收口，不新增大型功能**，把上述四条接线闭合，消除误判与可见性缺口。

## 2. 范围

| 项目 | 文件 |
|---|---|
| M1 心跳生产端接线 | `backend/orchestration/heartbeat.py`、`backend/orchestration/subagent_runner.py`、`backend/orchestration/lane_recovery.py`（注释）、新增/扩展测试 |
| M2 `task.waiting_input` 生产端 + 恢复事件 | `backend/orchestration/subagent_events.py`、`backend/tests/unit/test_subagent_events.py` |
| M3 计划修订历史面板 + 统一投影 | 新增 `src/entities/orchestration/planRevisionProjection.ts`、`planRevisionDiff.ts`、`src/widgets/orchestration/PlanRevisionPanel.tsx`；改 `laneBoardStore.ts`、`runControlStore.ts`、`LaneDetailDrawer.tsx`；zh/en i18n；新增测试 |

**明确不做**（留待后续批次）：

- 工具卡三档可见性 / tool family 证据摘要 / 失败态归一（第二批「调用展示」重构，
  需触碰 `Message.tsx` 架构棘轮基线，单独分支）；
- 通知闩锁、依赖门 fail-closed、job stalled 合流（由在途 PR #3539 / #3544 /
  #3545 负责，避免平行工作）；
- 语义图侦察、plan 模式工具隔离、答案级引用接地（第二/三批）；
- win7 同步（合并后另开 `feat/agent-orch-half-wiring-win7`，按惯例 cherry-pick）。

## 3. 技术方案

### M1 心跳生产端接线

- `heartbeat.py` 新增 `LaneHeartbeatPinger`：
  - `start()` 立即 ping 一次，然后每 `interval_s`（默认 60s，`stalled_after`
    300s 的五分之一）调用 `lane_registry.update_heartbeat(lane_id)`；
  - `stop()` 取消后台任务并 `suppress(CancelledError)`；
  - 循环内吞掉一切异常（lane 已删除 / 测试桩无 registry 方法），观测不杀死执行；
  - 与 `HeartbeatMonitor` 同模块，便于复用与单测。
- `subagent_runner.run_lane_with_retry`：每次重试尝试外层套
  `pinger.start() ... finally: await pinger.stop()`——覆盖正常执行、重试退避、
  失败/取消全部路径；`LaneExecutor` 不改（避免大块缩进 diff）。
- 心跳判定阈值不变；`lane_recovery.py:14` 的「心跳 bug 未修」陈旧注释同步更新。
- 测试：
  - fake registry 计数 ping 次数（短 interval）；
  - `update_heartbeat` 抛错不冒泡；
  - `run_lane_with_retry` 的 executor 带 fake `lane_registry`，断言执行后有 ping
    且 `running` 循环结束后任务已取消（无悬挂 task）。

### M2 `task.waiting_input` 生产端 + 恢复事件

- `SubagentEventSink._on_question`：发布 `TaskEventType.TASK_WAITING_INPUT`
  （`{"reason": "awaiting_user_answer"}`）到 canonical 通道；
- 新增内部标志 `_awaiting_input`：收到提问后下一个非提问事件（工具调用/结果等，
  含被降噪的 THINKING/CONTENT 流，证明子代理已恢复）先发布
  `task.started`（`{"resumed_from": "waiting_input"}`）再清标志——与审批
  `emit_approval_resolved` 的 `resumed_from: waiting_approval` 对称；
- 消费端零改动：`snapshot_store.py:171` 已处理 waiting 两态、`laneBoardStore`
  映射为 `blocked`、恢复的 `task.started` 映射回 `running`；
- 测试：fake publish 收集事件，断言提问后出现 waiting_input、恢复后出现
  `task.started(resumed_from=waiting_input)` 且不重复发布。

### M3 计划修订历史面板 + `run.plan.updated` 统一投影

- 新增 `planRevisionProjection.ts`：`projectRunPlanUpdated(event)` 返回
  `{ runId, info: PlanRevisionInfo } | null`（revision/action/updatedAt），
  `PlanRevisionInfo` 类型迁入此模块并由 `laneBoardStore` 再导出保持兼容；
- `laneBoardStore.applyCanonicalEvent` 改用该投影函数（行为不变，
  `laneBoardStore.canonical.test.ts` 继续通过）；
- `runControlStore`：
  - 新增 `planRevisionsByRun: Record<string, PlanRevisionInfo>` 状态；
  - `applyEvent` 中 `run.plan.updated` 用同一投影函数写入；
  - `resetAll` 清空该字段；
  - 补充单测。
- 新增 `planRevisionDiff.ts`：纯函数 `diffPlanRevisions(prev, next)` →
  `{ added, removed, changed }`，变更判定覆盖 `goal` / `agent_id` /
  `depends_on`；plan 解析失败（后端原样返回字符串）时返回空 diff 并带标记；
- 新增 `PlanRevisionPanel.tsx`（props: `runId?: string`）：
  - `runId` 为空 → 整段隐藏；
  - 打开时懒加载 `orchRunClient.getPlanRevisions(runId)`；
  - 状态：loading / error（可重试）/ 空态（「尚无修订记录」）/ 列表；
  - 每条修订展示 revision 号、reason、时间；`<details>` 展开显示与上一版的
    任务增/删/改 diff（新增 `data-testid="plan-revision-diff"`）；
  - 加载失败只降级本段落，不影响 Drawer 其余内容（遵循现有降级铁律）；
- `LaneDetailDrawer` 在「任务依赖关系」之后插入 `<PlanRevisionPanel runId={lane.run_id} />`；
- i18n：`orchestration.planRevision.*` 新增到 zh/en `workspaceAndTools.ts`
  （标题/空态/错误/重试/新增/删除/修改）；
- 测试：diff 纯函数覆盖增删改与非法输入；Panel 覆盖 loading/空/列表/展开/
  错误重试（mock client）；Drawer 既有测试不回归。

## 4. 实施步骤

- [x] M1 心跳 pinger + 接线 + 测试
- [x] M2 waiting_input 生产端 + 恢复事件 + 测试
- [x] M3 投影统一 + diff 面板 + i18n + 测试
- [x] M4 本地验证：后端定向 pytest、前端定向 vitest、`tsc`/lint、架构棘轮
- [x] M5 提交 + push + PR + CI 绿 + code review

**M5 结果**：PR #3553（`feat/agent-orch-half-wiring`）；CI 全绿
（All Checks pass：Backend 13m51s / Frontend 22m52s / Electron build ×2 /
smoke ×3 / 架构门禁 / 依赖审计），等待用户合并。合并后执行 win7 同步
（`feat/agent-orch-half-wiring-win7`，基于 `origin/release/win7`，py38 验证）。

**M4 验证记录**：后端 60 + 261 passed（心跳/子代理事件/快照/编排目录/chat_dispatcher）；
前端 98 passed（orchestration 全目录）；`tsc --noEmit` 通过；ruff 0 违规；
py38 兼容 0 违规；架构棘轮通过；ESLint 0 error（仅既有 drawer useMemo warning）。

**M5 前 code review（code-reviewer agent）**：APPROVE（0 CRITICAL / 0 HIGH / 3 MEDIUM）。
已处理：①首版修订改为「初始快照」中性展示（rev1 未必是初始计划）；
②pinger 测试改为轮询断言 + 新增异常路径用例（验证 finally 取消 pinger）；
③`runControlStore.planRevisionsByRun` 注明当前无 UI 消费者；修正文档测试路径笔误。
未处理（LOW，可后续跟进）：同步 SQLite 写可换 `run_in_executor`；
resume 复用 `task.started` 会前移 snapshot `started_at`；`toLocaleString()` 未随应用语言。

## 5. 风险评估

| 风险 | 应对 |
|---|---|
| pinger 任务在测试/事件循环退出时悬挂 | `try/finally` + `suppress(CancelledError)`；短 interval 测试显式 stop |
| `runControlStore` 新字段遗漏 reset 导致测试串扰 | `resetAll` 同步清理 + 单测覆盖 |
| 架构棘轮（文件行数基线） | 新增独立组件/工具文件，`LaneDetailDrawer` 只加一行渲染 |
| i18n zh/en 键不一致 | 两侧同 PR 添加，测试环境默认语言覆盖 |
| win7 py38 兼容 | 不引入 3.9+ 语法（无 `removeprefix`、无 `X | None` 写法） |

## 6. 依赖

- 无新后端迁移、无新 IPC 通道（`npm run ipc:manifest` 不需要重跑）；
- 计划修订写库链路（`_persist_plan` → `record_plan_revision`）已在 B7/A1 落地，
  本批只消费。
