# 255 — Agent Hive：多智能体协作与群（room）模式

> 方案来源：对标 `/home/fz/project/agent`（核心参照 dsh-Go `docs/design/agent-hive.md`「蜂巢」，辅以 deepseek-harness agent-teams、hermes kanban、ZCode escalate、openclaw swarm、opencode 后台唤醒等）。
> 交付：PR #4046（P0 协作闭环 + P1 群模式全链路）；前置 #4036（编排/子代理可靠性 M1–M10）。

## 1. 总览

在既有 chat-native 编排（conductor + 一次性子代理）上补两块能力：

- **P0 子代理协作闭环**：同 run 子代理对等问答（`ask_peer`/`answer_peer`）+ typed block（`task_block`）+ 升级提问（`escalate`），全部经 conductor 系统通知与 canonical 观测事件闭环。
- **P1 群（room）模式**：事件记录 + 确定性投影的群协作底座（对标 dsh-Go `room.js`），含任务板 CAS、确定性派活规则、轮次预算 / 整体复核收口 / each 模式 / 座位延续与 afresh / 唤醒与未读账本；conductor 经 10 个 `hive_room_*` 工具驱动，前端提供 `/hive` 群协作页。

设计原则（沿用方案）：**群是记录 + 确定性投影**（主机只做不花模型额度的事）；**座位（seat）是会话不是 Agent**；**消息不携带权限**；**无锁 CAS + 全序 + 落选保留**；**唤醒语义**（人说话/@定向叫醒，Agent 全员发言不叫醒）；**预算门禁**（提问 20 次/run、轮次 60、升级 3 次/任务、未读 12 条省列）。

## 2. P0 子代理协作闭环

- `backend/orchestration/agent_collab.py::AgentCollabMixin`（ChatDispatcher 第二个混入，与 `SubagentMessagingMixin` 并列）：
  - `ask_peer(from,to,question,timeout_s?)`（async）：提问入目标内存 inbox（下一 THINKING 边界经 `deliver_pending_context` 注入），`await` 回答带超时（默认 30s/上限 120s）；超时转 pending，**迟到回答**自动注入提问方上下文；目标终结由 dispatcher finally 钩子 `_resolve_peer_asks_for_task` 解开结果 `unanswered`；每 run 提问预算 20（超限返回 `budget_exhausted` 正常结果）。
  - `answer_peer`：未知/越权/空答校验；迟到回答投递 inbox 或记账丢弃。
  - `block_task(kind, reason)`：kind ∈ dependency/needs_input/capability/transient；同 **kind** 重复 2 次自动升级（note 标「重复同类阻塞 第 N 次，已升级」）。
  - `escalate_task(question, options?)`：每任务 3 次预算；note 提示 `ask_user_question` 裁决。
  - `peer_roster_text`：同批任务名册（`- t1（researcher，running）：goal`）。
  - conductor 系统通知（每 run 8 条上限、不可信数据标注，同 `_inject_report_note` 通路）。
- `backend/tools/collab_tools.py`：`ask_peer`（async）/`answer_peer`/`task_block`/`escalate` 四工具 + `wire_child_collab(child, user_content, messenger, task_id)`（SubagentRunner 构造 child 后动态注册 + profile 白名单 + 协作约定 + 名册；report 旧行为逐字保留）。
- 观测事件：`TaskEventType.TASK_PEER_MESSAGE`（`task.peer_message`）/`TASK_ESCALATED`（`task.escalated`）（枚举 16→18）；`task.blocked` 共入 `snapshot_store` 观测分支（只推进 seq/时间，不改任务态/revision）；前端 `EVENT_TYPES` 白名单同步。
- 接线：`ChatDispatcher(SubagentMessagingMixin, AgentCollabMixin)`；`SubagentRunner(peer_messenger=...)`；`deliver_pending_context` 迁入 agent_collab 并扩展 peer inbox drain（subagent_runner 799→766 行满足棘轮）。

## 3. P1 群（room）模式

### 3.1 数据模型（迁移 v54/v55）

- `hive_rooms`（物化行：title/cwd/each/status/paused/last_clock/last_event_id/finished_at）— `backend/data/migrations/v54_hive_rooms.py`
- `hive_room_events`（**唯一真源** append-only：`event_id=e1,e2…` 逻辑时钟、`time`、`by`、`on_rev` CAS 基线、`kind`、`payload` JSON）
- `hive_seat_cursors`（座位唤醒游标：room_id/seat_id/told_event_id/updated_at）— `v55_hive_seat_cursors.py`

### 3.2 确定性投影（`backend/orchestration/hive/room_projection.py`）

`project_room(events)` 折叠规则（与到达顺序无关，按 event_id 数值序）：

1. 事件 kind：`open/seat/say/add/task/paused/trouble/review/afresh/finished`。
2. `task` 变更 CAS：`on_rev` 为空或等于当前 rev → 接受；否则 `_change_wins` 裁决：`done` 胜 / `done` 不回退 / 进度序 `open(0)<doing(1)=need(1)` / 同进度按**数值序号**后到胜；落选进 `task["others"]` 保留。
3. 接受 `doing`：从 `by=seat:<sid>`（或 payload.seat_id）取 assignee；携带 `dispatch_id` 时写座位 `last_dispatch_id`；**轮次预算**：每接受一次 doing `rounds+1`，达 `MAX_ROOM_ROUNDS=60` 置 `round_budget_exhausted`。
4. `say(by="user")` 清零 rounds；`trouble(seat+task)` 记 `tried` 且正在 doing 该任务 → 放回 open；`review`（seat+summary 合法）置 `review_complete`；`afresh` 清座位 `last_dispatch_id` 并记 `afresh_event`。
5. 任何被接受的 `add`/`task`（含 trouble 放回）作废 `finished` 与 `review_complete`。
6. `finished` 仅当「有任务且全 done **且** 最近一次任务改动之后有复核」时生效。

### 3.3 座位与派活规则（`room_names.py` / `room_scheduler.py`，纯函数）

- 座位命名：蜜源植物主题池（苜蓿/洋槐/椴树…24 个），同群不重名，超池补「蜂N」；座位 id `s1..sN`。
- `ready_task_ids`（open 且 needs 全 done；悬空依赖永不就绪）/`idle_seat_ids`；
- `suggest_next(view, offered, named)`：offer（每人一次，`for_seat` 只给指定座位，tried 跳过）→ 全员看过点名一次（named）→ None；`paused/finished/round_budget_exhausted` 停；`no_offer_reason` 给出确定性原因（finished/paused/round_budget_exhausted/no_ready_task/no_idle_seat/exhausted）。
- 唤醒：`pending_wakes(view, told)`（user 发言唤醒 to/全体；任何人 @定向 → mention；**Agent 全员发言不叫醒**；未读>12 记 `omitted`）；`build_wake_text(view, seat, told)` 按最新群状态生成（未读 + 可认领任务）。

### 3.4 服务与 REST（`room_store.py` / `room_service.py` / `backend/api/hive_routes.py`）

`HiveRoomService`：`open_room/say/add_task/change_task/set_paused/trouble/review/afresh/finish/view/list_rooms/suggest_next/wakes/ack_wake/events`。要点：

- `add_task`：needs 必须引用已存在任务且成环校验（复用 `topology.build_waves`）；显式 `task_id` 必须匹配 `[A-Za-z0-9][A-Za-z0-9_-]{0,59}`（避免 dispatcher `_TASK_ID_RE` 静默改名）；**each 群**自动展开：每座位副本 `{tid}-{sid}`（for_seat 锁定、副本间无依赖）+ 合成任务（id=`tid`，needs=全部副本，for_seat=第一人，标题 `合成：…`）；each 群禁显式 `for_seat`。
- `finish` 被忽略时视图不变（工具层带 note）；`_sync_finished_flags` 同步 hive_rooms.status/finished_at。
- `ack_wake(room_id, seat, event_id=None)` 默认推进到当前 rev（dispatch 工具传派发开始时的 rev）。
- REST（挂 `/api/v1`，`backend/main.py`）：`POST/GET /hive/rooms`、`GET /hive/rooms/{id}`、`GET /hive/rooms/{id}/events?after_event_id=`（增量读口）、`POST .../say|tasks|tasks/{tid}/change|pause|trouble|afresh|review|finish`、`GET .../wakes`、`POST .../wakes/{seat}/ack`、`GET .../next-offer`；`ValueError`→400、`room_not_found`→404。

## 4. conductor 工具面（`backend/tools/hive_tools.py` + `hive_dispatch_tool.py`）

`register_hive_tools(agent, dispatcher=None)` 在 `legacy_routes` multi 模式动态注册（与 `dispatch_subagents`/`send_message` 同门，含 profile 白名单）：

- 同步/只读：`hive_room_open/view/add_task/task_change/next_offer/review/say/finish/wakes`（变更类 WRITE_LOCAL，view/next_offer/wakes 为 READ）；`format_room_summary(view)` 紧凑摘要。
- 异步派发：`hive_room_dispatch_next(room_id, offered?, named?)` —— `suggest_next` → `change_task(doing, CAS on_rev, dispatch_id=room-<tid>-<rev>)` → `dispatcher.dispatch(task_id=dispatch_id)` → 成功 `change_task(done)` 附摘要（report 优先→output→聚合）+ `ack_wake(seat, wake_basis=派发前 rev)`；失败/异常 `trouble(seat, task)`（任务放回 + tried → 自动换座）；CAS 落选返回 `conflict` 不派发；无报价返回 `none + reason`。
- `build_room_task_goal` 上下文块（按需前置）：`【座位重启（afresh）】`（群最近 ≤5 条发言重建）、`【上游任务结果】`（needs 已 done 的 report.summary —— needs 即信息流，each 合成靠它汇集答案）、`【你（座位）在本群此前的产出】`（该座位最近 ≤3 个 done 摘要，跨 run 延续）；同 run 内另经 `last_dispatch_id → followup_of` 继承子代理对话历史。

## 5. 群协作页 `/hive`（前端）

- `electron/commandRoutes/hive.ts` 12 条 `hive_room_*` IPC（`ipc-manifest.json` 同步再生）+ `src/shared/api/hiveClient.ts` + `src/entities/hive/hiveRoomStore.ts`（Zustand：列表/当前群/动作 + `parseHiveSeats`）。
- `src/pages/HiveRooms.tsx`（群列表 + 总览统计条「进行中/已暂停/已收口」+ 开群表单含 each 勾选 + 选中群 5s 自动刷新）与 `src/widgets/hive/HiveRoomBoard.tsx`（成员/任务板 开始·完成·放回/发言/复核/收口/派活建议/暂停）。
- 侧栏「群协作」（Hexagon，`sidebar.nav.hive`）；i18n `locales/{zh,en}/hive.ts`（`hive.*` 45 键）。

## 6. 测试与门禁

- 后端：`test_agent_collab_messaging`(11)、`test_agent_collab_escalation`(8)、`test_collab_tools`(10)、`test_subagent_runner_collab`(4)、`test_hive_migration`(2)、`test_hive_room_projection`(15)、`test_hive_room_scheduler`(14)、`test_hive_room_service`(16)、`test_hive_routes_api`(6)、`test_hive_tools`(17)；`test_orch_events` 枚举 16→18、`test_schema_migrations` 金标 v54/v55。
- 前端：`hiveRoomStore.test.ts`、`HiveRooms.test.tsx`（含 5s 轮询假时钟用例）；守卫（navLabels.i18n / noNativeDialogs / tailwind×2 / ipc-contract）全过。
- 审查修复（PR #4046 d79b140f9）：CAS 同进度改数值序比较；wake ack 只推进到派发基线（运行期间新消息不被吞）；显式 task_id 合法形状校验；block「同类」措辞对齐。

## 7. 边界与后续

- 未做（方案 P2 可选项）：跨会话 peers（wait 让步语义）、feed epoch/跨设备 `@host`、独立「蜂巢总览页」（现为 /hive 统计条）、TS 侧第二份投影（UI 直接消费服务端视图，无离线投影需求）、resting 静态态。
- 座位的「会话」语义以任务级上下文延续建模（followup_of + 产出注入 + afresh 重建），非持久化常驻 Agent 进程。
