# 编排 Stall 分级（P2）：idle 450s / in-tool 1200s 停滞守护

> 2026-12-18 · 第五轮对标（round5）剩余 P2 建议 —— 「stall 分级」。
> 对标 hermes-agent `child_run.py`/`background.py`（idle 450s vs in-tool 1200s 双档
> 停滞阈值 + 活动时钟）+ ZCode `background-stall.ts`（退避提醒）+ gateway stall notify。

**Goal:** 为 sage 的 agent 执行补上**进度感知**的停滞分级守护：等待模型/迭代间 idle 阈值 450s、工具执行 in-tool 阈值 1200s；前台交互 run 命中即中止（abort），后台编排子代理命中发退避提醒（backoff），并发布 canonical `task.stalled` 事件 + run 级通知告警。

**Architecture:** 新纯逻辑模块 `stall_guard.py`（配置/活动追踪器/分级判定 + 前台事件映射 + 看门狗协程）；`SubagentEventSink` 喂 tracker 并在 dispatcher 子代理侧发 `task.stalled` 事件 + run 通知；`legacy_routes` 流式主循环事件喂 tracker + 看门狗超阈 `agent.interrupt()` 中止并把错误改写为 stall 文案；前端事件面/时间线展示。

## 背景与目标

- 现状：lane 心跳 pinger 每 60s 无条件 ping，心跳永不 stale，`lane.stalled` 对
  "活着但卡住"（模型无响应 / 阻塞工具）永远不触发；`subagent_task_timeout_s=900`
  是纯墙钟；主 chat run 只有 1800s 整轮墙钟 + 前端 180s 静默。无阶段感知的停滞分级。
- 对标（hermes-agent）：活动时钟（进度事件刷新）+ 双阈值 —— **idle 450s**（迭代间/等
  模型）vs **in-tool 1200s**（工具执行中）；前台/同步等待 stale → 中断子任务；
  后台异步 → stalling 状态 + 宽限 + 告警；gateway → 只通知提醒；ZCode 后台子代理
  stall 走**退避提醒**（不自动杀）。
- 目标（sage 适配）：
  1. **stall_guard.py**：`StallConfig.from_env()`（`SAGE_ORCH_STALL_GUARD` 开关默认开；
     `SAGE_ORCH_STALL_IDLE_S=450`、`SAGE_ORCH_STALL_IN_TOOL_S=1200`、
     `SAGE_ORCH_STALL_POLL_S=5`、`SAGE_ORCH_STALL_MAX_REMINDERS=3`、
     `SAGE_ORCH_STALL_BACKOFF=2.0`）；`StallTracker`（`touch` 活动刷新 / `set_state(in_tool, waiting)` /
     `poll(now)` 分级判定）；`StallVerdict`；`ForegroundStallWatch.on_event(evt)` 事件→状态映射；
     `watch_stall(...)` 看门狗协程。
  2. **后台（dispatcher 子代理）— 退避提醒**：`SubagentEventSink` 接 tracker
     （每事件 touch + 同步 in_tool/waiting；等待审批/提问期间时钟挂起）；dispatcher
     每子任务起看门狗，命中阈值发布 canonical `task.stalled`（payload: tier/quiet_s/
     threshold_s/ordinal/max_reminders/action="remind"/summary）+ run 级通知
     (`orch_run_stalled`)；同一停滞段按 backoff 递增提醒（ordinal 1..3：450/900/1800
     或 1200/2400/4800），不杀任务（既有 `subagent_task_timeout_s` 仍兜底）。
  3. **前台（交互式主 run `legacy_routes` 流式主循环）— abort**：消费 `agent.run_loop`
     事件喂 `ForegroundStallWatch`（acting→in_tool、observing→清；permission_request/
     ask_user_question→waiting；其事件 touch）；看门狗超阈 → 记录 verdict + `agent.interrupt()`；
     run 以 FAILED 收尾且错误改写为 `stall_timeout: ...`（仅当原错误为
     interrupted/空）。暂停态（`_pause_state.paused`）不计停滞。
  4. **run 告警**：新 outbox kind `orch_run_stalled`（`_STATUS_TITLES["stalled"]` 标题
     「⏳ 编排任务停滞」，electron 声音档 `normal`），payload 深链 run/task/session。
  5. **前端事件面**：`task.stalled` 加入 TS 事件枚举 + 流校验白名单；`runControlStore`
     观测型处理（未知任务不造幽灵 / 不清 wait_reason，同 `task.reported`）；`EventTimeline`
     标签「任务停滞」+ 警示色；payload `summary` 复用 excerpt 预览。

## 涉及文件与模块

| 文件 | 变更 |
| --- | --- |
| `backend/orchestration/stall_guard.py` | 新增：StallConfig / StallTracker / StallVerdict / ForegroundStallWatch / watch_stall |
| `backend/domain/orch_events.py` | `TaskEventType.TASK_STALLED = "task.stalled"`（观测型） |
| `backend/orchestration/snapshot_store.py` | `task.stalled` 走 task.reported 同款观测分支（不改任务态/revision） |
| `backend/orchestration/subagent_events.py` | sink 接 `stall_tracker`（`__call__` touch + finally sync）；`emit_task_stalled(verdict_payload)` 发 canonical 事件 + `_notify_stall` run 通知 |
| `backend/orchestration/chat_dispatcher.py` | `_run_subagent_impl`：构建 tracker + 看门狗任务（per verdict → sink.emit_task_stalled），finally 取消 |
| `backend/services/notification_outbox.py` | `ORCH_RUN_KINDS` 增 `orch_run_stalled` |
| `backend/services/orch_run_notifications.py` | `_STATUS_TITLES["stalled"]` 标题/kind |
| `electron/notificationCoordinator.ts` | `KIND_SOUND_TIERS` 增 `orch_run_stalled: 'normal'` |
| `backend/api/legacy_routes.py` | 流式主循环接 `ForegroundStallWatch` + 看门狗（verdict → `agent.interrupt()` + 失败错误改写 `stall_timeout`） |
| `src/shared/api/orchEvents.ts` | `TaskEventType` 增 `task.stalled` |
| `src/shared/api/orchEventStream.ts` | `EVENT_TYPES` 增 `task.stalled` |
| `src/entities/orchestration/runControlStore.ts` | `task.stalled` 观测型（同 task.reported：未知任务忽略/不清 wait_reason） |
| `src/widgets/chat/progress/EventTimeline.tsx` | 标签「任务停滞」+ 警示色 |
| 测试 | 新 `test_stall_guard.py`（config/tracker/阈值/等待挂起/退避/after-event 映射/看门狗）；新 `test_stall_wiring.py`（sink tracker+emit_task_stalled/通知；dispatcher 端到端命中 task.stalled + orch_run_stalled）；runControlStore/EventTimeline 前端测试 |
| 文档 | `docs/technical/236-stall-tiers.md`（win7 §237，合并前确认）+ README 行 |

## 技术方案细节

- **StallTracker.poll 判定**：
  - `waiting=True` → 时钟挂起（`last_progress_at=now`，重置停滞态）返回 None。
  - `threshold = in_tool_limit_s if in_tool else idle_limit_s`。
  - `quiet = now - last_progress_at < threshold` → 若处于停滞段则恢复（重置 ordinal/last_reminder）。
  - 达阈：ordinal k 满足 `quiet >= threshold * backoff ** (k-1)` 且 k ≤ max_reminders 且
    当前 ordinal < k → 发出 `StallVerdict(tier, quiet_s, threshold_s, ordinal=k, max_reminders)`。
  - `touch()` 更新 last_progress 并重置停滞段（返回是否恢复）。
- **看门狗** `watch_stall(tracker, on_verdict, poll_interval_s, stop_after_first=False)`：
  `await asyncio.sleep(poll_interval_s)` 循环；`verdict=tracker.poll()` 非空 → 调 `on_verdict`
  （支持同步/异步；`stop_after_first` 为真时返回）；`CancelledError` 静默退出。
- **SubagentEventSink**：`__call__` 开头 `tracker.touch()`（含 content/reasoning delta、
  heartbeat 等全部子事件）；`finally` 里 `tracker.set_state(in_tool=bool(self._in_flight),
  waiting=bool(self._pending_approval_ids) or self._awaiting_input)`（try/except 包裹，
  观测绝不杀执行）。`emit_task_stalled(payload)`：发布 `task.stalled`（entity
  `_entity_step(entity_task_id, agent_id)`，payload 带 action/summary）+ 推通知
  `push_run_notification(run_id, "stalled", session_id=resolve_session_id(run_id), task_id,
  body=...)`（失败仅 debug）。
- **Dispatcher**：`_run_subagent_impl` 中 `cfg = StallConfig.from_env()`；
  `tracker = StallTracker(cfg) if cfg.enabled else None`；传给 sink；`if tracker: stall_task =
  asyncio.create_task(watch_stall(tracker, lambda v: sink.emit_task_stalled(v.to_payload()),
  poll_interval_s=cfg.poll_interval_s))`（runner lambda 返回 coroutine —— watch_stall 兼容
  await 返回值）；finally cancel + suppress await。
- **ForegroundStallWatch**：`pending_tools: set`（acting 的 `tool_call.id` 加入 / observing
  的 `tool_result.tool_call_id` 移除，缺失 id 用占位 key 保计数一致）；`waiting` 由
  `permission_request`/`ask_user_question` 置位，下一其它事件清除；每次 on_event 先 `touch`。
- **legacy_routes**：`_fg_watch`/`_stall_abort_verdict`（nonlocal）；`async for evt` 顶部
  `watch.on_event(evt)`；watchdog 额外守卫 pause（`getattr(getattr(agent, "_pause_state",
  None), "paused", False)` 为真 → touch & continue）；`except asyncio.TimeoutError` 等既有
  分支不动；在 `elif evt.state.value == "failed"` 分支：若 verdict 已置且原错误含
  `interrupted`（或空）→ 把队列事件 error 与 `_producer_error` 改写为
  `stall_timeout: 超过 {threshold}s 无进展（{阶段}），已自动中止本轮`（阶段中文：等待模型/工具执行）。
- **前端**：`runControlStore` 两处 `task.reported` 观测分支扩展为
  `event_type === 'task.reported' || event_type === 'task.stalled'`；EventTimeline
  `'task.stalled': '任务停滞'`，颜色：payload.tier 呈现于预览（summary 字段已被 excerpt 取）。

## 实施步骤

- [x] 步骤 1：写计划文档（本文件）
- [x] 步骤 2：`stall_guard.py` + 单测（config/tracker/分级/等待/退避/事件映射/看门狗）
- [x] 步骤 3：后端事件面与 sink（domain/snapshot_store/subagent_events/通知 outbox+标题/electron 声音档）+ 单测
- [x] 步骤 4：dispatcher 接线（tracker + 看门狗）+ 集成单测（task.stalled 事件 + orch_run_stalled 通知）
- [x] 步骤 5：legacy_routes 前台 abort 接线 + 单测（阈值触发 interrupt + 错误改写；暂停不触发）
- [x] 步骤 6：前端事件面（orchEvents/orchEventStream/runControlStore/EventTimeline）+ 测试
- [ ] 步骤 7：门禁（ruff / py38 扫描 / tsc / eslint / prettier / arch / 定向 pytest+vitest）+ 独立 code review 修复
- [ ] 步骤 8：技术章节（main §236 / win7 §237）+ README；双分支 PR → CI 绿 → squash 合并
- [ ] 步骤 9：计划删除 docs PR 双分支 + worktree/分支清理 + 记忆更新

## 风险评估与依赖

- **误伤**：前台 watchdog 仅交互主循环；阈值远大于任何内置工具超时（bash 600s < in-tool 1200s），
  只在真正挂死（无超时的阻塞工具/异常流）时触发；pause 态与时等待态挂起时钟；`SAGE_ORCH_STALL_GUARD=0` 可整体关闭。
- **事件兼容**：`task.stalled` 观测型（snapshot 不改任务态/revision；前端未知任务不造幽灵）；
  旧消费方按未知事件容忍；`orch_run_stalled` 新 outbox kind 加入 ORCH_RUN_KINDS + electron 声音表。
- **子代理 run_loop 共用**：前台 watchdog 在 legacy_routes（消费侧）而非 agent 内部实现，子代理
  run_loop 不受影响（后台走 dispatcher 退避提醒，不中断）。
- **测试确定性**：环境变量驱动阈值/poll（测试设 0.02s 级）；默认 450/1200/5s 不触发既有测试。
- **双分支**：win7 cherry-pick；章节号合并前查 README（sage-dd 在途 §236/§237 视顺序顺延）。
