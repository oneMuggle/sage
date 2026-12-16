# 运行中双向消息：conductor `send_message` + 子代理 `report` 汇报（P2-S）

> 2026-12-16 · 第五轮对标（round5）批次 C 之二（编排协作 · 运行中双向消息）。

## 1. 背景

- **父 → 子**：只有 HTTP 端点 `POST /orch/runs/{run_id}/tasks/{task_id}/steer`
  （用户 UI 手动插话）能写 `orch_context_messages` 并由 `SubagentRunner` 在
  THINKING 边界投递；conductor LLM 没有工具给运行中子任务发消息。`new_followup`
  （UI「创建后续任务」）只有写入端、无消费端。
- **子 → 父**：只有最终输出进聚合 markdown；子代理运行中无法向父代理汇报关键
  发现/阻塞。`report` 工具已注册但无编排消费端（只作为普通 tool_call/tool_result
  步骤事件出现），且 specialist profile 的工具白名单默认不含 `report`（LLM 看不见）。

## 2. 实现

### 2.1 父 → 子：`send_message(task_id, message, mode=steer|queue)`

- 新工具 `SendMessageTool`（`backend/tools/subagent_tool.py`，同步 execute）——
  multi 模式在 `legacy_routes.py` 与 `dispatch_subagents`/`collect_subagents`
  同位置注册并追加 profile 白名单；`tool_names.CONTINUATION_DENIED_TOOLS` 收录
  `send_message`（无人值守续跑不可用）。
- `ChatDispatcher.send_message`（`SubagentMessagingMixin`，
  `backend/orchestration/subagent_messaging.py`）：
  - 校验：task 必须在本 run 且非终态（done/failed/cancelled/skipped 拒绝并提示
    `dispatch_subagents(followup_of=...)`）；message 非空且 ≤2000 字符；mode
    白名单；每任务经本工具最多 8 条（`MAX_MESSAGES_PER_TASK`）；
  - 幂等：同任务同 apply_mode 已存在相同内容的 pending 父代理消息 → 返回
    `duplicate: true` + 既有 `context_id`；
  - 落库 `orch_context_messages`（`source=parent_agent`、
    `message_type=additional_context`、`created_by=conductor_tool`）；
  - `steer` → `apply_mode=next_boundary`（子代理下一 THINKING 迭代边界注入，
    复用 `SubagentRunner._deliver_pending_context` 既有投递通路）；
  - `queue` → `apply_mode=new_followup`（任务成功后自动转成 followup 任务，见下）；
  - canonical：fire-and-forget 发布 `task.context.append_requested` +
    `task.context.appended`（与 HTTP steer 端点同型，`origin=conductor_tool`）。
- **`queue` 消费**（`_consume_queued_messages`）：`_run_one_inner` 任务 done
  （含 preset 回放分支）后读该任务 pending `new_followup` 消息 → 合并文本 →
  `start_followup(state.task_id, text)`（生成 `fuN` 后台 followup，复用
  `_histories`）→ 成功逐条 `mark_delivered`；启动失败保留 pending 记 warning。
  失败/取消任务的 pending new_followup 不消费（保留可查）。
- 典型用法：`dispatch_subagents(background=true)` 派发后 conductor 可自由调用
  `send_message` 对运行中的子任务 steer / 排队后续追问。

### 2.2 子 → 父：`report` 工具汇报

- `SubagentRunner.__call__`：`ensure_report_tool_visible(child)` —— 仅当子代理
  真实工具注册表含 `report` 时把它补进 profile 工具白名单并追加
  `REPORT_DIRECTIVE` 沟通约定指令（测试桩/只读换装注册表无 report → 零感知，
  prompt 逐字不变）。
- `SubagentEventSink`：
  - `_on_tool_call` 缓存 tool_call arguments（`_in_flight`）；
  - `_on_tool_result` 在 `tool_name == "report"` 且非错误时调用
    `_on_report_result`：优先规范化 arguments（结果文本可能只序列化 summary
    output），失败降级解析结果文本；`tool_call_id` 进程内幂等；
  - 投影 canonical `task.reported`（entity `{task_id, agent_id}`，payload
    `{summary, status, files_changed, issues, tool_call_id, iteration}`）+
    chat 镜像 `subagent_event` `phase=report`（`live_step="📣 汇报: …"`）+
    `note_report(report, tool_call_id)` 回调（无 publisher 的合成 run 也回调）。
- `ChatDispatcher._record_task_report`：幂等键 `run_id:task_id:tool_call_id`；
  任务级上限 10 条（`MAX_REPORTS_PER_TASK`）；追加 `state.reports`；经
  `resolve_main_agent_for_session(session_id).inject_system_note(...)` 在
  conductor 下一迭代边界注入 `【子代理汇报】任务 tN（agent，status）：summary…`
  （同 `_inject_replan_hint` 通路，每 run 上限 8 条 `MAX_REPORT_NOTES_PER_RUN`，
  注入不被接受时不占预算）。
- 聚合/快照透出：`_aggregate` 每任务块前加「运行中汇报」段（`format_reports_block`，
  无汇报时旧文本逐字不变）；`background_snapshot` 每任务条目附加 `reports`
  摘要（仅非空时带键）。

### 2.3 新 canonical 事件与快照/前端同口径

- `TaskEventType.TASK_REPORTED = "task.reported"`（枚举 14→15）。
- 观测型事件：`snapshot_store._apply_task_event` 对 `task.reported` 只推进
  `last_event_seq/last_event_at` —— **不 bump revision**（不扰动 steer CAS
  基准）、**不清 wait_reason**；前端 `runControlStore.applyEventToSnapshot`
  同口径（不清 `wait_reason`、不改任务态）。
- 前端：`orchEvents.ts` `TaskEventType` 补 `'task.reported'`；`EventTimeline`
  标签「子代理汇报」+ `extractPreview` 候选键补 `summary`。
- 纯函数与常量集中在新模块 `backend/orchestration/subagent_messaging.py`
  （`normalize_report` / `format_report_note` / `format_reports_block` /
  `combine_queued_messages` / `ensure_report_tool_visible` + `SubagentMessagingMixin`），
  保持 `chat_dispatcher.py` 体量受控（+35 行）。

## 3. 测试

- `backend/tests/unit/test_subagent_messaging.py`（10 例）：report 规范化
  （参数/report 信封/ToolResult 信封/JSON 串/非法拒绝/截断）、note/block 格式化、
  queued 合并、profile 白名单辅助；
- `backend/tests/unit/test_subagent_bidirectional_messaging.py`（17 例）：
  `SendMessageTool` schema/委托/错误映射；`send_message` steer/queue 落库、
  校验、幂等、每任务上限、canonical 事件发布；`_consume_queued_messages`
  （done → followup、delivered 迁移、失败保留 pending）；`_record_task_report`
  （幂等/上限/系统通知/聚合块/snapshot）；
- `backend/tests/unit/test_subagent_events_report.py`（6 例）：sink report
  投影（arguments 优先/结果文本降级/幂等/错误与畸形忽略/无 publisher 仍回调）、
  runner report 暴露与指令（真实注册表 vs 测试桩）；
- `test_snapshot_store.py` +1（task.reported 观测型不改 revision/不清 wait_reason）；
  `domain/test_orch_events.py` 枚举计数 14→15；
- 前端 `runControlStore.test.ts` +1、`EventTimeline.reported.test.tsx` 新建；
- ruff / py38 兼容扫描 / tsc / eslint / prettier / 架构棘轮（baseline：
  legacy_routes 3661→3667、chat_dispatcher 3323→3358）全部通过。

## 4. 风险与后续

- `send_message` 是同步工具：规范事件发布为 fire-and-forget（与
  `_publish_task_lifecycle` 同模式），发布失败只记 debug，不影响落库；
- 幂等以「同内容 pending」判定（conductor 工具无 tool_call_id 注入），子→父侧
  以 `tool_call_id` 幂等；
- 失败/取消任务的 pending `new_followup` 消息不自动消费（保留可查）；
- 后续批次 C/D 项：持久化协作任务板 + 写前 claim 续跑、权限快照、泳道图等。
