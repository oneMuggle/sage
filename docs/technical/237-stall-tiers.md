# 编排 Stall 分级：idle 450s / in-tool 1200s 停滞守护

> 2026-12-18 · 第五轮对标（round5）剩余 P2 建议「stall 分级」。
> 对标 hermes-agent `child_run.py`/`background.py`（idle 450s vs in-tool 1200s
> 双档停滞阈值 + 活动时钟）+ ZCode `background-stall.ts`（退避提醒）+
> gateway stall notify。

## 1. 背景

此前只有心跳新鲜度观测（`HeartbeatMonitor` 300s/600s，但 pinger 每 60s 无条件
ping → lane 永远不 stale），以及纯墙钟上限（`subagent_task_timeout_s=900`、
主 run `llm_total_timeout=1800s`、前端 180s 静默），**没有进度感知的阶段化停滞
判定**。"活着但卡住"（模型无响应 / 无超时阻塞工具）没有任何信号。

对标 hermes-agent 的分级：活动时钟（任意进度事件刷新）+ 双阈值 —— 迭代间/等
模型 **idle 450s**、工具执行中 **in-tool 1200s**；等待用户（审批/提问）不计停滞。

## 2. 实现

### 2.1 纯逻辑（`backend/orchestration/stall_guard.py`，新）

- **`StallConfig.from_env()`**：`SAGE_ORCH_STALL_GUARD`（默认开，`0/false/off/no`
  关）；`SAGE_ORCH_STALL_IDLE_S=450`；`SAGE_ORCH_STALL_IN_TOOL_S=1200`；
  `SAGE_ORCH_STALL_POLL_S=5`；`SAGE_ORCH_STALL_MAX_REMINDERS=3`；
  `SAGE_ORCH_STALL_BACKOFF=2.0`（非法 env 回落默认）。
- **`StallTracker`**（时钟可注入）：
  - `touch(now)`：任一进度事件刷新活动时钟并重置停滞段（返回是否恢复）。
  - `set_state(in_tool=, waiting=)`：等待用户切换时重置时钟（挂起）。
  - `poll(now)`：`waiting` → 挂起返回 None；阈值 = `in_tool_limit_s if in_tool
    else idle_limit_s`；静默不足阈值 → 重置；同一停滞段第 k 次判定在
    `threshold * backoff**(k-1)` 静默时发出（ordinal 1..max_reminders），
    超过上限不再发；tier 切换重置 ordinal。
- **`StallVerdict`**：`tier/quiet_s/threshold_s/ordinal/max_reminders`；
  `to_payload()`（整秒）、`summary_text()`、`build_stalled_payload()`（补
  `action="remind"` + 中文 summary）、`stall_abort_error_message()`。
- **`ForegroundStallWatch`**：消费 `run_loop` 事件流 → tracker 状态：
  `acting` 加在飞工具（缺失 id 用占位 key），`observing` 按 tool_call_id 移除，
  `permission_request`/`ask_user_question` → waiting（下一其它事件或审批应答
  回调恢复）；任一事件 `touch`。异常全吞（观测不打断主循环）。审批等待经
  `register_approval_watch(request_id, watch)` 注册（≤64，淘汰最旧）；
  `/permissions/{id}/answer` 成功应答后 `resolve_approval_watch(request_id)` →
  `on_approval_resolved()` 结束等待态并恢复计时（否则审批通过后的工具执行期
  仍被当作等待用户，in-tool 档失效）。
- **`watch_stall(tracker, on_verdict, poll_interval_s=, stop_after_first=,
  pre_poll=)`**：看门狗协程（同步/异步回调皆可，回调异常捕获不杀看门狗；
  `pre_poll` 真时 touch 跳过，用于暂停态；`CancelledError` 静默退出）。

### 2.2 后台（dispatcher 子代理）— 退避提醒

- `SubagentEventSink` 新增可选 `stall_tracker`：`__call__` 开头 `touch()`（含
  被降噪的 content/reasoning delta 与 heartbeat），`finally` 同步
  `in_tool=bool(_in_flight)` / `waiting=bool(_pending_approval_ids) or _awaiting_input`。
- `emit_task_stalled(verdict_payload)`：经 `stall_guard.emit_stalled_event`
  发布 canonical `task.stalled`（`build_stalled_payload` 补 action/summary）→
  推 run 通知 `push_run_notification(run_id, "stalled", task_id, body=summary)`。
- `ChatDispatcher._run_subagent_impl`：按 `StallConfig.from_env()` 建 tracker 注入
  sink，起 `watch_stall` 看门狗任务（每判定 → `sink.emit_task_stalled`；
  `pre_poll` 守卫任务级暂停态 `task_pause_states[task_id].paused` → 暂停不计
  停滞）；活跃 sink 记入 `_live_sinks[task_id]`，`resolve_approval` 回调
  `sink.note_approval_resolved(request_id)`（清待决 + touch + 同步等待态）；
  finally cancel + await + 注销。**不杀任务**（退避提醒；既有
  `subagent_task_timeout_s` 仍兜底墙钟）。

### 2.3 前台（交互式主 run）— abort

- `legacy_routes` 流式 producer：`_fg_watch = ForegroundStallWatch(cfg)`（开关关闭
  不建）；`agent.run_loop` 事件循环顶部喂 `on_event(evt)`；看门狗
  `watch_stall(..., stop_after_first=True, pre_poll=pause_check)`，命中 → 记录
  verdict + `agent.interrupt()`（abort）。
- `failed` 事件分支：`stall_abort_error_if_applicable(raw_error, verdict)` —— 仅
  当 verdict 已置且原错误为 `interrupted`/空 时返回 `stall_timeout: 超过 N 秒
  无进展（等待模型/工具执行，已静默 Xs），已自动中止本轮`，队列事件 error 与
  `_producer_error` 同步改写。
- 暂停态（`agent._pause_state.paused`）经 `pre_poll` 不计停滞；非流式回退的
  分块回放循环（`_STREAMING_CHUNK_SIZE=6` / 0.04s）每块 `tracker.touch()`
  （避免长文本回放误触发）；看门狗随 `wait_for(_consume_run_loop())` 同
  try/finally 取消（`suppress(CancelledError, Exception)`）。

### 2.4 事件面与 run 告警

- 后端 `TaskEventType.TASK_STALLED = "task.stalled"`（观测型）；`snapshot_store`
  与 `task.reported` 同款分支：未知任务忽略、已知任务只推进 seq/时间/producer
  generation，不改任务态/revision/wait_reason。
- 通知：`notification_outbox.ORCH_RUN_KINDS` 增 `orch_run_stalled`；
  `orch_run_notifications._STATUS_TITLES["stalled"] = ("⏳ 编排任务停滞",
  "orch_run_stalled")`；electron `notificationCoordinator.KIND_SOUND_TIERS` 增
  `orch_run_stalled: 'normal'`。
- 前端：`orchEvents.ts` TaskEventType 增 `task.stalled`；`orchEventStream.ts`
  `EVENT_TYPES` 白名单加入；`runControlStore.ts` 两处观测型判定纳入
  `task.stalled`（未知任务不造幽灵、不清 wait_reason）；`EventTimeline.tsx`
  标签「任务停滞」+ amber 色；payload `summary` 复用预览列。

## 3. 测试与门禁

- `backend/tests/unit/test_stall_guard.py`（30 例）：config 默认/env/非法回落；
  idle 450 / in-tool 1200 阈值；退避提醒 450/900/1800 与 cap；touch 恢复重置；
  waiting 挂起；disabled 不触发；tier 切换重置；verdict 文案；ForegroundStallWatch
  acting/observing/并行工具/缺失 id fallback/waiting 挂起恢复/content_delta 进度/
  畸形事件；审批 watch 注册/应答回调清等待恢复 in-tool/注册表上限；错误改写
  判定（interrupted/空/unrelated/无 verdict）；watch_stall stop_after_first/
  异步回调/pre_poll/回调异常不杀看门狗。
- `backend/tests/unit/test_stall_wiring.py`（8 例）：sink tracker 工具态与等待态
  同步；`emit_task_stalled` 事件载荷 + `orch_run_stalled` 通知；通知状态映射；
  `note_approval_resolved` 清等待 + touch；`resolve_approval` 回调活跃 sink；
  dispatcher 端到端退避提醒（2 次 ordinal，任务仍 done）；`SAGE_ORCH_STALL_GUARD=0`
  关闭不触发。
- 前端：`runControlStore.test.ts` +2（task.stalled 观测型 / 幽灵任务）；
  `orchEventStream.test.ts` +1（白名单）；`EventTimeline.reported.test.tsx` +1
  （任务停滞标签 + summary 预览）。
- 本地门禁：定向 pytest（stall 域 38 + 关联 95 + permission 88）全部 passed；
  ruff check backend/ 通过；py38 兼容扫描 0 违规；定向 vitest 40 passed；tsc /
  prettier / architecture-check（baseline：legacy_routes 3746 /
  permission_routes 872 / chat_dispatcher 3715；subagent_events 抽 helper 保持 ≤800）。
- 审查修复：审批通过后等待态经路由回调显式清除（in-tool 档恢复生效）；子代理
  暂停态 `pre_poll` 守卫不计停滞；空错误改写路径修正（`stall_abort_error_if_applicable`）；
  看门狗回调异常捕获；非流式分块回放逐块 touch。

## 4. 边界与限制

- 前台 watchdog 在 `legacy_routes` 消费侧（不动 `agent.run_loop` 内部），子代理
  run_loop 不受影响（后台走 dispatcher 退避提醒）。
- 内置超时全部小于 in-tool 1200s（bash 600s、工具 batch 30s、agent_tool 300s），
  in-tool 档主要覆盖无超时的阻塞工具/挂死线程；idle 450s 覆盖模型等待/循环停滞。
- 停滞提醒为观测 + 通知（后台不硬杀）；前台 abort 通过既有 `interrupt()` 机制
  在下一可检查点退出（审批/工具等待竞态点即时；长流式阻塞受 LLM 单次 httpx
  超时约束）。
- `orch_run_stalled` 通知以 `(kind, run_id)` 幂等（同 run 短窗口内多任务/多次
  提醒覆盖为最新一条，与 `orch_run_awaiting_approval` 同款抑制风暴取舍）。
- `SAGE_ORCH_STALL_GUARD=0` 可整体关闭。
