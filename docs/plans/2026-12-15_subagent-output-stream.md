# 子代理输出流式化——`task.step.output_delta` 实时 transcript（P2-Q）

> 2026-12-15 · 分支 `feat/orchestration-p2q-subagent-output-stream` · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标（round5）批次 B 的"调用展示 P0-2"（对标 pi bash 流输出 /
OpenCode `Tool.progress` / hermes 工具进度）：

- canonical 事件枚举已有 `task.step.output_delta`（`backend/domain/orch_events.py`
  `StepEventType.STEP_OUTPUT_DELTA`，前端 `orchEventStream.ts` 白名单已含），
  但**无生产端**；
- 子代理过程 transcript（goal / reasoning / assistant / tool_call /
  tool_result / error）只能靠 `useTaskTranscript` 每 2s REST 轮询
  （`TaskTranscriptPanel`）——运行中文本输出最多滞后 2s，且每个运行中任务
  持续拉接口；
- 目标：子代理 `CONTENT_DELTA` / `REASONING_DELTA` 经 `SubagentEventSink`
  节流合并为 canonical `task.step.output_delta` 事件；前端 `runControlStore`
  汇聚实时输出、`TaskTranscriptPanel` 渲染流式尾块（实时文本/思考），
  REST transcript 继续作为权威回填（收到实时流时轮询降频）。

**明确不做**：bash/browser 等工具 stdout 的真流式（需工具层线程→事件循环
桥，另立项）；主 agent 单会话路径（无 canonical run 流）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/orchestration/subagent_events.py` | `SubagentEventSink` 消费 `CONTENT_DELTA`/`REASONING_DELTA`：按流种类缓冲，300ms / 2KB 阈值合并发布 `task.step.output_delta`；非增量状态（ACTING/OBSERVING/STEP_DONE/DONE/FAILED 等）前 flush；32KB/任务预算；payload `{stream, delta, iteration}`；entity 仅 `task_id/agent_id`（不带 step_id，不污染 lane 步骤时间线） |
| `backend/tests/unit/test_subagent_events.py` | 新增 output delta 用例（合并/阈值/边界 flush/预算/publish_event=None noop/不占 mirror 事件预算） |
| `src/shared/api/orchEvents.ts` | `StepEventType` 联合补 `'task.step.output_delta'` |
| `src/entities/orchestration/runControlStore.ts` | 新切片 `liveOutputByRunId`（run → task → `{seq, stream, delta}[]`，200 块 / 32k 字符尾截断）；`applyEvent` 校验并汇聚；**不写入 `eventsByRunId` 历史**（防洪泛/挤掉状态事件） |
| `src/widgets/chat/progress/TaskTranscriptPanel.tsx` | 订阅 `liveOutputByRunId`；REST 消息之后渲染「实时输出」尾块（思考折叠块 + assistant 流式文本 + 光标）；由 store 在边界事件处裁剪已完成段 + 实时块清空时立即 refresh REST 固化 |
| `src/widgets/chat/progress/useTaskTranscript.ts` | 新选项 `liveStreaming?: boolean` → 轮询间隔 2s→10s（实时流期间降频，终态/无实时流保持 2s） |
| `src/widgets/chat/progress/TaskDetailView.tsx` | `orchEvents` 过滤 `task.step.output_delta`（EventTimeline 不逐块展示） |
| 测试 | 后端 `test_subagent_events` 扩展；前端 runControlStore / TaskTranscriptPanel 新增用例 |
| 文档 | `docs/technical/XXX-subagent-output-stream.md` + README 索引（编号按合并时最新） |

## 技术方案

### 后端（`SubagentEventSink`）

- 常量：`OUTPUT_FLUSH_INTERVAL_S = 0.3`、`OUTPUT_FLUSH_CHARS = 2000`、
  `MAX_OUTPUT_DELTA_CHARS = 32_000`（每子任务累计上限，超限静默停发）。
- `_project`：`CONTENT_DELTA`（`evt.content` 非空）→ `_queue_output("content", …)`;
  `REASONING_DELTA`（`evt.reasoning` 非空）→ `_queue_output("reasoning", …)`；
  其余任意状态进入前先 `await self._flush_output()`（边界 flush，保证
  ACTING/OBSERVING/STEP_DONE/DONE/FAILED 之前尾块已发出）。
- `_queue_output`：`publish_event is None` 直接 noop（合成 run `agent-<id>`
  不产 canonical 事件）；缓冲 + 计长，达到 2KB 或距上次 flush ≥300ms 即
  `_flush_output()`；预算耗尽停发。
- `_flush_output`：content / reasoning 分别合并成一个 delta 发一条
  `task.step.output_delta`；payload `{"stream": "content"|"reasoning",
  "delta": str, "iteration": int}`；entity `{"task_id", "agent_id"}`
  （无 step_id → laneBoardStore.applyStepEvent 忽略、snapshot_store 只推进
  last_event_seq、runControlStore 不改任务状态）。
- 事件经既有 `_publish` → `EventHub.publish`：分配 run 内单调 seq、持久化
  orch_events、广播 —— seq 连续，前端 gap 检测与 after_seq 续订不受影响。

### 前端

- `runControlStore`：`RunControlState` 新增 `liveOutputByRunId: Map<runId,
  Map<taskId, LiveOutputChunk[]>>`（`LiveOutputChunk = {seq, stream, delta}`）。
  `applyEvent` 对 `task.step.output_delta`：校验 `payload.delta` 非空字符串、
  `stream ∈ {content, reasoning}`（缺省 content），追加到该 task 缓冲；
  尾截断（≤200 块、≤32k 字符）。（仍照常更新 `lastSeq`/`seen`/快照 seq。）
  历史 `eventsByRunId` 跳过该类型。
- `TaskTranscriptPanel`：`liveChunks = useRunControlStore(s =>
  s.liveOutputByRunId.get(runId)?.get(taskId))`；维护 `cutoffSeqRef`：当
  `messages` 引用变化（REST 回填新行）时把 cutoff 设为当前最新 chunk seq
  （之前的实时文本已由 REST 固化）；渲染 `seq > cutoff` 的 reasoning /
  content 拼接为尾块（`data-testid="task-transcript-live-reasoning"` /
  `"task-transcript-live-assistant"`），有内容时追加脉动光标。
  `liveStreaming = 未 cutoff 的实时块非空` 传给 `useTaskTranscript`。
- `useTaskTranscript`：`POLL_INTERVAL_MS`（2s）与 `LIVE_STREAM_POLL_INTERVAL_MS`
  （10s）；`live && liveStreaming` 用 10s，其余 2s；重置与手动 refresh 不变。
- `TaskDetailView`：`orchEvents` 过滤 `task.step.output_delta`（时间线保持
  状态事件语义；实时文本由 Transcript 尾块承载）。

## 实施步骤

- [x] 步骤 1：后端 sink output delta 合并/节流/边界 flush/预算 + 单测
- [x] 步骤 2：前端类型 + runControlStore 实时输出切片 + 单测
- [x] 步骤 3：TaskTranscriptPanel 流式尾块 + useTaskTranscript 降频 +
      TaskDetailView 过滤 + 单测
- [ ] 步骤 4：定向回归 + ruff / py38 / tsc / eslint / prettier / 架构门禁 +
      独立代码审查与修复
- [ ] 步骤 5：技术章节归档；PR（main）→ cherry-pick win7 → 双合并；
      删除本计划；记忆更新

## 风险与依赖

- **事件量/DB**：300ms / 2KB 合并 + 32k/任务预算（典型回答 5–20 个事件）；
  output_delta 仍持久化到 orch_events（seq 连续性必需）。
- **重复渲染**：REST 回填与实时尾块用 seq cutoff 去重（只影响展示，不落库）。
- **lane/snapshot 兼容**：output_delta 无 step_id 且 payload 不带
  `output_preview` → 不改变任务状态/不产生 lane 步骤条目。
- **合成 run**（`agent` 工具，`publish_event=None`）：不产事件，行为同现状。
- **并行在途**：P2-P（渲染器扩展面，#3811/#3812）已由另一会话认领并收尾，
  与本项无交集；本项开始前已广播认领（sage-cd 确认不冲突）。
