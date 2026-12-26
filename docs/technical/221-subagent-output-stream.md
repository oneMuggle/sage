# 子代理输出流式化：`task.step.output_delta` 实时 transcript

> 2026-12-15 · 第五轮对标（round5）批次 B 的"调用展示"项（P2-Q）。

## 1. 背景

canonical 事件枚举已有 `task.step.output_delta`（`StepEventType.STEP_OUTPUT_DELTA`，
前端 `orchEventStream.ts` 白名单已含）但**无生产端**；子代理过程 transcript
只能靠 `useTaskTranscript` 每 2s REST 轮询，运行中文本输出最多滞后 2s 且持续
打接口。对标 pi bash 流输出 / OpenCode `Tool.progress`：把子代理 `CONTENT_DELTA`
/ `REASONING_DELTA` 节流合并为 canonical `task.step.output_delta`，前端实时
渲染流式尾块，REST transcript 继续作为权威回填（实时流期间轮询降频）。

## 2. 实现

### 2.1 后端（`SubagentEventSink`，`backend/orchestration/subagent_events.py`）

- **节流合并**：`CONTENT_DELTA`（`evt.content`）/ `REASONING_DELTA`（`evt.reasoning`）
  按流种类缓冲，达 `OUTPUT_FLUSH_CHARS = 2000` 或距上次 flush ≥
  `OUTPUT_FLUSH_INTERVAL_S = 0.3s`（先到为准）即合并发布一条
  `task.step.output_delta`；任何非增量状态（ACTING / OBSERVING / STEP_DONE /
  DONE / FAILED 等边界）进入前先 flush 尾块——保证「文本 → 工具调用/结果」
  的事件顺序且流停顿时不丢尾块。
- **载荷**：`payload = {"stream": "content"|"reasoning", "delta": str,
  "iteration": int}`；entity 仅 `{task_id, agent_id}`（**不带 step_id**——
  `laneBoardStore.applyStepEvent` 忽略、`snapshot_store` 只推进
  last_event_seq、`runControlStore` 不改任务状态）。
- **预算**：每子任务累计发射 ≤ `MAX_OUTPUT_DELTA_CHARS = 32_000` 字符
  （尾块截断到剩余额度）且 ≤ `MAX_OUTPUT_DELTA_EVENTS = 200` 条事件
  （慢速小增量流兜底），超限静默停发；两路流各自记录 iteration；
  `publish_event is None`（`agent` 工具合成 run）直接 noop；输出增量不进
  聊天镜像（`subagent_event`）、不占 mirror 事件预算。
- 事件经既有 `_publish` → `EventHub.publish`：run 内单调 seq、持久化
  `orch_events`、广播 —— seq 连续，前端 gap 检测与 `after_seq` 续订不变。

### 2.2 前端

- `src/shared/api/orchEvents.ts`：`StepEventType` 补 `'task.step.output_delta'`。
- `src/entities/orchestration/runControlStore.ts`：新切片 `liveOutputByRunId`
  （run → task → `LiveOutputChunk{seq, stream, delta}[]`）；`applyEvent` 对
  `task.step.output_delta` 严格校验载荷（`delta` 非空字符串、`stream ∈
  {content, reasoning}`，其余丢弃）并汇聚，尾截断（≤200 块 / ≤32k 字符）；
  **白名单边界事件**（sink 在 flush 输出后发布的 `task.step.started/
  completed/failed`、`task.waiting_*`、`task.approval_*`、`task.started` 与
  任务终态）到达时裁剪该 task 中 `seq < 边界 seq` 的已完成段实时块（只留在
  飞段；`task.paused/resumed`、`run.plan.updated`、`lane.stalled` 等不裁剪，
  防误删在飞输出）；终态/等待事件同时完成缓冲回收，`setRunSnapshot` 按快照
  task 集合清理且保留 seq 高于快照水位线的在飞块；**不写入 `eventsByRunId`
  时间线历史**且已有历史时复用同一 Map 引用（防洪泛挤掉状态事件 / 避免每条
  delta 克隆 Map 触发整页重渲染）；`resetAll` 复位。
- `src/widgets/chat/progress/TaskTranscriptPanel.tsx`：订阅 `liveOutputByRunId`；
  REST 消息之后渲染「实时输出」尾块（`task-transcript-live-reasoning` 内嵌
  独立 testid 的 ReasoningBlock + `task-transcript-live-assistant` 流式文本 +
  脉动光标）；实时文本从有→无（边界裁剪）时立即 `refresh()` 拉 REST 固化行
  —— 权威 transcript 行 seq 与 canonical seq 不同空间，不做跨空间对账；
  有实时文本时自动跟随滚动。
- `src/widgets/chat/progress/useTaskTranscript.ts`：新选项 `liveStreaming`——
  `live && liveStreaming` 时轮询间隔 2s→10s（`LIVE_STREAM_POLL_INTERVAL_MS`），
  其余保持 2s；在飞请求期间到达的 refresh 请求排队补跑（不再被 inflight
  守卫丢弃）；重置与手动刷新不变。
- `src/widgets/chat/progress/TaskDetailView.tsx`：`orchEvents` 过滤
  `task.step.output_delta`（状态时间线不逐块展示，实时文本由 Transcript 尾块承载）。

## 3. 测试

- 后端：新增 `test_subagent_events_output_delta.py`（8 例：合并 + 边界 flush、
  2KB 阈值立即 flush、预算封顶、无 publisher noop + 不占 mirror 预算、各边界
  状态前 flush、按流 iteration、事件数硬预算、提问恢复顺序）；定向回归
  `test_subagent_events*` / `test_subagent_runner` / `test_chat_dispatcher`
  **95 passed** + `test_orch_events` / `test_orch_events_repo` /
  `test_snapshot_store` / `test_lane_board` **123 passed**；ruff / py38 扫描
  0 违规。
- 前端：新增 `runControlStore.outputDelta.test.ts`（13 例：汇聚/畸形载荷丢弃/
  边界裁剪/跨 task 不误裁/非边界事件不裁剪/终态回收/Map 引用复用/快照清理
  与水位线保护/块与字符尾截断/超大单块/投影函数/resetAll）与
  `useTaskTranscript.live.test.ts`（3 例：2s vs 10s 降频、在飞刷新排队，fake
  timers）；`TaskTranscriptPanel.test.tsx` 新增 4 例（实时尾块、边界裁剪后
  refresh、REST 回填不影响下一迭代实时输出、任务切换保留新任务实时输出）；
  `entities/orchestration` + `widgets/chat/progress` 定向回归
  **27 文件 / 181 例全绿**；`tsc --noEmit` / eslint / prettier 通过。

## 4. 风险与后续

- **事件量/DB**：300ms / 2KB 合并 + 32KB 与 200 条事件双预算；output_delta
  仍持久化到 `orch_events`（seq 连续性必需）。`EventHub.publish` 的同步
  SQLite 写入在多子代理并发下有锁竞争，如需进一步降频可另批做异步批量落库。
- **重复渲染**：已完成段由 store 在边界事件处裁剪，实时尾块只反映当前在飞
  段；边界 → REST 行到达之间有极短空窗（立即 refresh 收敛）。REST 行晚于
  下一迭代实时块到达时后者保持可见（不再用 REST 时序推 cutoff）。
- **10s 轮询窗口**：实时流活跃时 REST 轮询降频至 10s，`tool_call` /
  `tool_result` 等仅由 REST 提供的行最多延迟 10s 出现（文本由 SSE 实时）。
- **lane/snapshot 兼容**：output_delta 无 step_id 且 payload 不带
  `output_preview` → 不改变任务状态 / 不产生 lane 步骤条目。
- **合成 run**（`agent` 工具，`publish_event=None`）：不产事件，行为同现状
  （REST 轮询）。
- **不做的事**：bash/browser 等工具 stdout 的真流式（需工具层线程→事件
  循环桥，另立项）；主 agent 单会话路径。
