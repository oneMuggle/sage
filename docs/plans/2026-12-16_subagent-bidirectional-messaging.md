# 运行中双向消息（P2-S）

> 第五轮对标（round5）批次 C 的第二项：编排运行期间父代理 ↔ 子代理的双向消息。

## 背景与目标

现状（round5 对标结论）：

- **父 → 子**：只有 HTTP 端点 `POST /orch/runs/{run_id}/tasks/{task_id}/steer`
  （用户 UI 的手动插话）能写入 `orch_context_messages`，由 `SubagentRunner`
  在 THINKING 迭代边界投递；conductor LLM **没有**工具给运行中的子任务发消息。
- **子 → 父**：只有任务的最终输出进入聚合 markdown；子代理运行中无法向父代理
  汇报关键发现/阻塞。`report` 工具已注册（`report_tool.py`）但无编排消费端
  （只作为普通 tool_call/tool_result 步骤事件出现）。
- `apply_mode="new_followup"`（UI「创建后续任务」）只落库，无任何消费端。

目标：

1. **父 → 子**：conductor 新工具 `send_message(task_id, message, mode=steer|queue)`
   - `steer`：写 `apply_mode=next_boundary` 上下文消息 → 既有边界投递通路
     （`SubagentRunner._deliver_pending_context`）在下一迭代边界注入。
   - `queue`：写 `apply_mode=new_followup` 上下文消息 → 任务成功后由 dispatcher
     自动转成 followup 任务（复用 `start_followup`），补齐 new_followup 消费端。
2. **子 → 父**：子代理 `report` 工具结果被 `SubagentEventSink` 投影为
   canonical `task.reported` 事件 + dispatcher 记账（幂等键 run+task+tool_call）：
   - 进聚合块（`_aggregate` 每任务「运行中汇报」段）与 `background_snapshot`；
   - 经 conductor 的 `inject_system_note` 在下一次迭代边界提醒主 agent
     （同 `_inject_replan_hint` 通路；每 run 有上限）。
3. 子代理 profile 白名单默认不含 `report` → `SubagentRunner` 在子代理工具注册表
   含 `report` 时把它显式加进子代理的 profile 工具白名单，并追加一行沟通约定
   指令（仅真实 registry 命中时，测试桩零感知）。
4. 前端：`TaskEventType` 补 `task.reported`；时间线标签/预览（「子代理汇报」+
   summary）；`task.reported` 不改任务态/不清 wait_reason（前后端同口径）。

设计约束：观测/消息增强永不阻塞执行；所有新路径 fail-open（repo 缺失、发布失败、
注入失败只降级记日志）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/domain/orch_events.py` | `TaskEventType.TASK_REPORTED = "task.reported"` |
| `backend/orchestration/subagent_messaging.py`（新） | 纯函数 + 常量：report 结果解析/规范化、note 格式化、queued 合并、profile 暴露 helper、指令文案 |
| `backend/tools/subagent_tool.py` | `SendMessageTool`（同步 execute，委托 `dispatcher.send_message`） |
| `backend/orchestration/chat_dispatcher.py` | `send_message` / `_record_task_report` / `_consume_queued_messages` / `_inject_report_note` / `_reports_block`、`ChatTaskState.reports`、聚合块与 snapshot 透出、上下文 canonical 事件发布 |
| `backend/orchestration/subagent_events.py` | `SubagentEventSink` 增 `note_report` 回调 + `report` 工具结果解析 → `task.reported` + chat 镜像 `phase=report` |
| `backend/orchestration/subagent_runner.py` | 子代理 profile 白名单补 `report` + 沟通约定指令 |
| `backend/orchestration/snapshot_store.py` | `task.reported` 只推进 seq/时间，不 bump revision、不清 wait_reason |
| `backend/api/legacy_routes.py` | multi 模式注册 `SendMessageTool` + profile tools 追加 |
| `backend/domain/tool_names.py` | 动态工具说明补 `send_message`；`CONTINUATION_DENIED_TOOLS` 补 `send_message` |
| `backend/tools/report_tool.py` | 描述文案更新（运行中/完成时向父代理汇报） |
| `src/shared/api/orchEvents.ts` | `TaskEventType` 补 `'task.reported'` |
| `src/entities/orchestration/runControlStore.ts` | `task.reported` 不清 `wait_reason` |
| `src/widgets/chat/progress/EventTimeline.tsx` | 标签「子代理汇报」+ `summary` 预览 |
| `docs/technical/NNN-subagent-bidirectional-messaging.md` + README | 技术章节（main §223 / win7 待定） |

## 消息契约

### 父 → 子（`send_message` 工具）

```
send_message(task_id: str, message: str, mode: "steer" | "queue" = "steer")
```

- 校验：task 必须存在于本 run 且非终态（done/failed/cancelled/skipped 拒绝，
  提示用 `dispatch_subagents(followup_of=...)`）；message 非空且 ≤2000 字符；
  mode 白名单；每任务通过本工具最多 8 条。
- 幂等：同任务同 apply_mode 已存在相同内容的 pending 父代理消息 → 返回
  `duplicate: true` + 既有 `context_id`，不重复插入。
- 落库：`orch_context_messages`（`source=parent_agent`、
  `message_type=additional_context`、`created_by=conductor_tool`）。
- canonical：fire-and-forget 发布 `task.context.append_requested` +
  `task.context.appended`（与 HTTP steer 端点同型）。
- 返回 `{success, context_id, task_id, mode, apply_mode, task_status, status}`。

### `queue` 消费（new_followup）

- `_run_one_inner` 任务 done（含 preset 回放分支）后调用
  `_consume_queued_messages(state)`：读该任务 pending 的 `new_followup`
  消息 → 合并文本 → `start_followup(state.task_id, text)`（生成 `fuN` 后台
  followup，复用 `_histories`）→ 成功则逐条 `mark_delivered`；失败保留 pending
  记 warning。失败/取消任务的 pending new_followup 不消费（保留可查）。

### 子 → 父（`report` 工具）

`report` 工具（已存在）产出 `{report: {summary, files_changed, status, issues}}`
的 JSON 字符串作为 observing 工具结果。`SubagentEventSink._on_tool_result`
在 `tool_name == "report"` 且非错误时解析：

- 规范化：summary ≤200、files ≤50、issues ≤20、status ∈ {success, partial,
  failed}（缺省 success）；解析失败忽略（降级为普通 tool_result）。
- 幂等：sink 进程内 `tool_call_id` 去重 + dispatcher `(run_id, task_id,
  tool_call_id)` 去重。
- canonical：`task.reported`，entity `{task_id, agent_id}`，payload
  `{summary, status, files_changed, issues, tool_call_id, iteration}`。
- chat 镜像：`subagent_event` `phase=report`，`live_step="📣 汇报: <summary≤80>"`。
- dispatcher `_record_task_report`：任务级上限 10 条、每 run 通知上限 8 条；
  追加 `state.reports`；经 `resolve_main_agent_for_session(session_id)
  .inject_system_note("【子代理汇报】任务 tN（agent，status）：summary…")`
  注入下一迭代边界。
- 聚合：每任务块前加「运行中汇报」行（无报告时旧文本逐字不变）；
  `background_snapshot` 每任务条目附加 `reports` 摘要（仅非空时带键）。

## 实施步骤

- [x] 步骤 1：`orch_events.py` 增 `TASK_REPORTED` + 更新 domain 枚举计数测试；
  snapshot_store 对 `task.reported` 的短路处理 + 单测。
- [x] 步骤 2：新建 `subagent_messaging.py` 纯函数模块 + 单测（解析/格式化/
  profile 白名单 helper）。
- [x] 步骤 3：`SendMessageTool` + `ChatDispatcher.send_message`（校验/幂等/
  落库/事件）+ 单测；`legacy_routes` 注册 + profile 追加；tool_names 文档与
  禁用清单更新。
- [x] 步骤 4：`queue` 消费 `_consume_queued_messages` + 单测（done 触发
  followup、delivered 迁移、失败保留 pending）。
- [x] 步骤 5：`SubagentEventSink` report 解析/事件/镜像/回调 + 单测；
  `SubagentRunner` 暴露 `report` 到 profile 白名单 + 指令 + 单测。
- [x] 步骤 6：dispatcher `_record_task_report` + 系统通知 + 聚合块 +
  background_snapshot + 单测。
- [x] 步骤 7：前端类型 + 时间线标签/预览 + wait_reason 守卫 + 定向测试。
- [x] 步骤 8：全量门禁（ruff / py38 compat / tsc / eslint / prettier /
  vitest 定向 / pytest 定向 / architecture ratchet 更新基线）；独立 subagent
  code review 并按发现修复。
- [ ] 步骤 9：双分支 PR（main + release/win7，章节号按合并时点对齐）→ CI 绿
  → squash merge → 删除计划 docs PR 双分支 → 清理 worktree/分支 → 更新记忆。

## 风险评估与依赖

- **架构棘轮**：`chat_dispatcher.py`（基线 3323 行）与 `legacy_routes.py`
  （3661 行）有增长红线 —— 本次把纯逻辑抽到新文件 `subagent_messaging.py`，
  dispatcher 只加薄方法并同步更新基线条目。
- **prompt 兼容**：子代理 prompt 追加的报告指令仅在真实工具注册表含 `report`
  时生效；现有测试桩（无 tool_registry）逐字不变。
- **消息与既有 steer 的共存**：两条通路共用 `orch_context_messages` 与
  `next_boundary` 投递语义，无新表/无迁移。
- **并发/幂等**：conductor 工具为同步路径，重复调用以「同内容 pending」幂等
  降级；子代理侧以 `tool_call_id` 幂等。
- **失败隔离**：所有注入/发布/统计 fail-open，绝不阻塞派发与子代理收尾。
- 依赖：无（`orch_context_messages`、EventHub、SnapshotStore、`inject_system_note`
  均已就绪）。P2-R（全局容量治理，§222）已合入 main，本项不触碰其改动面。
