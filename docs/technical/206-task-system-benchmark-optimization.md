# 任务系统对标优化（定时 / 闲时 / 后台 / 目标）

- **完成日期**：2026-12-10（批次 1、2、3A/3B/3C/3D 全部双分支合并）
- **范围**：`backend/` 任务调度内核、`electron/` 通知与 IPC、`src/` 任务中心与诊断 UI
- **调研对象**：`/home/fz/project/agent` 下 8 个项目 —— hermes-agent、openclaw、opencode、claw-code、deepseek-harness、minimax-code、ZCode、pi
- **前置状态**：此前的 Phase 0–3 已交付槽位账本（v31）、SQL 认领 + 租约、多实例 leader lease（v35）、闲时公平轮转与优先级（v33）、JobRegistry 输出环与 stalled、GOAL 双熔断 + 每 5 轮审计 + active-seconds 预算 + 重启回退 PAUSED。

---

## 1. 背景与目标

对标 8 个 agent 项目后确认：sage 任务体系与业界差距不再是「有没有」，而集中在五类：

| 差距类别 | 具体表现 |
|---|---|
| 可靠性语义 | 多实例写入不同步、失主后无法重新接管、作业重启后静默消失、目标轮次缺少 CAS 对齐 |
| 调度公平与资源感知 | 严格优先级无 aging、RESOURCE 条件空壳、无容量组/保底、无单次预算 |
| 无人值守隔离 | 闲时轮无工具隔离，可递归派生任务；用户 Stop 无级联 |
| 可观测出口 | leader、stalled、输出环、等待原因、missed 槽位等数据存在但 UI/API 未消费 |
| 状态与原因词汇 | 多套状态枚举并存，关闭原因不可机器路由；前端状态覆盖落后于后端 |

按「正确性 → 公平与告知 → 深度能力」三个批次收口，每批独立合并、独立验证，main 与 `release/win7` 双分支保持功能对齐（cherry-pick + py38/pydantic 1.x 适配，迁移编号按分支实值独立核对）。

---

## 2. 参考实现速览（与 sage 最相关的机制）

| 主题 | 最值得借鉴的实现 | 关键机制 |
|---|---|---|
| 定时 | hermes-agent | 自然语言 schedule 解析；per-job IANA 时区 + DST fold 双候选；`pending_slot` 窗口 + 执行账本双去重；失败事故签名去重 |
| 定时 | openclaw | 稳定抖动 `sha256(jobId)`；有界启动补跑；30s→1h 退避阶梯；失败告警冷却 |
| 定时 | deepseek-harness / opencode | latest-only catch-up；SQLite leader lease（每 tick 重新 claim） |
| 闲时 | ZCode | 服务端低峰票据 + 队列位次；闲时轮工具隔离；claim stale 回收；时间盒续跑 |
| 闲时 | openclaw / deepseek / minimax | 三档优先级 + 有界抢占；容量组 + 不可借用预留槽；内容 digest 合并；Goal 让位用户工作 |
| 后台 | deepseek-harness / ZCode | 绝对字节 offset 环 + pull pump + spill；进度式 stall 时钟 + 排除假心跳；`notified` claim |
| 后台 | minimax-code / hermes-agent / claw-code | `lost` 终态 + 启动按 owner 活性对账；PID + 内核启动时间双因子重挂；LaneFreshness 四态 |
| 目标 | minimax-code | settlement pipeline + epoch CAS；双 no-progress 计数器；关闭式 reason 目录；active-time 预算 |
| 目标 | ZCode / deepseek / hermes | verifier 生命周期 = 迭代边界；active-run heartbeat；revision CAS + Ralph 有界 handoff；WAIT barrier 不耗轮预算；确定性 quality gate 先于 LLM judge |

---

## 3. 分域交付

### 3.1 定时任务（S1–S10）

| 编号 | 问题 | 交付 | 批次 |
|---|---|---|---|
| S1 | follower 写入不感知、失主后无法重新接管 | leader 侧 5s 定义同步线程；失主 `pause()` 而非 shutdown 并重建 watcher；降级统一停/重启全部 leader-only 服务；`/scheduled/leader` 接入 IPC 与诊断面板 | 1A |
| S2 | misfire 策略不可配置；启动期 missed 一次性任务被记 failed | per-task `MisfirePolicy` 覆盖字段落库；启动期 missed one-shot 统一 `record_terminal(STATUS_MISSED)`；latest-only catch-up 折叠为一次执行并记 `missed ×N` | 1A |
| S3 | 整点任务集中触发、启动风暴 | minute=0 的 cron 按 `sha256(task_id) % stagger_window` 稳定抖动（默认 5min）；启动补跑有界 | 1A |
| S4 | 租约固定 900s 不续约 | 执行期间 60s `heartbeat_lease` 续约；崩溃恢复由 `recover_interrupted_scheduled_tasks` 兜底 | 1A |
| S5 | `run_now` 不检查 enabled、无 single-flight | 手动触发写独立 `manual:` 槽位台账，不改 `next_run/run_count`；进程内 + SQL 双 single-flight | 1A |
| S6 | `missed/expired` 前端不可见 | 类型与状态映射扩展；`TaskOut` 暴露退避挂起字段；诊断面板 missed/expired 分支与错误/耗时列 | 2A |
| S7 | 连续失败每 tick 重复推送通知 | 按 `(task_id, 归一化错误签名)` 聚合 incident（detected/alerted/resolved），首次告警 + 冷却期 + 24h 再提醒 | 2A |
| S8 | 只能提交结构化 cron/at | 纯函数 `parse_schedule`：`every monday 9am` / `weekdays at 9am` / `in 30m` / ISO / 5 段 cron；相对时间由服务端时钟锚定 | 2A |
| S9 | 仅调度器本地时区，无 DST 处理 | `scheduled_tasks.timezone`（IANA/`local`/`UTC`，None=存量行为）；next_run 墙钟语义（fall-back 取更早 fold=0、spring-forward 跳过，64 次上限）；CronTrigger/API/工具/丢槽补算全链路透传 | 3A |
| S10 | occurrence 无周期清理 | `OccurrenceRetentionPolicy`（30 天 / 5000 行 / 1440min，env 可配）；`prune_over_limit` 仅清终态；leader 侧 interval 作业 + 启动清理一次 | 3A |

### 3.2 闲时任务（O1–O12）

| 编号 | 问题 | 交付 | 批次 |
|---|---|---|---|
| O1 | 运行中无 lease，卡死要等重启 | `claimed_at/claim_owner/lease_expires_at`；tick 回收过期 claim 回 QUEUED（10min stale，不消耗重试） | 1B |
| O2 | RESOURCE 条件空壳 | 可选 psutil 资源门（CPU/内存/磁盘水位）；缺失时保守放行 + 诊断警告 | 1B |
| O3 | 无单次时间/token 预算 | `max_runtime_seconds/max_tokens`；超限 requeue 续跑并展示已用预算，连续超限才失败 | 1B |
| O4 | 上限/去重可绕过、非原子 | 统一 `create_or_touch` 事务（`BEGIN IMMEDIATE` 内查在飞 → 查上限 → create/update） | 1B |
| O5 | 闲时轮可递归派生任务 | 执行上下文注入 `is_off_peak_turn`，工具层拒绝创建定时/闲时/后台/子代理任务 | 1B |
| O6 | 同批串行 await 且阻塞 goal 扫描 | goal 扫描先于 off-peak dispatch；同批受预算/资源门约束并发 | 1B |
| O7 | 严格优先级无 aging | 排序键 `created_at + (priority 差) × 15s` 有界 head start | 2A |
| O8 | RUNNING 不可取消 | 调度器保存 asyncio task handle；`POST /off-peak/{id}/cancel` 协作取消 → CANCELLED 并级联子作业 | 2A |
| O9 | 推迟/退避不告知 | `wait_reason ∈ idle_required/resource/priority/backoff/session_busy` + `next_eligible_at` 暴露到任务行/卡片；终态通知附 `result_session_id` 深链 | 2A |
| O10 | 各后台队列无总预算与保底 | 容量组：`background_total` 总预算 + evolution/heavy、off-peak、review、memory-extraction 预留槽，预留不可被兄弟借用 | 2B |
| O11 | 去重只覆盖 QUEUED 同 session+title | `dedupe_key = sha256(session_id + 规范化 prompt)`；RUNNING 命中观察者合并，QUEUED 命中最新胜 | 3B |
| O12 | 失败不区分 permanent/transient | 保守分型（AUTH_FAILED/PermissionError → permanent 直接终态）；transient 退避耗尽进 `dead_letter`；`POST /off-peak/{id}/requeue` 全量重置 | 3B |

### 3.3 后台任务（J1–J11）

| 编号 | 问题 | 交付 | 批次 |
|---|---|---|---|
| J1 | 快照 `started_at` 每次填当前时间 | 返回真实登记时间（保留 monotonic elapsed）+ 单测 | 1C |
| J2 | 输出环只有尾部 50 行快照 | 绝对字节 offset 环：`GET /jobs/{id}/output?offset=` 返回 `{lines, next_offset, lossy}`；溢出写私有 spill 文件；UI 尾窗轮询（批次 2E 接通 JobOutputDrawer） | 1C |
| J3 | 作业不持久化，重启静默消失 | `background_jobs` 表；启动按 boot_id/owner 活性把残留 RUNNING 置 `lost` 并保留输出尾；完成事件入 outbox 跨重启不丢 | 1C |
| J4 | stalled 只看 token 增量，慢响应误报 | 进度信号升级为真实事件（工具 start/end、model request/response、显式 `record_progress`）；stall 细分 `no_progress/transport_dead` 并标注来源；指数退避提醒 | 1C |
| J5 | 取消直接 KILLED 无过程态 | `running → stopping → cancelled/killed` + `cause ∈ caller/teardown/timeout`；first-wins settlement，teardown 不投递完成通知 | 1C |
| J6 | 完成通知与输出读取可能重复送达 | `JobRegistry.claim_notification` 保证通知与读取只送达一次 | 2B |
| J7 | 会话 Stop 不级联 off-peak/子代理 | Stop 级联深停（`cancel_session_tasks`，先子后父）+ 15s `suppress_owner` 抑制窗口 | 2B |
| J8 | off-peak/evolution 执行无作业视图 | off-peak 执行登记为 Job（`_register_off_peak_job`/`_settle_off_peak_job`），统一进度/取消/通知 | 2B |
| J9 | 每 owner 无串行 lane 与组预算 | `JobRegistry` 每 owner 串行 lane + 组预算（默认 3），同 owner 串行、跨 owner 并行 | 2C |
| J10 | 进程型作业无重挂能力 | `process_start_token(pid)`（Linux boot_id+starttime / macOS lstart / Windows wmic）+ `host_pid_alive` + `classify_process_fate` 三态（gone/running/reused）；`adopt_from_row` 恢复存活行、`reconcile_adopted` 只结算 adopted、发信号前复验 fate（PID 复用防御） | 3C |
| J11 | UI 看不到 stalled | `jobs_list?stalled=` 接 command route 与 `jobsApi.list`；任务卡 stalled 徽章（no_progress/transport_dead 文案，i18n zh/en） | 3C |

### 3.4 目标任务（G1–G15）

| 编号 | 问题 | 交付 | 批次 |
|---|---|---|---|
| G1 | 轮次执行无 revision/epoch CAS | `revision`（编辑/pause/resume/预算变更 +1）+ `boot_id`；每轮捕获 `(goal_id, revision, boot_id)`，结算前 CAS 校验，旧写回丢弃；重启 RUNNING → `PAUSED(restart)` | 1D |
| G2 | `stop_on_failure` 未接线、预算耗尽原因笼统 | `stop_on_failure=true` 首轮失败即终止；预算耗尽按维度写 `round_limit/token_budget/time_budget` | 1D |
| G3 | block/pause 原因不可机器路由 | 关闭式 `GoalReasonCode` 目录，所有 block/pause 写 `status_reason = {code, detail}` | 1D |
| G4 | 前端缺 `blocked/disarmed`，未知态目标消失 | 前端类型补 8 态 + 任务中心映射 + 详情页 block/resume 动作 | 1D |
| G5 | `goal_execution_rounds` 表空置 | 每轮 `round_no/status/started_at/ended_at/tokens/verifier_verdict/plan_revision/error` 落表；JSON rounds 保留为投影；`GET /{goal_id}/rounds` 回看 | 1D |
| G6 | 无进展只有单一信号 | 双计数器：`reply_fingerprint_streak` 与 `tool_activity_streak`，阈值独立不相加，显式用户 turn 重置 | 2D |
| G7 | verifier 单次否决、相同缺口无限再审 | verifier 生命周期 `verifier_source ∈ {llm,heuristic,failed}`；`blocked_checks` 排序哈希指纹连续 3 轮 → `VERIFIER_IMPOSSIBLE`；坏 JSON fail-open、失败且无 `next_action` fail-closed | 2D |
| G8 | 缺确定性完成门 | `Goal.quality_gates` 每轮在 LLM verifier 前顺序执行（shell + 超时 kill），首个失败短路、输出尾部回注 `[质量门禁]`；按轮次账本无状态推导连续失败，达 `max_attempts` 自动阻塞（`GATE_FAILED`） | 2D |
| G9 | 等待后台作业无独立语义 | `WAITING` 相位 + `wait_on ∈ job/session/pid/seconds/delegation`；等待不消耗轮预算，事件到达或超时唤醒；仅真实后台作业运行时可 wait；重启归一 PAUSED | 2D |
| G10 | 目标每轮重新规划不留版本 | `goal_plan_revisions` 每轮落计划，`GET /plan/revisions` 只读回看；详情页「计划演进」卡片懒加载 | 2D |
| G11 | 轮中崩溃丢失当前轮时长 | 执行轮开始/每 30s 写 `goal_execution_rounds.heartbeat_at`；`settle_interrupted_rounds(cap=3600)` 按 `completed = max(started, min(heartbeat, started+cap))` 结算，幂等回填账本与 rounds JSON | 3D |
| G12 | 配额/限流被当普通失败熔断 | `USAGE_LIMITED` + `recoverable_at`；`mark_usage_limited`（仅 running，revision CAS）；到期自动回 PENDING；时长夹紧 60s–6h；同因熔断对其断点 | 3D |
| G13 | 完成度粒度粗 | `Checkpoint.weight`（非有限/非正归一 1.0）；`verify_all` progress = passed_weight / total_weight；停滞 6h 且 24h 未提醒推 `goal_progress` 通知（outbox 去抖） | 3D |
| G14 | 续跑总是同会话堆上下文 | `fresh_context` 模式：每轮以不可变 objective + 检查点（前 7）+ 上一轮结构化 handoff（status/summary/evidence/nextSteps/blocker，300 字截断）重建上下文 | 3D |
| G15 | goal mutation 无幂等凭据 | `execute_with_receipt(_async)`：`operation_fingerprint = sha256(canonical JSON)`，预占 INSERT OR IGNORE → 执行 → 回填；命中优先级 `goal-rebound > operation-conflict > operation-in-progress`；24h TTL 惰性 prune | 3D |

### 3.5 跨域（X1–X4）

| 编号 | 内容 | 批次 |
|---|---|---|
| X1 | 统一状态词表与原因目录：`queued/running/stopping/waiting/paused/blocked/completed/failed/cancelled/lost/missed/expired` 单一映射层；前端类型与后端枚举严格对齐 | 1E |
| X2 | 通知可靠性：outbox 同键「最新事件 + 历史」保留；`drain_outbox` 按 kind 分配预算；todo/健康/编排通知迁入 outbox 获 ack 语义；quiet hours 从 Electron 下沉为共享策略（后端标注「静默中」） | 2A + 2E |
| X3 | 可观测出口补齐：leader/lease/stalled/输出/等待原因/goal revision/rounds/missed 全部接入诊断面板与任务中心；`tasks/health` 聚合视图；任务中心动作矩阵（off-peak/job 可点击/可取消） | 2E |
| X4 | 任务中心轮询空窗修复：按来源固定节奏刷新 + 失败增量提示，纯 failed 条目不再永不出现 | 1E |

---

## 4. 迁移版本一览（main 与 release/win7 独立计数，各批次均同号）

| 版本 | 名称 | 内容 |
|---|---|---|
| v36 | `task_system_reliability` | scheduled misfire 覆盖、off-peak claim/预算列、`background_jobs` 表、goal `revision/boot_id/status_reason` |
| v37 | `goal_verifier_plan_revisions` | `goal_execution_rounds` verifier 5 列 + `goal_plan_revisions` 表 |
| v38 | `capacity_groups` | `capacity_group_specs` + `capacity_leases` |
| v39 | `goal_wait_quality_gates` | `autonomous_goals` 增 `quality_gates` / `wait_on` |
| v40 | `notification_outbox_history` | outbox 事件历史 |
| v41 | `scheduled_task_timezone` | `scheduled_tasks.timezone` |
| v42 | `off_peak_dedupe_failure_kind` | `off_peak_tasks` 增 `dedupe_key` / `failure_kind`（含存量回填与索引） |
| v44 | `background_jobs_process_identity` | `background_jobs` 增 `pid` / `proc_start_token`（v43 属其他特性的 `agent_deliveries`，非本方案） |
| v45 | `goal_runtime_identity` | `autonomous_goals` 增 `recoverable_at/progress_updated_at/progress_reminded_at/fresh_context`；`goal_execution_rounds` 增 `heartbeat_at` |

---

## 5. 验收结果

| 域 | 验收指标（已达成） |
|---|---|
| 定时 | leader 切换期间同一槽位重复执行 0 次；missed/expired 在任务页与任务中心可见；重启补跑有界；手动触发不改变原计划节奏；follower 新建任务在一个同步周期内生效；per-job 时区与 DST 双候选正确 |
| 闲时 | 进程卡死后 ≤1 tick 回收；资源高压时 HEAVY 不启动且不计重试；超预算续跑而非失败；闲时轮内无法创建新任务；off-peak 不再阻塞同轮 goal；dead-letter 可 requeue |
| 后台 | 重启后原 RUNNING 作业显示 `lost` 而非消失；输出可按 offset 增量读取；stalled 仅在真实无进展出现且提醒退避；取消有 stopping 过程且 cause 可区分；Stop 后 15s 内无级联作业、无通知风暴；进程型作业按双因子重挂 |
| 目标 | 重启后 `PAUSED(restart)` 且需显式恢复；并发编辑/暂停后旧写回被 CAS 拒绝；`stop_on_failure` 生效；轮次账本可回看；verifier 重复缺口触发熔断；计划可按 revision 回看；配额受限到期自动恢复；幂等回执拒绝重复操作 |
| 跨域 | 任务中心所有状态可见、无轮询空窗；诊断面板展示 leader/lease/stalled/等待原因；同一事件完成后通知与读取只送达一次 |

---

## 6. 合并记录（双分支）

| 批次 | main PR | release/win7 PR |
|---|---|---|
| 批次 1（P0 可靠性） | #3563 | #3574 |
| 批次 2A（S6–S8 / O7–O9） | #3579 | 随批次合并同步 |
| 批次 2B（O10 / J6–J8 / G6–G7 / G10） | #3582 | #3585 |
| 批次 2CD（J9 / G8–G9） | #3593 | #3601 |
| 批次 2E（X2 剩余 / X3 / 动作矩阵） | #3611 | #3613 |
| 批次 3A（S9–S10） | #3619 | #3623 |
| 批次 3B（O11–O12） | #3629 | #3631 |
| 批次 3C（J10–J11） | #3639 | #3647 |
| 批次 3D（G11–G15） | #3651 | #3654 |

---

## 7. 维护约定

- **双分支同步**：新功能先合 main，随后 cherry-pick 到 `release/win7` 并做 py38 / pydantic 1.x 适配；迁移编号两分支独立核对（本方案所有迁移恰好同号，但后续特性不保证）。
- **原因码与状态词表**：新增 pause/block 场景必须登记到 `GoalReasonCode` / 状态映射层，前后端同步枚举，避免回到自然语言 `last_error`。
- **通知通道**：任务类通知统一走 outbox（含历史、按 kind 预算、quiet hours 标注）；审批类通知不走该通道。
- **架构棘轮**：改动大文件需核对 `architecture-baseline.json`（按 `content.split('\n').length` 口径，两分支独立基线）。
