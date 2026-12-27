# 多智能体协作与蜂巢模式方案建议（对标 /home/fz/project/agent）

> 调研对象：`/home/fz/project/agent/` 下 claw-code、deepseek-harness、dsh-Go、hermes-agent、hindsight、mem0、minimax-code、openclaw、opencode、pi、ZCode
> 核心参照：**dsh-Go `docs/design/agent-hive.md`（"蜂巢"，唯一完整的 agent 群协作设计）**
> 关联计划：`docs/plans/2026-12-26_orchestration-subagent-reliability.md`（会话 f62999e2 复盘修复项，本文 P0 以其 M1–M11 为前提）

## 1. 背景与目标

sage 现有编排是**单中心父子编排**：conductor 一个主控 + 若干一次性子代理，通信只有 1:1 父子两条腿——conductor `send_message`（steer/queue）下发、子代理 `report` 上收（P2-S），子代理之间不能说话，没有群/房间概念，任务板 `TaskBoard.claim` 只在调度器内部用，跨会话、跨设备协作完全缺失（详见 §3）。

参考项目中，dsh-Go 的"蜂巢"给出了一个**去中心、无总管 Agent** 的完整多智能体协作模型：Agent 之间平等提问/留言、进群一起做一件事、人（手机/桌面）是群里的一员可随时插手；且其主机只做**确定性**的事（投影、派发、催办、唤醒、去重），凡需判断的都交回 Agent。其余项目各有单项亮点：deepseek-harness 的树内直连消息 + 共享任务板、hermes 的 kanban 状态机与评审闭环、ZCode 的 escalate 与运行中修订、openclaw 的 swarm 收集器与 yield 交接、minimax 的 producer/verifier 双态。

目标：在不推翻现有 chat-native 编排的前提下，给出 sage 从"父子编排"演进到"可选的群协作（蜂巢）模式"的分阶段方案。遵循项目既有形态偏好：**对话驱动**（说句话开群/进群）、**编排驱动**（复用 ChatDispatcher / orch_events / orch_tasks 底座）、**软硬门禁**（认领 CAS + 轮次/提问预算）、**双轨存储**（事件记录 + 物化投影）。

## 2. 参考项目机制速览

| 项目 | 机制 | 一句话 | 关键路径 |
|---|---|---|---|
| **dsh-Go** | 蜂巢（流/交谈/设备/群/界面五层） | 流=单写者 append-only + epoch/after/ack；交谈=提问树 + wait 让步 + 回答「第一行结论」；群=记录 + 确定性投影、无锁 CAS 裁决、座位=会话 | `dsh-Go/docs/design/agent-hive.md`、`runtime/agent-host/lib/{hive,agents}/{feed,node,peers,rooms,room-view,room-sync}.js` |
| deepseek-harness | Agent Teams = subagent 树 | 同一 Session 及后代即一支 Team，`send_message` 可在树内跨分支直达；共享任务板 CAS revision + DAG | `packages/team/agent-team/src/{task-board,task-graph}.ts`、`.agents/notes/implemented/architecture/2026-10-15-agent-teams-as-subagents.zh.md` |
| hermes-agent | Kanban 多 worker | 状态机 `triage/todo/ready/running/blocked/review/done` + typed block 升级 + 评审路由回原实现者 | `tools/kanban_tools.py`、`hermes_cli/kanban_db.py` |
| openclaw | Swarm 收集器 / announce+yield | `sessions_spawn({collect,groupId,outputSchema})` 结构化收束；完成投递去重 + yield 交接 | `docs/tools/swarm.md`、`docs/tools/subagents/announce.md` |
| claw-code | TaskPacket + PolicyEngine | 任务契约（acceptance/recovery_policy）+ 条件→动作策略（Retry/Escalate/RequireApprovalToken） | `rust/crates/runtime/src/{task_packet,policy_engine}.rs` |
| ZCode | Workflow + escalate | 运行中 `AmendWorkflow` 修订；子→主 `escalate(question)` 有 3 次预算 | `docs/design/v2/workflow-script.md`、`packages/contracts/src/tools/escalate.ts` |
| minimax-code | Team Plan | 任务带 `dependsOn/assignedTo`，状态含 `producing/verifying`，`deliverable.md` 收口 | `packages/local-runtime/src/team/api.ts` |
| opencode | 永远后台的 subagent | 立即返回 sessionID，完成后 `<background-result>` 唤醒父会话；Job 所有权支撑重启恢复 | `packages/core/src/session/{execution/subagent-report,background}.ts` |
| pi | Session Lanes | 一个 session 挂多条并行 lane 共享历史，单写者持久化 | `packages/agent/docs/harness-v2.md` |

## 3. sage 现状与差距

| 维度 | 现状（代码确认） | 差距 |
|---|---|---|
| conductor ↔ 子代理 | 父子 1:1 完整：`send_message(steer/queue)` → `orch_context_messages`；子代理 `report` → `task.reported`（`subagent_messaging.py`、`report_tool.py`） | **无对等互通**：子代理不能互相问/答，`dispatch_subagents` 派出的 worker 之间无通道 |
| 任务板 | `orch_tasks`（依赖/复合主键）+ `TaskBoard.claim` CAS 租约 + 自动续跑（v47、`task_board.py`）+ `GET /orch/runs/{id}/board` | claim 仅调度器内部用；**无 Agent 可用的 take/step/done/drop**；无 `blocked(kind)` 语义；无评审回流状态 |
| 群 / 房间 | 无 | `orch_plan_teams`/`team_registry.py` 只是静态分组，不是协作空间 |
| 唤醒 / 调度 | 容量池（全局 12/run 24）、stall 守护、pause_state、`wake_scheduler`（唤醒预算 3） | 任务级完整；**无 Agent 级休眠-唤醒会话**、无 wake/passed 语义、无按座位的任务板增量 |
| 权限 | P2-U 快照钉死 + 仅收紧交集 + 审批租约（`permission_snapshot.py`） | 完整；缺"群内成员权限仍由各自会话决定、消息不携带权限"的显式约束与审计 |
| 评审 / 验证 | `task_review.py` 任务级 reviewer；`_run_plan_verification` 计划级（FAIL 目前仅附注，见可靠性方案 A5） | 缺"整体复核通过才 finished"的群级收口；缺验证证据账本表 |
| 事件流 | `orch_events`（run-events，EventHub replay + SSE/NDJSON） | run-scoped 单向只读；**无断线续传游标/epoch、无跨 run 共享流、无消息寻址** |
| 跨会话 / 跨设备 | 无（`session_reference.py` 只是 planner 的会话指针） | 全部缺失（本方案列为 P2 可选项） |
| 双轨 | chat_dispatcher 新轨 + orchestration_router lane/team 旧轨并存 | 先收敛再谈群模式，否则投影有两份事实源 |

## 4. 目标形态：sage 蜂巢模式设计

### 4.1 从 dsh-Go 提炼的核心原则（移植清单）

1. **群是记录 + 确定性投影**：群"是什么"由成员写下的事件记录按固定规则算出，与到达顺序无关；主机只做不花模型额度的事（投影、派发、保留、催办一次、超时放回、唤醒、去重）。——映射 sage：`orch_events` + 纯函数 projector，前后端各一份实现，用 conformance 录像（仿 `room_conformance.json`）保证一致。
2. **座位（seat）是会话，不是 Agent**：同名 Agent 可占多席；座位记住自己的会话、重启/休眠后接着原上下文；睡着的座位仍列在成员面板。sage 已有"任务→会话上下文"基础（`orch_task_messages`、followup/retry 继承），需把"座位实体"提升为一等公民。
3. **消息不携带权限**：每个成员能动什么仍由它自己会话的权限快照决定（sage 已有 PermissionSnapshot），Agent 不能替人批准；需要人决定的事（permission/question）统一上报、谁先答算谁。
4. **无锁 CAS + 全序 + 落选保留**：每次改动写 `on: 上次 rev`；基于同一 rev 的两条分支按固定规则裁决（先看没做完、再看步数、再看先后），落选作为 `others` 保留不丢。避免 sage 式"写前 claim 但冲突即失败"的硬拒——群场景允许多余结果并存。
5. **唤醒语义区分 `wake`（该你动手）与 `passed`（你这一轮已过，offer 作废）**；唤醒正文在真正送达时按最新群状态生成，过期派活/复核直接作废；同批次同上下文的唤醒共用一份任务板。
6. **预算三层**：提问因果树 `root.spent`（单请求最多 20 次派生提问）、群轮次上限 60（人说话清零）、派发"每人一次 + 点名一次 + 失败转交记 `tried` 不再派同一人"。
7. **人是一等成员**：人说的话叫醒对应成员（Agent 对全员说话默认不叫醒）；人停下任何一个成员 → 整个群 paused；无人在场时不自转（重启后 resting）。
8. **回答约定**：消息第一行写结论（界面摘要就是这一行）；超过 4000 字截断并标明原字数，用 `read` 取全文——控制群里上下文膨胀。

### 4.2 分层与 sage 组件映射

| 蜂巢层 | dsh-Go | sage 对应物与改动方向 |
|---|---|---|
| 交谈 | peers（ask/answer/wait/read） | 扩展 `subagent_tool.py::send_message` 为 run 内任意寻址（树内直连，见 §5 P0-1）；P2 提升为跨会话 peers |
| 群 | room（记录+投影+任务板） | 新建 `backend/orchestration/hive/`（room.py 纯 reducer + room_service.py 存储/唤醒）；复用 `orch_events`/`orch_tasks` |
| 流 | feed（epoch/after/ack/x:k） | P2 把 `orch_events` 升级为带游标/epoch 的流（或新增按群/按会话的 feed 表），SSE 断线从 after 续读 |
| 设备之间 | @host 地址 + 手机中转 | P2 可选；sage 是单机 Electron 应用，默认不做 |
| 界面 | 蜂巢页/群页（谁在做什么 + 任务进度双卡） | 复用 `LaneBoard.tsx`/`TaskDependencyGraph.tsx`/`swimlaneModel.ts` 投影，新增群页双卡与成员面板 |

## 5. 技术方案（按优先级）

### P0 — 把现有编排的协作闭环打通（依托可靠性方案 M1–M11）

1. **树内对等消息**（对标 deepseek-harness tree-wide `send_message`、ZCode `RespondToCoordinator`）
   - `send_message` 增加 `from`（任意 task/conductor）与 `to`（conductor / 同 run 任一 task / 广播 `*`）；落 `orch_context_messages`，按 `(run, task, tool_call)` 幂等（沿用 P2-S 口径）。
   - 提问带因果栈：`parent_msg_id` + `root_id` + 每次请求派生提问计数（预算 20，超限返回正常结果而非错误，对齐 ZCode 配额耗尽语义）。
   - 工具面：子代理新增 `ask_peer(task_id, text, expect_reply?)`；conductor 保留 steer/queue；子→子消息默认 `queue` 语义注入对方下一迭代边界，不打断在途工具。
2. **任务板对外开放认领**（对标 hermes kanban、deepseek-harness 任务板、dsh-Go `work` 工具）
   - `TaskBoard` 暴露 Agent 侧动作：`take`（就绪且无主任务，CAS 复用 `claim_owner`）、`step`（进度）、`done(report{summary,changed,checks,remaining})`、`drop`、`block(kind=dependency|needs_input|capability|transient)`。
   - 状态机在可靠性方案 #7（`no_output`/`blocked`/`needs_review`）基础上加 hermes 式规则：同因重复 block 升级 `triage`/交回 conductor；`review_requests` 路由回原实现者（sage 已有 `task_review.py`，补"request_changes → 回到 doing"闭环）。
   - API：在 `GET /orch/runs/{id}/board` 旁增 `POST /orch/runs/{id}/tasks/{tid}/{take,done,drop,block}` 供人/前端手动代操作。
3. **escalate 升级通道**（对标 ZCode `escalate` + hermes typed block + 可靠性方案 #8）
   - 子代理遇"做不下去"用 `block(kind=capability)` / `escalate(question, options)` 上报；conductor 经 `ask_user_question` 向人请求最小权限变更；每次 ask 3 次预算。
4. **前置依赖**：可靠性方案的 M1（async 工具执行统一）、M2（依赖图校验修复）必须先落地——否则对等消息/认领都建在断链的依赖图上。

### P1 — 群（room）模式 MVP（蜂巢核心）

5. **room 事件记录 + 确定性投影**
   - 新表 `hive_rooms`（room_id、title、cwd、each、paused、finished_rev…）+ `hive_room_events`（`at:[logical_clock,node]`、`id`、`on: 上次 rev`、`by`、payload）；投影是纯函数 `project(events) -> {seats, board, messages, state}`，Python 侧 `room_projection.py` + 前端 TS 同规则实现，共用 conformance 录像测试（双实现一致性是本方案最大的测试风险点，先各写 1 份 fixture 集）。
   - 事件类型先取 dsh-Go 最小集：`open / seat / say / add(task) / task(change: open→doing→need→done) / paused / trouble / finished`。
   - 复用 **对话驱动**：用户说"开个群做 X"由 conductor（或新 `open_hive_room` 工具）创建；双轨存储 = 事件表（真源）+ `hive_rooms` 物化行（快照）。
6. **座位 = 会话**
   - `hive_seats`: room_id、seat_id、name（中文主题命名，仿 `room-names.js`）、agent_profile、session_id、cwd；绑定现有会话（沿用上下文），休眠/重启后接着原会话；真打不开才换新并在群里留 `afresh`。
   - 成员的权限仍由各自会话 PermissionSnapshot 决定；群消息**不携带**任何权限扩权。
7. **群任务板派发规则**（主机确定性逻辑，`backend/orchestration/hive/room_scheduler.py`）
   - "第一个可达成员"负责派活（单机即主进程）；空闲任务每次只给一个空闲成员看、每人一次（`passed` 集合）；`for` 指派的只留给指定者；全员看过且没人忙时点名一次，再不行留给人并写"停在…"；任一人 `done` 后清空 `passed` 让没接过的人重新看；`trouble` 记原因并 `letGo`、记 `tried` 不再派同一人。
   - `each` 模式（各想各的）：每人同一件事、互相看不到结果、全部答完由第一人合成结论——天然的"多方案投票/评审"载体。
   - `finished` 收口：全部任务 done 后请第一个可达成员**整体复核**，复核完成才写 `finished`；期间新增任务旧复核作废（对标可靠性方案 A5 的改良版）。
8. **唤醒与预算**
   - `wake_scheduler.py`（现有）扩展为按座位投递：wake/passed 语义、人说话定向/全员唤醒、Agent 全员发言默认不唤醒、`@成员` 定向唤醒、未读游标（`hive_seat_state.told`，投递失败回滚本批未读）。
   - 轮次上限 60 + 人说话清零；人停任一成员 → 整群 paused + `halt` 在途回合；重启后 resting 不自转。
   - 每轮唤醒给完整任务板，同批同上下文共用；连续修改按座位对比只回变化任务（避免每轮灌满上下文）。
9. **前端**：群页（输入框上方"谁在做什么 + 任务进度"双卡、成员面板、任务板手动 take/assign、对某成员定向发言）；蜂巢页/看板沿用 `LaneBoard` 三列 + `TaskDependencyGraph` DAG + 泳道（`swimlaneModel.ts` 已是确定性投影，加 room 区间即可）；群里只展示"当下"，历史由前端自己记（对齐 dsh-Go"主机只说当下"）。

### P2 — 流化与跨会话协作（可选、后置）

10. **feed 化**：`orch_events` 升级/新增流表，带 `epoch`（流身份）、`after` 断点、`ack`、`x:k` 键替换（慢读者只见最新有效值）；SSE 断线从 after 续读。
11. **跨会话 peers**：站在会话（而非 run）维度的 `peers/send/wait/read` 工具集——`wait`（≤150s）让步语义：先交出别人问你的、别人的提问、答案已齐的；不 wait 也可，轮末统一叫醒；未答在下一轮再递；回答 4000 字截断 + `read` 取全文；提问树 20 次预算 + 跨机借额（借一半、分账）。
12. **跨设备/跨主机**（远期，默认不做）：`@host` 地址、`to/<node>` 邮箱、能力协商 `features`、手机中转——sage 当前单机定位，仅当出现多机需求再做。

## 6. 涉及文件与模块

- 后端新建：`backend/orchestration/hive/{room_projection.py, room_service.py, room_scheduler.py, room_store.py}`；`backend/data/migrations/vXX_hive_rooms.py`
- 改造：`backend/orchestration/{task_board.py, subagent_messaging.py, chat_dispatcher.py, wake_scheduler.py, pause_state.py, topology.py}`；`backend/tools/{subagent_tool.py, report_tool.py}`（新增 `hive_*`/`work`/`ask_peer` 工具注册）；`backend/api/orch_board_routes.py`（take/done/drop/block）
- 事件：`backend/orchestration/events.py`（新增 room.* 事件类型 + 白名单/前端 reducer 枚举）
- 前端：`src/widgets/orchestration/`（HiveRoomPage、SeatPanel、RoomBoard）；`src/widgets/chat/progress/swimlaneModel.ts`（room 区间投影）；`LaneBoard.tsx` 复用
- 测试：`backend/tests/orchestration/hive/`（投影 pure-function 单测 + conformance 录像 + 派发规则场景测试，仿 `room-conformance` 录像 + 随机掐线场景）

## 7. 实施步骤（可独立验证的里程碑）

- [ ] M0 双轨收敛：确认 chat_dispatcher 轨为唯一事件/任务板事实源（旧 lane/team 轨冻结只读）
- [x] M1 树内对等消息（ask_peer/answer_peer 对等问答 + 同批名册 + 每 run 20 次提问预算 + 迟到回答注入；父子通道沿用既有 send_message/report）（#1，2026-12-26 Hive P0 落地）
- [x] M2a 子代理阻塞/升级（task_block typed block + 同因重复升级 + escalate 3 次预算 + conductor 系统通知 + canonical 观测事件 task.blocked/task.peer_message/task.escalated）（#2 agent 侧、#3；2026-12-26 落地）
- [ ] M2b 任务板 Agent 认领（take/step/done/drop）+ board API 代操作 + review 回流（顺延 P1 群模式）
- [x] M3 room 事件表（v54）+ `project_room()` 纯函数（乱序无关/CAS 裁决/落选保留）（#5 后端侧；2026-12-26 落地）；conformance 录像 + TS 双实现顺延群页 UI 迭代
- [x] M4a 座位事件 + 中文主题命名（蜜源植物池，同群不重名）+ 座位目录（#6 命名侧；2026-12-26 落地）
- [x] M4b 座位会话延续（dispatch_id → 座位 last_dispatch_id → 下次派发 followup_of 继承子代理历史；同 run 内；2026-12-26 P1-4 落地）
- [x] M4c 座位上下文延续（跨 run：goal 注入「座位在本群此前产出」≤3 条）+ afresh 重启语义（afresh 事件清 last_dispatch；下次派发注入「座位重启 + 群最近发言」重建；POST /hive/rooms/{id}/afresh）（2026-12-26 P1-7 落地）
- [x] M5a 群任务板派发规则纯函数（就绪/每人一次 offered/for 指派/点名一次/tried 跳过 + 确定性 suggest_next）（#7 规则侧；2026-12-26 落地）
- [x] M5c 派发控制器接线（hive_room_dispatch_next：suggest→子代理执行→task 事件回写 done/trouble 换座）+ 整体复核 finished（review 事件为收口门槛、任务变更作废复核）（2026-12-26 P1-3/P1-4 落地）
- [x] M5d each 模式执行（add_task 自动展开每座位副本 for_seat 锁定 + 合成任务 needs=全部副本 for_seat=第一人；build_room_task_goal 注入「上游任务结果」——needs 依赖升级为信息流）（2026-12-26 P1-6 落地）
- [x] M6a 轮次预算 60（doing 计轮 / 达 60 停派 round_budget_exhausted / user say 清零）（2026-12-26 P1-4 落地）
- [x] M6b 唤醒账本（pending_wakes：user 发言唤醒 to/全体、@定向 mention、Agent 全员发言不叫醒；未读>12 省略；v55 hive_seat_cursors + GET/POST wakes/ack + hive_room_wakes 工具；dispatch 成功 ack / 失败不推进=未读回滚）（2026-12-27 P1-8 落地；resting 静态态属 UI 概念未做）
- [x] M7a 对话侧 conductor 群工具（hive_room_open/view/add_task/task_change/next_offer/say/finish，multi 模式动态注册 + 摘要格式化）（#9 对话侧；2026-12-26 P1-2 落地）
- [x] M7b 群协作页 /hive（群列表+开群+视图板：成员/任务板开始-完成-放回/发言/复核/收口/派活建议；electron/commandRoutes/hive.ts 11 条 IPC + manifest 560；hiveClient/hiveRoomStore/HiveRoomBoard；zh/en hive 词典）（#9 前端侧；2026-12-26 P1-5 落地）
- [ ] M7 群页/蜂巢页 UI + 手动 take/assign/停下（#9）
- [ ] M8（P2）feed 化（epoch/after/ack/x:k）与跨会话 peers（wait 让步语义）
- [ ] 回归：以会话 f62999e2 的场景（分析仓库）改写为"开群 3 成员 + 认领 + 复核"集成测试，断言无零产出/错误前提

## 8. 风险评估与依赖

- **前置依赖**：可靠性方案 M1/M2（async 工具执行、依赖图修复）——不修复则对等消息/认领/级联全部建在漏底上。
- **双轨并存**：chat_dispatcher 与旧 orchestration_router 两套事实源必须先收敛，否则投影必须同时解读两份事件格式（M0）。
- **投影双实现漂移**：Python/TS 两份 reducer 必须靠 conformance 录像锁死（dsh-Go `room_conformance.json` 模式），否则前后端看到不同的群。
- **上下文成本**：群消息 + 任务板增量注入会被放大；沿用回答首行结论/4000 字截断/按座位增量 diff/已读游标四道闸。
- **不做（YAGNI）**：跨主机 P2P 与手机中转、飞书/IM 多 bot、Live2D 伙伴、朋友设备——sage 单机桌面定位下全部后置或不做；"各成员独立工作区"现阶段沿用 sage 现有 scratch/worktree 隔离 + "不同任务不碰同一文件"约定。
- **开放问题**：群是挂在单个会话内（多 run 共享一 group）还是独立于会话树（跨会话群）——建议 MVP 先做会话树内的群（低耦合），跨会话 peers 留给 P2。
