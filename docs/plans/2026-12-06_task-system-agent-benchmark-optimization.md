# Sage 任务系统对标优化方案（定时 / 闲时 / 后台 / 目标）

- **日期**：2026-12-06
- **状态**：已完成（批次 1、批次 2、批次 3A/3B/3C/3D 已全部双分支合并）
- **范围**：`backend/` 任务调度内核、`electron/` 通知与 IPC、`src/` 任务中心与诊断 UI
- **调研对象**：`/home/fz/project/agent` 下 8 个项目 —— hermes-agent、openclaw、opencode、claw-code、deepseek-harness、minimax-code、ZCode、pi
- **说明**：文中所引 `file:line` 均来自当前 checkout 的代码扫描结果；sage 侧事实已抽样复核。

---

## 1. 背景与目标

Sage 的任务体系（定时任务、闲时任务、后台作业、自主目标）已经具备完整骨架：槽位账本（v31）、SQL 认领 + 租约、多实例 leader lease（v35）、闲时公平轮转与优先级（v33）、JobRegistry 输出环与进度式 stalled、GOAL 双熔断 + 每 5 轮审计 + active-seconds 预算 + 重启回退 PAUSED。这些机制在上一轮 Phase 0–3 中已经落地。

本轮对 8 个 agent 项目的对标调研表明，sage 与业界实现的差距**不再是「有没有」**，而是集中在五类：

| 差距类别 | 具体表现 |
|---|---|
| 可靠性语义 | 多实例写入不同步、失主后无法重新接管、作业重启后静默消失、目标轮次与执行缺少 CAS 对齐 |
| 调度公平与资源感知 | 严格优先级无 aging、RESOURCE 条件是空壳、无容量组/保底、无单次预算 |
| 无人值守隔离 | 闲时轮无工具隔离，可能递归派生任务；用户 Stop 无级联 |
| 可观测出口 | leader、stalled、输出环、等待原因、missed 槽位等数据已存在但 UI/API 未消费 |
| 状态与原因词汇 | 5 套状态枚举并存，关闭原因不可机器路由；前端状态覆盖落后于后端 |

**目标**：以「正确性 → 公平与告知 → 深度能力」三个批次收口上述差距，每批可独立合并、独立验证，并与 `release/win7` 保持功能对齐（按项目双分支规则做 cherry-pick 适配）。

---

## 2. 调研方法

1. 对 8 个参考项目按四个主题（定时 / 闲时 / 后台 / 目标）做全仓关键词扫描 + 核心文件精读，输出机制清单与 `file:line`；
2. 对 sage 的对应子系统做只读盘点，输出数据模型、调度内核、API/IPC、可观测性、已知缺口；
3. 交叉比对后按 P0（正确性/数据一致性）、P1（公平性/用户可感知）、P2（深度能力）分级，并映射到 sage 的具体文件与迁移版本。

---

## 3. 参考实现速览（与 sage 最相关的机制）

| 主题 | 最值得借鉴的实现 | 关键机制 |
|---|---|---|
| 定时 | hermes-agent | 自然语言 schedule 解析；per-job IANA 时区 + DST fold 双候选；`pending_slot` 窗口 + 执行账本双去重；失败事故签名去重 |
| 定时 | openclaw | 稳定抖动 `sha256(jobId)`；有界启动补跑（5 个/5s + 溢出批次）；30s→1h 退避阶梯；失败告警冷却 |
| 定时 | deepseek-harness | latest-only catch-up；按 target session 批处理；投递 floor；inbox message identity 恢复 |
| 定时 | opencode | SQLite leader lease（每 tick 重新 claim）；run 派生幂等 ID |
| 闲时 | ZCode | 服务端低峰票据 + 队列位次；闲时轮工具隔离；claim stale 10min 回收；3h 时间盒续跑 |
| 闲时 | openclaw | 三档优先级 + 15s 有界抢占；容量组 + 不可借用预留槽；内存压力作为 idle 门 |
| 闲时 | deepseek-harness | 前台保留 reader 槽；后台最多 1 转换；内容 digest 合并；session 轮转 |
| 闲时 | minimax-code | Goal 让位用户工作；后台投递突发限流（3 轮/60s）；Goal token 预算不可被自主任务修改 |
| 后台 | deepseek-harness | 绝对字节 offset 环 + pull pump + spill；first-wins settle；`awaited` 去重 |
| 后台 | ZCode | 进度式 stall 时钟（15min 起指数退避至 4h，排除假心跳，等审批暂停）；`notified` claim |
| 后台 | minimax-code | `lost` 终态 + 启动按 owner 活性对账；输出恢复窗口；session/user-stop 级联 + 抑制窗口 |
| 后台 | hermes-agent | PID + 内核启动时间双因子重挂；孤儿管道防护；turn liveness 600s |
| 后台 | claw-code | LaneFreshness 四态（Healthy/Stalled/TransportDead/Unknown） |
| 目标 | minimax-code | 10 阶段 settlement pipeline + epoch CAS；双 no-progress 计数器；关闭式 reason 目录；5 轮审计；active-time 预算 |
| 目标 | ZCode | verifier 生命周期 = 迭代边界；坏 JSON fail-open、无 nextAction fail-closed；active-run heartbeat |
| 目标 | deepseek-harness | 事件溯源 + revision CAS + 进程本地 activation（重启默认 disarm）；round pre-step CAS fence；Ralph 有界 handoff |
| 目标 | hermes-agent | WAIT barrier 不消耗轮预算；确定性 quality gate 先于 LLM judge；5 字段完成契约 |

---

## 4. 分域优化建议

### 4.1 定时任务（Scheduled）

**现状要点**：APScheduler + 本地时区（`backend/services/scheduler.py:172`）；misfire 策略为进程内全局默认 `skip/300s`（`scheduler.py:159-160`，`init_scheduler_service` 未传入）；v31 occurrence 槽位账本做 at-most-once（`backend/data/scheduled_occurrence_repository.py:79-140`）；任务级 SQL 认领 + 固定 900s 租约（`scheduler.py:73`）、`heartbeat_lease` 已实现但无调用方（`backend/services/scheduler_repository.py:179-191`）；失败退避 30s→15min + 25% 抖动（`scheduler.py:83-90`）；leader 才能启动调度器（`main.py:505-538`）。

| 编号 | 优先级 | 问题 | 建议 | 参考实现 |
|---|---|---|---|---|
| S1 | P0 | follower 写入的任务 leader 内存不感知；失主后 watcher 只在启动时创建且成功后 `return`，无法重新接管；`_step_down_from_leadership` 只停 scheduler 未停 wake/review/evolution（`main.py:541-580,1006-1008`） | ① 任务写操作落库后向 leader 发「配置版本」信号（DB 版本列 + 心跳轮询 reload）；② 失主后持续沿用 leader watcher（成功后不返回，超时后重新尝试接管）；③ 降级路径统一停止/重启全部 leader-only 服务；④ `/scheduled/leader`（`backend/api/scheduled_router.py:303-312`）接入 IPC 与诊断面板 | opencode 每 tick 重新 claim（`automation.ts:680-681,792-808`）；sage 自己的 `_start_leader_scheduler_services` 结构 |
| S2 | P0 | misfire 策略不可配置、不持久化、重启回默认；启动期错过的一次性任务被记成 failed 且不写 occurrence（`scheduler.py:631-643,1253-1258`） | ① `MisfirePolicy` 增加 per-task 覆盖字段（`grace_ms`、`on_miss`）并落库（迁移 v36）；② 启动期 missed one-shot 统一写 `record_terminal(STATUS_MISSED)`；③ 支持 latest-only catch-up：多个漏槽折叠为一次执行并在账本记 `missed ×N` | hermes `grace_minutes` + `fast_forward_missed_recurring` 折叠记账（`cron/jobs_time.py:29-35`、`cron/missed_runs.py:63-75`）；deepseek latest-only（`schedule/src/domain.ts:699`） |
| S3 | P0 | 整点任务集中触发无打散；重启可能一次性触发全部过期任务（启动风暴） | ① 对 minute=0 且 hour=* 的 cron 按 `sha256(task_id) % stagger_window` 生成稳定 offset（默认 5min）；② 启动补跑有界：最多 N 个立即执行，其余按固定间隔排队，agent 类任务额外延迟 | openclaw `stagger.ts:10-77`、`jobs-scheduling.ts:191-206`；有界补跑 `scheduler-actor.worker.ts:264-420` |
| S4 | P0 | 定时任务租约固定 900s 且不续约；执行虽受 300s executor 超时约束，但机制上无心跳 | 执行期间每 60s 调用 `heartbeat_lease` 续约；或按「执行器超时 + 余量」缩短租约。崩溃恢复仍由 `recover_interrupted_scheduled_tasks` 兜底 | goal 的 30s 心跳（`backend/services/goal_service.py:56,500-509`）；opencode per-run 复核 |
| S5 | P0 | `run_now` 不检查 `enabled`、无 single-flight、running 徽标 CAS 带 `enabled=1` 导致禁用任务手动执行无状态（`scheduler.py:374-379`；`scheduler_repository.py:232-241`） | 手动触发写独立台账（沿用 `manual:` 槽位键），不改 `next_run/run_count/enabled`；用进程内 + SQL 双 single-flight 拒绝重复点击；状态徽标与手动执行解耦 | ZCode `runNow` 独立台账 + duplicate 语义（`automationService.ts:402-409`、`automationRepo.ts:681-770`） |
| S6 | P1 | 前端 `last_status` 只声明 `never/running/succeeded/failed`，后端写入的 `missed/expired` 在任务页与任务中心不可见；`pending_occurrence_*` 未暴露（`src/shared/api/types/domainEntityTypes.ts:652`、`src/features/task-center/unifiedTaskModel.ts:540-541`） | 扩展类型与状态映射；`TaskOut` 暴露退避挂起字段；诊断面板增加 missed/expired 分支与错误/耗时列 | openclaw 诊断字段（run-history 列定义）；ZCode UI 历史 |
| S7 | P1 | 同一任务连续失败每个 tick 都可能推送通知，缺少事故签名去重与告警冷却 | 按 `(task_id, 归一化错误签名)` 聚合 incident，状态 `detected/alerted/resolved`；首次告警 + 冷却期（默认 1h）+ 未解决 24h 再提醒 | hermes `cron/incidents.py:129-145`、`scheduler.py:332-405`；openclaw `failure-alerts.ts:44-48` |
| S8 | P1 | 只能提交结构化 cron/at；用户说「每天 9 点」「工作日提醒」需模型自己换算，相对时间易算错 | 纯函数 `parse_schedule`：支持 `every monday 9am`、`weekdays at 9am`、`in 30m`、裸 `30m`、ISO、5 段 cron；相对时间由服务端时钟锚定；工具描述要求 title 保留原时间短语 | hermes `cron/jobs.py:738-864`；ZCode 相对时间由服务端 `delayMinutes` 锚定（`tool/handlers/cron.ts:232-255`） |
| S9 | P2 | 仅调度器本地时区；无 per-job 时区、DST 重叠/缺失处理 | `scheduled_tasks` 增加可选 `timezone`，计算 next_run 用 job zone；fall-back 重复小时取更早候选、spring-forward 缺失时刻跳过 | hermes `jobs.py:1195-1262`、`jobs_time.py`；openclaw `schedule.ts:96-280` |
| S10 | P2 | occurrence 仅在构造时清理一次（30 天、单次 5000），无周期策略 | 增加保留策略配置（天数/条数上限）与周期清理（每日 leader tick） | deepseek 200 条/30 天；hermes `MAX_TERMINAL_EXECUTIONS=1000` |

### 4.2 闲时任务（Off-Peak）

**现状要点**：idle 分级 none/short(5min)/deep(30min)（`backend/services/idle_detector.py:24-25`），来自渲染进程活动上报；`off_peak_tasks` v27/v30/v33；`claim_due` 按 `priority DESC, created_at ASC` 取窗口后按 session 轮转（`backend/data/off_peak_repository.py:241-276`）；同 session+title 的 QUEUED 任务「最新胜」（`off_peak_service.py:49-92`）；退避 30s×2^n 封顶 900s、最多 3 次；同批 claim 后**串行 await**，且先于 goal 扫描（`off_peak_service.py:123-136`、`backend/services/autonomous_goal_scheduler.py:56-66`）；`RESOURCE` 条件为空壳返回 True（`backend/services/condition_evaluator.py:211-218`）。

| 编号 | 优先级 | 问题 | 建议 | 参考实现 |
|---|---|---|---|---|
| O1 | P0 | 运行中无 lease；进程卡死要等重启才能把 running 拉回 queued | `off_peak_tasks` 增加 `claimed_at/claim_owner/lease_expires_at`（迁移 v36），调度 tick 回收过期 claim 回 QUEUED（不消耗重试） | ZCode `OFF_PEAK_CLAIM_STALE_MS=10min` 回收（`offPeakTaskRepo.ts:33,579-584`）；minimax `claimLeaseExpiresAt`（`queue/repo/contract.ts:111-115`） |
| O2 | P0 | `RESOURCE` 条件是 stub；无系统资源感知 | 可选依赖 psutil：CPU/内存/磁盘水位低于阈值才放行 HEAVY_TASKS 与 RESOURCE 条件；psutil 缺失时保守返回 True 但打诊警告 | openclaw 内存压力作为 idle 门（`server-runtime-services.ts:122-131`）；ZCode 60s CPU/内存遥测（`schedulerResourceTelemetry.ts`） |
| O3 | P0 | 只有重试次数上限，无单次执行时间/token 预算；长任务无法收口 | 任务增加 `max_runtime_seconds`/`max_tokens`；超限不判失败，而是 requeue 续跑并在任务中心展示已用预算；连续超限才降级失败 | ZCode 3h 时间盒续跑（`offPeakTaskRepo.ts:789-810`）；minimax 预算耗尽 `budget_limited`（`gate.ts:151-175`） |
| O4 | P0 | 队列上限只在 `/off-peak/submit` 与工具层检查，主创建端点可绕过；上限检查与去重顺序导致「已有 5 条时重复提交返回 409」；去重/上限非原子 | 统一的 `create_or_update` 事务：先按 dedupe_key 查在飞任务，再查上限，`BEGIN IMMEDIATE` 内完成 create/update | sage 自身修复；deepseek digest 合并（`office-kit/src/queue.ts:156-176`） |
| O5 | P0 | 闲时轮执行 prompt 时仍可调用 `enqueue_off_peak`/`schedule_task`/后台委派，存在递归派生与配额绕过 | 执行上下文注入 `is_off_peak_turn`；工具层拒绝创建定时/闲时/后台/子代理任务 | ZCode `assertNotOffPeakTurn`（`tool/handlers/off-peak.ts:39-64`）；opencode `Permission.Unattended` 禁 subagent（`automation/code.ts:37,210-222`） |
| O6 | P0 | 同批 claim 串行 await，且 off-peak 先于 goal 扫描，一个长任务会推迟本轮 goal 启动 | ① 先扫描 goal 再 dispatch off-peak，或并发进行；② 同批任务并发执行（受预算/资源门约束），不再串行 | deepseek 按 session 批处理与轮转（`runtime.ts:244-247`）；minimax Goal 让位（`runtime-queue-selection.ts:43-51`） |
| O7 | P1 | 严格 `priority DESC` 无 aging，高优先级持续到达时低优先级可能饿死 | 引入「有界抢占」：排序键改为 `created_at + (priority 差) × 15s`，或 `effective_priority = priority + aging(等待时长)` | openclaw `compareQueueEntries`（`command-queue.state.ts:17,136-140`） |
| O8 | P1 | RUNNING 任务不可取消，无执行句柄 | 调度器为每个运行任务保存 asyncio task handle；`POST /off-peak/{id}/cancel` 对 RUNNING 走协作取消 → CANCELLED，级联取消其子作业 | minimax `stopRuntime` + 级联（`task-stop.ts:26-66`、`session-cascade.ts:98-182`） |
| O9 | P1 | 被推迟/退避时不告知用户；任务中心不展示位次、等待原因、下次可运行时间 | 任务行暴露 `wait_reason ∈ idle_required/resource/priority/backoff/session_busy` 与 `next_eligible_at`；卡片展示；终态通知附带 `result_session_id` 深链 | ZCode `queuePosition/nextPollAt`（`offPeakTaskRepo.ts:66-71`）；openclaw `blockedBy`（`command-queue.types.ts:12-27`） |
| O10 | P1 | off-peak / evolution / review queue / memory extraction 各自为政，无总预算与保底 | 引入容量组：`background_total` 总预算 + evolution/heavy、off-peak、review 各自预留槽；预留不可被兄弟借用 | openclaw `CommandLaneGroupSpec`（`capacity-groups.ts:18-43,100-115`）；deepseek 后台固定 1 槽（`office-kit/src/index.ts:126`） |
| O11 | P2 | 去重只覆盖 QUEUED 的「同 session + title」；RUNNING 中重复提交会新建 | 引入 `dedupe_key = hash(session_id + 规范化 prompt)`；RUNNING 中的重复提交挂到同一执行（观察者模式），不新建 | deepseek 内容 digest 合并；openclaw message-id + route 去重（`queue/enqueue.ts:56-65`） |
| O12 | P2 | 失败不区分 permanent/transient，无 dead-letter | 错误分类：模型/凭证类 permanent 直接终态；`max_retries/backoff/dead_letter` 可按任务类型配置 | ZCode `failureKind=permanent`（`offPeakDispatchSettlement.ts:54`）；openclaw ingress 8 次 + 24h dead-letter（`ingress-retry-policy.ts:12-15,91-100`） |

### 4.3 后台任务（JobRegistry）

**现状要点**：进程内单例、不落库（`backend/services/job_registry.py:12-14`）；输出环 50 行/500 字符（`:35-39`）；stalled = RUNNING 且 ≥600s 无 token 增量（`:41-42,308-316`）；心跳唯一来源是后台子代理每 60s 的 token 增量（`backend/tools/agent_background.py:180-202`）；`cancel` 直接 `asyncio.Task.cancel`（`:192-207`）；快照 `started_at=utc_now()`（`:323`，已复核为缺陷）；终态 TTL 1h；重启后全部丢失；`JobKind.BASH/SCRIPT/OFF_PEAK` 无生产调用；stalled/输出/`progress_age_s` 无前端消费。

| 编号 | 优先级 | 问题 | 建议 | 参考实现 |
|---|---|---|---|---|
| J1 | P0 | 快照每次轮询都填当前时间作为 `started_at`，前端排序与时长显示异常（`job_registry.py:323`） | 快照返回真实登记时间（同时保留 monotonic elapsed）；补单测 | 自查缺陷 |
| J2 | P0 | 输出环是「尾部 50 行」快照，无法增量续读；运行期实际只有 start/finish 两行；无落盘 | 升级为绝对字节 offset 环：`append → (offset, lossy)`，`GET /jobs/{id}/output?offset=` 返回 `{lines, next_offset, lossy}`；溢出写私有 spill 文件；终态后只读；UI 尾窗 8KiB 每秒拉取 | deepseek `ring.ts:38-113` + `pump.ts:53-106` + `output.ts:129-313`；ZCode canonical output file（`docs/task-output-contract.md:99-114`）；minimax output.log 分页（`store.ts:275-411`） |
| J3 | P0 | 作业不持久化，重启后 RUNNING 作业静默消失；完成通知随进程丢失 | 新增 `background_jobs` 表（迁移 v36）：`job_id/kind/owner/boot_id/status/started_at/last_progress_at/output_path/result/notified`；启动时按 `boot_id`/owner 活性把残留 RUNNING 置 `lost`（新终态）并保留输出尾；完成事件写入 outbox（可复用 `notification_outbox`），`wake_on_restart` 语义保证跨重启不丢 | minimax `lost` + `TASK_LOST_ON_STARTUP` + `runtimeOwnerId`（`startup-recovery.ts:85-157`）；opencode job outbox + `wake_on_restart`（`job/sql.ts`、`job.ts:652-695`） |
| J4 | P0 | stalled 只看 token 增量：LLM 慢响应 >10min 会误报；且只有布尔值，无法区分「进程死了」与「活着没进展」 | ① 进度信号升级为真实事件：工具 start/end、model request/response、显式 `record_progress(reason)`；排除每秒心跳类信号；② stalled 提醒指数退避（首次 15min，之后 ×2 至 4h），派发前复核条件仍成立；③ 状态拆分 `stalled/transport_dead/unknown` | ZCode `background-stall.ts:74-147,249-425`；claw-code `LaneFreshness`（`task_registry.rs:51-78`）；openclaw no-output timeout（`exec-runner.ts:81,392-396`） |
| J5 | P0 | 取消直接置 KILLED，无 stopping 中间态、无 cause；无法区分调用方取消/teardown/超时 | 取消序列改为 `running → stopping → cancelled/killed`；`cause ∈ caller/teardown/timeout`；first-wins settlement；teardown 不投递完成通知 | deepseek `killJob` → `stopping` + first-wins settle（`jobs-local/src/index.ts:500-510,619-654`）；minimax `performTaskStop`（`task-stop.ts:26-66`） |
| J6 | P1 | 完成通知与输出读取可能重复送达；通知 outbox 同名 key 覆盖 | 引入 `notified` claim：`job_output` 读到终态或完成通知入队，二选一送达；outbox 行保留事件历史而非覆盖 | ZCode `notified` claim（`task-output.ts:285-289`）；deepseek `awaited` 去重（`types.ts:268-287`） |
| J7 | P1 | 会话 Stop/删除只 kill JobRegistry 作业，不级联 off-peak/子代理；停止期间完成通知会炸屏 | 统一 Stop 级联：深度上限、单任务停止预算、先子后父；打开投递抑制窗口，窗口内完成事件延迟聚合；只停本进程 admitted 的任务（多进程场景只读他人行） | minimax `session-cascade.ts:98-182`、`user-stop-cascade.ts`、`isBackgroundTaskAdmittedHere`（`lifecycle.ts:80-90`） |
| J8 | P1 | `JobKind.OFF_PEAK/BASH/SCRIPT` 未接入；off-peak、evolution 执行无作业视图与输出 | 二选一：① 将 off-peak/evolution 执行注册为 Job（推荐，统一进度/取消/通知）；② 删除未使用枚举并在任务中心以 ledger 为准 | opencode job kind 设计（`schema/job.ts:8-30`） |
| J9 | P1 | 每 owner 上限 4，但无 per-owner 串行 lane 与组预算 | 每个 owner 一个串行 lane + 组预算（默认 3），避免一个会话 fan-out 打满全局 | openclaw `background-work.ts:7-44` |
| J10 | P2 | 若未来出现长驻进程型作业，无重挂能力 | 进程型作业记录 `pid + 内核启动时间`，重启后双因子判定存活再 adopt；PID 复用则拒绝并标 lost | hermes `process_registry_checkpoint.py:127-139`；opencode persistent PTY（`daemon.ts:10-17,421-483`） |
| J11 | P2 | UI 看不到 stalled/output/progress_age | 接 `jobs_list?stalled=`、`/jobs/{id}/output` 到 command route 与 jobsApi；任务卡展示 stalled 徽章与输出尾 | ZCode 尾窗轮询（`docs/background-bash-output-details.md`）；openclaw lane snapshot |

### 4.4 目标任务（GOAL）

**现状要点**：`autonomous_goals` + `rounds` JSON 列；状态 `pending/running/paused/blocked/disarmed/completed/failed/cancelled`（`backend/domain/autonomous_goals.py:26-35`）；`goal_execution_rounds` 表 v9 建出但无读写；手动循环 `_execute_loop`（`goal_service.py:294-498`）；会话续跑 Driver（`backend/services/goal_continuation_driver.py`）；护栏：无进展 streak 3、同因熔断 3、每 5 轮审计（只记录）、verifier 仅可否决、active-seconds 预算、重启 RUNNING→PAUSED；`stop_on_failure` 仅在领域模型存在（已复核未接线）；`max_rounds` 耗尽统一落 PAUSED；前端 GoalStatus 缺 `blocked/disarmed`，任务中心对未知态返回 null；目标每轮重新 Planner，不产生计划版本。

| 编号 | 优先级 | 问题 | 建议 | 参考实现 |
|---|---|---|---|---|
| G1 | P0 | 轮次执行无 revision/epoch：用户编辑、pause、预算变更与在飞轮次无 CAS 对齐；重启语义只靠 RUNNING→PAUSED 推断 | ① goal 增加 `revision`（每次用户编辑/pause/resume/预算变更 +1）与 `boot_id`；② 每轮开始捕获 `(goal_id, revision, boot_id)`，轮次结算前 CAS 校验，不一致则丢弃本轮写回并重新加载；③ 重启时 active/running 且 boot 不匹配 → `PAUSED(restart)` | deepseek `GoalRef {id, revision}` + `expectCurrent`（`goal/src/index.ts:20-25,459-469`）、进程本地 activation（`types.ts:71-99`）；opencode boot generation（`plugin/goal.ts:21-24,147-148,323-346`）；minimax epoch CAS（`settlement.ts:183-232`） |
| G2 | P0 | `stop_on_failure` 未接线；`max_rounds` 耗尽落 PAUSED 且原因笼统（`goal_service.py:533-561,458-470`） | `stop_on_failure=true` 时首轮失败即 `FAILED`/`BLOCKED(cause)`；预算耗尽按维度写入具体原因（`round_limit/token_budget/time_budget`），PAUSED 保留可续跑语义 | minimax 关闭式 budget/usage reason（`types.ts:90-124`）；openclaw `budget_limited`（`goals-transitions.ts:26-65`） |
| G3 | P0 | block/pause 原因不可机器路由，前后端各自解释 | 建立关闭式原因目录（见 §4.5 X1），所有 block/pause 写入 `reason_code + detail` | minimax `ThreadGoalStatus` 关闭 reason 目录（`types.ts:90-124`）；openclaw operation result |
| G4 | P0 | 前端 GoalStatus 缺 `blocked/disarmed`；`GOAL_STATUS_MAP` 未知态返回 null，被自动阻塞/解除的目标从任务中心消失；`/block`、`/resume` 无前端入口 | 前端类型补 8 态；任务中心映射补全；详情页增加 block/resume 动作（block 供人工标记，resume 区分「续跑 arm」与「重新激活」语义） | 自查缺陷 + ZCode 用户 Stop 不自动恢复语义（`target.ts:421-431`） |
| G5 | P0 | `goal_execution_rounds` 表空置，轮次只存 JSON；verifier 审计历史不可回看；崩溃恢复粒度粗 | 启用 `goal_execution_rounds`：每轮 `round_no/status/started_at/ended_at/tokens/verifier_verdict/plan_revision/error`；JSON rounds 保留为投影；恢复逻辑读表对账未完成轮次 | ZCode verifier lifecycle 作为迭代边界（`docs/design/v2/session-target.md`）；minimax settlement 阶段化 |
| G6 | P1 | 无进展只有单一信号（完成度未涨且无成功任务），无法区分「重复回复」与「没有工具动作」 | 双计数器：`reply_fingerprint_streak`（最终回复文本指纹重复）与 `tool_activity_streak`（无 tool call 或只重复相同调用），共享阈值但不相加；显式用户 turn 重置 | minimax `store-breaker.ts:55-83`、`types.ts:357-369` |
| G7 | P1 | verifier 只有单次否决判定；相同缺口会无限「再审一次」；坏 JSON fail-open 但无缺口指纹熔断 | ① verifier 记录 attempt 生命周期（started/completed/failed_closed/cancelled）；② `blocked_checks` 做排序哈希 fingerprint，连续相同缺口达到阈值直接 `PAUSED(no_progress)`；③ 坏 JSON fail-open，verifier 失败且无 `next_action` fail-closed 停止 | ZCode verifier lifecycle；minimax `store-verification.ts:96-100,28-37` |
| G8 | P1 | 完成判定主要靠 LLM verifier + 检查点，缺少确定性门 | 在 verifier 前执行确定性 quality gates（可配置命令：测试/lint/构建），失败输出直接驱动下一轮；gate 通过后才进入 LLM 审计 | hermes `GoalGate` 先于 judge（`goals.py:1294-1349,1491-1497`）；claw-code quality gate JSON（`quality-gate-*.json`） |
| G9 | P1 | 等待后台作业/子代理/外部信号没有独立语义，只能靠 sleep 或 PAUSED，消耗轮次预算 | 显式 `WAITING` 相位：记录 `wait_on ∈ job/session/pid/seconds/delegation`；等待不消耗轮预算，事件到达或超时后唤醒；仅真实后台作业运行时才允许 wait | hermes WAIT barrier（`goals.py:1351-1463,1484-1486`）；opencode wait 仅限真实 shell（`plugin/goal.ts:119-129`） |
| G10 | P1 | 目标每轮重新规划但不留版本；用户无法回看计划演进（与编排 run 的 plan_revisions 能力不一致） | 目标路径引入计划版本：每轮计划写 `goal_plan_revisions(goal_id, revision, plan_json, reason)`，轮次关联 revision；前端详情页增加计划演进面板（复用 `PlanRevisionPanel` 的 diff 能力） | sage 自身 `orch_plan_revisions` + CAS 模式；deepseek Timeline 任务树 |
| G11 | P2 | active-seconds 只累计已完成轮次；轮中崩溃丢失当前轮时长；无运行期 heartbeat 基线 | 轮次开始写 `active_run_started_at`，运行期每 30–60s 心跳；重启后按最后心跳结算当前轮（有上界），再 PAUSED | ZCode start/heartbeat/finish 三段式（`target.ts:263-383`）；minimax `time-accounting.ts:34-85` |
| G12 | P2 | provider quota/rate limit 被当普通失败，可能熔断为 blocked | 增加 `usage_limited(recoverable_at)` 状态；恢复时间到达后自动回 PENDING；不计入同因失败熔断 | minimax `usageRecoveryAtMs`（`types.ts:396-409`） |
| G13 | P2 | 完成度 = 检查点通过率，粒度粗，无法反映里程碑权重 | 计划/检查点引入 `weight` 与叶子进度；完成度按权重聚合；长期未更新进度触发提醒 | deepseek Timeline（`records.ts:87-97`、`reminders.ts:87-88`） |
| G14 | P2 | 续跑总是同会话堆上下文，长程目标上下文膨胀 | 提供「fresh-context 重试」模式：新会话只接收不可变 objective + 上一轮结构化 handoff（status/summary/evidence/nextSteps/blocker，限长） | deepseek Ralph（`tool-ralph/src/index.ts:50-58,91-177`） |
| G15 | P2 | goal mutation 无幂等凭据，网络重试/多端操作可能重复创建或错误覆盖 | `operationId + request_fingerprint + issued_at(24h)` 回执；区分 `goal-rebound/operation-conflict` 明确错误 | openclaw receipts（`goals-operation-policy.ts:19-134`、`goals-operation-receipts.ts:32-130`） |

### 4.5 跨域共性改造

| 编号 | 优先级 | 内容 |
|---|---|---|
| X1 | P0 | **统一状态词表与原因目录**：定义 `queued/running/stopping/waiting/paused/blocked/completed/failed/cancelled/lost/missed/expired` 的单一映射层；所有 pause/block 写 `reason_code + detail`（`idle_required/resource/priority/backoff/round_limit/token_budget/time_budget/no_progress/same_error/restart/verifier_impossible/usage_limited/...`）；前端类型从后端枚举生成或严格对齐 |
| X2 | P1 | **通知可靠性**：outbox 同 `(kind, ref_id)` 覆盖语义改为「最新事件 + 可选历史」；`drain_outbox` 按 kind 分配预算，避免单类积压挤占；`todo_reminders/project_health/orch_runs` 从进程内 deque 迁入 outbox 以获得 ack 语义；quiet hours 从 Electron 下沉为共享策略（后端时间戳标注「静默中」，Electron 只负责展示） |
| X3 | P1 | **可观测出口补齐**：`/scheduled/leader`、lease 状态、job `stalled/output/progress_age`、off-peak 等待原因、goal revision/rounds、scheduled missed/expired 全部接入诊断面板与任务中心；新增「任务系统健康」聚合视图（各域 running/queued/stalled/lost 计数） |
| X4 | P0 | **任务中心轮询空窗修复**：`TaskCenterRuntimeHost` 仅在有 queued/running 条目时刷新，纯 failed 条目可能永不出现（`src/features/task-center/TaskCenterRuntimeHost.tsx:78-91`）；改为按来源固定节奏刷新 + 失败增量提示 |

---

## 5. 分批实施计划

### 批次 1：可靠性收口（P0）

> 目标：消除「重复执行 / 静默丢失 / 状态错乱」类问题。每域一个 PR，X1/X4 可并入对应 PR。

- [x] **1A 定时任务**：S1（leader 生命周期 + 配置同步 + `/scheduled/leader` 接线）、S2（misfire 持久化 + missed 记录 + latest-only 折叠）、S3（稳定抖动 + 有界启动补跑）、S4（lease 心跳）、S5（手动触发收口）
  - 文件：`backend/services/scheduler.py`、`backend/services/scheduler_repository.py`、`backend/services/leader_lease.py`、`backend/main.py`、`backend/api/scheduled_router.py`、`backend/data/migrations/v36_*`
- [x] **1B 闲时任务**：O1（claim lease）、O2（资源门）、O3（单次预算）、O4（上限/去重原子化）、O5（闲时轮工具隔离）、O6（调度顺序与并发）
  - 文件：`backend/data/migrations/v36_*`、`backend/data/off_peak_repository.py`、`backend/services/off_peak_service.py`、`backend/services/autonomous_goal_scheduler.py`、`backend/services/condition_evaluator.py`、`backend/tools/off_peak.py`、`backend/tools/tool_bundles.py`
- [x] **1C 后台任务**：J1（started_at）、J2（offset 输出环 + spill）、J3（persistence + lost 对账 + 通知不丢）、J4（stall 信号与退避）、J5（stopping/cause）
  - 文件：`backend/services/job_registry.py`、`backend/domain/job.py`、`backend/api/jobs_router.py`、`backend/tools/agent_background.py`、`backend/services/task_recovery.py`、`backend/services/notification_outbox.py`、`backend/data/migrations/v36_*`、`src/shared/api/jobsApi.ts`
- [x] **1D 目标任务**：G1（revision + boot_id CAS）、G2（stop_on_failure + 预算原因）、G3（原因目录）、G4（前端状态 + 动作）、G5（goal_execution_rounds 接线）
  - 文件：`backend/domain/autonomous_goals.py`、`backend/data/goal_repository.py`、`backend/services/goal_service.py`、`backend/services/goal_continuation_driver.py`、`backend/api/autonomous_goals_router.py`、`backend/data/migrations/v36_*`、`src/entities/autonomous-goals/*`、`src/features/task-center/unifiedTaskModel.ts`
- [x] **1E 跨域**：X1（状态映射层）、X4（轮询空窗）、S6/G4 的前端部分
  - 文件：`src/features/task-center/*`、`src/shared/api/types/domainEntityTypes.ts`、i18n `taskCenter.ts`（zh/en 补 `evolution/off_peak/job` source 键）

**批次 1 实施记录（2026-12-06）**

- 迁移：`v36_task_system_reliability`（scheduled misfire 覆盖、off-peak claim/预算列、`background_jobs` 表、goal `revision/boot_id/status_reason`）。
- 定时任务：leader 侧 5s 定义同步线程；失主 `pause()` 而非 shutdown，并重建 watcher；启动期漏槽 `missed ×N` 折叠（skip/run_late/expire）；整点 cron 稳定抖动；执行期 60s 续约；manual run 独立台账；`/scheduled/leader` 已接入 IPC 与诊断面板。
- 闲时任务：运行期 claim 租约（10min stale 回收，不消耗重试）；可选 psutil 资源门；runtime/token 预算超限走退避重排；`create_or_touch` 原子上限；闲时执行轮禁止递归创建任务；goal 扫描先于 off-peak。
- 后台作业：真实 `started_at`；输出文件按字节 offset 增量读取；`stopping → killed` 与 cause；启动期 `lost` 对账 + outbox 通知；stall 细分 `no_progress/transport_dead` 与进度来源标注（指数退避提醒留待批次 2）。
- 目标任务：revision CAS（轮次旧写回丢弃）、boot 世代、关闭式原因码；`stop_on_failure` 生效；预算原因码；`goal_execution_rounds` 开/收口 + `GET /{goal_id}/rounds`；前端补 `blocked/disarmed` 与恢复动作。
- 已知未覆盖（转入批次 2）：S6 诊断面板列扩展、S7/S8、O7–O10、J6–J9、G6–G10、X2–X3。

**迁移规划**：当前最高 v35。批次 1 预计需要 v36（scheduled misfire 配置 + off_peak claim 列 + background_jobs 表 + goal revision/boot 列）。若拆分 PR，可按域递增 v36/v37/v38；**`release/win7` 的编号独立，cherry-pick 时必须按该分支实值重新编号并手动核对**（项目已知陷阱）。

### 批次 2：公平与告知（P1）

- [x] **2A 定时 + 闲时（已合并 #3579）**：S6（missed/expired 与 pending 槽位展示）、S7（事故签名去重 + 告警冷却）、S8（自然语言 schedule 解析）、O7（优先级有界 head start）、O8（RUNNING 协作取消）、O9（等待原因/位次/下次可运行时间）、X2 部分（outbox 按 kind 均分投递预算）
  - 文件：`backend/services/schedule_parser.py`、`backend/services/scheduler_incidents.py`、`backend/services/off_peak_service.py`、`backend/services/notification_outbox.py`、`backend/api/off_peak_router.py`、`backend/api/scheduled_router.py`、`src/features/scheduled/ScheduledDiagnostics.tsx`、`src/features/task-center/*`、`src/pages/ScheduledTasks.tsx`
- [x] **2B 闲时（O10 已合并 #3593 / win7 #3601）**：O10（容量组 + 预留）
  - 文件：`backend/services/capacity.py`、`backend/data/capacity_repository.py`、`backend/domain/capacity.py`、`backend/data/migrations/v38_capacity_groups.py`、`backend/services/job_registry.py`
- [x] **2C 后台（已合并 #3582）**：J6（完成通知 `notified` claim 去重）、J7（Stop 级联 + 15s 抑制窗口）、J8（off-peak 执行登记为 Job）
  - 文件：`backend/services/job_registry.py`、`backend/data/background_job_repository.py`、`backend/tools/agent_background.py`、`backend/services/off_peak_service.py`、`backend/api/hex_routes.py`、`backend/api/legacy_session_routes.py`
- [x] **2D 目标（已合并 #3582）**：G6（双 no-progress 计数器：重复回复 / 无工具动作，阈值独立不相加）、G7（verifier 生命周期 `verifier_source ∈ {llm,heuristic,failed}` + 缺口指纹熔断）、G10（目标计划版本 `goal_plan_revisions` + 详情页「计划演进」卡片）
  - 文件：`backend/services/goal_service.py`、`backend/services/goal_verifier.py`、`backend/data/goal_repository.py`、`backend/data/migrations/v37_goal_verifier_plan_revisions.py`、`backend/api/autonomous_goals_router.py`、`backend/domain/autonomous_goals.py`、`src/entities/autonomous-goals/*`、`src/features/autonomous-goals/GoalDetailPage.tsx`
- [x] **2D 剩余（已合并 #3593 / win7 #3601）**：G8（确定性 quality gates）、G9（WAIT barrier）
  - 文件：`backend/services/goal_gates.py`、`backend/services/goal_service.py`、`backend/data/migrations/v39_goal_wait_quality_gates.py`、`backend/api/autonomous_goals_router.py`、`src/entities/autonomous-goals/types.ts`、`src/features/autonomous-goals/CreateGoalModal.tsx`、`src/widgets/autonomous-goals/GoalCard.tsx`
- [x] **2E 跨域（J9 已合并 #3593 / win7 #3601）**：J9（per-owner 串行 lane + 组预算）
- [x] **2E 剩余（已合并 #3611 / win7 #3613）**：X2 剩余（outbox 历史 + quiet hours 下沉）、X3（诊断面板补齐）、任务中心动作矩阵补齐（off-peak/job 可点击/可取消）
  - 文件：`backend/services/notification_outbox.py`、`backend/services/quiet_hours.py`、`backend/data/migrations/v40_notification_outbox_history.py`、`backend/api/tasks_health_router.py`、`backend/api/scheduled_router.py`、`backend/scheduler/todo_reminder.py`、`electron/schedulerNotifications.ts`、`electron/commandRoutes/settings.ts`、`src/features/scheduled/ScheduledDiagnostics.tsx`、`src/shared/api/tasksHealthApi.ts`、`src/widgets/task-center/JobOutputDrawer.tsx`、`src/widgets/task-center/OffPeakDetailDrawer.tsx`

**批次 2B 实施记录（2026-12-07）**

- 迁移：`v37_goal_verifier_plan_revisions`（`goal_execution_rounds` 增 `verifier_source` / `verifier_confidence` / `verifier_verdict` / `next_action` / `gap_fingerprint` 5 列；新表 `goal_plan_revisions(goal_id, revision, plan_json, reason, created_at)`，主键 `(goal_id, revision)`）。
- 后台作业：`JobRegistry.claim_notification` 保证完成通知与输出读取只送达一次；`suppress_owner` 15s 抑制窗口 + Stop 级联深停 off-peak/子代理（`cancel_session_tasks`）；off-peak 执行登记为 Job（`_register_off_peak_job`/`_settle_off_peak_job`）。
- 目标任务：双 no-progress 计数器（`reply_fingerprint_streak` / `tool_activity_streak`，阈值独立不相加）；verifier 生命周期 `verifier_source ∈ {llm,heuristic,failed}`，同一失败检查点集合指纹连续 3 轮 → `VERIFIER_IMPOSSIBLE`，verifier 连续 3 次 failed → fail-closed；每轮计划落 `goal_plan_revisions`，`GET /api/v1/goals/{goal_id}/plan/revisions` 只读回看，详情页「计划演进」卡片懒加载。
- 已知未覆盖（转入后续批次）：O10、J9、G8、G9、X2 剩余、X3。

**批次 2CD 实施记录（2026-12-07）**

- 迁移：`v38_capacity_groups`（`capacity_group_specs` + `capacity_leases`）；`v39_goal_wait_quality_gates`（`autonomous_goals` 增 `quality_gates` / `wait_on`）。win7 侧基座最大 v37，编号一致无需重编号。
- 容量组（O10）：`background_total` 总预算 + evolution/heavy、off-peak、review、memory-extraction 各自预留槽，预留不可被兄弟借用；`capacity_repository` 实现组准入与租约。
- per-owner lane（J9）：`JobRegistry` 每 owner 串行 lane + 组预算（默认 3），同 owner 任务串行、跨 owner 并行。
- 质量门禁（G8）：`Goal.quality_gates` 每轮在 LLM verifier 前顺序执行（shell 子进程 + 超时 kill），首个失败短路，输出尾部回注「[质量门禁]」反馈驱动下一轮；按轮次账本无状态推导连续失败数，达 `max_attempts` 自动阻塞（`GATE_FAILED`）。
- WAIT barrier（G9）：`GoalStatus.WAITING` + `Goal.wait_on ∈ job/session/pid/seconds/delegation`；等待不消耗轮预算，事件到达或超时唤醒；仅真实后台作业运行时可 wait；重启归一为 PAUSED。
- 前端：waiting 状态徽标/过滤/任务中心映射/详情页；创建弹窗质量门禁输入（每行一条命令）。
- 已知未覆盖（转入批次 3 及 2E 剩余）：X2 剩余（outbox 历史/quiet hours 下沉）、X3（诊断面板补齐）、任务中心动作矩阵。

### 批次 3：深度能力（P2）

- [x] **3A 定时**：S9（per-job 时区 + DST）、S10（occurrence 保留策略）
- [x] **3B 闲时**：O11（内容键去重 + 在飞合并）、O12（permanent/dead-letter）
- [x] **3C 后台**：J10（进程型作业重挂）、J11（UI 增量输出）
- [x] **3D 目标**：G11（active-run heartbeat）、G12（usage_limited）、G13（加权里程碑）、G14（Ralph fresh-context）、G15（operation receipts）

**批次 3A 实施记录（2026-12-09）**

- 迁移：`v41_scheduled_task_timezone`（`scheduled_tasks` 增 `timezone TEXT`；win7 侧基座最大 v40，编号一致无需重编号）。
- 时区（S9）：`ScheduledTask.timezone`（IANA 名 / `'local'` / `'UTC'`；None = 服务本地时区，存量行为不变），add/update 严格校验非法时区名（API 422，不静默回退）；next_run 按任务时区墙钟语义计算（croniter naive 迭代 + 墙钟存在性往返判定：fall-back 重复小时取更早候选 fold=0，spring-forward 缺失时刻跳过，64 次上限抛错）；CronTrigger 带时区；API/工具/win7 同步 merge/丢槽补算全链路透传。
- 保留策略（S10）：`OccurrenceRetentionPolicy`（retention_days 默认 30、max_terminal_rows 5000、prune_interval_minutes 1440；env `SAGE_OCCURRENCE_RETENTION_DAYS` / `SAGE_OCCURRENCE_MAX_ROWS` / `SAGE_OCCURRENCE_PRUNE_INTERVAL_MINUTES`，非法值回退默认）；`prune_over_limit` 仅清理终态行（running/claimed 不受影响），按时间倒序保留最新 N 条；leader 侧注册 interval 作业 `scheduled-occurrence-prune` 并在启动时清理一次。

**批次 3B 实施记录（2026-12-09）**

- 迁移：`v42_off_peak_dedupe_failure_kind`（`off_peak_tasks` 增 `dedupe_key TEXT`、`failure_kind TEXT`；PRAGMA 判列幂等 ALTER；Python 侧回填存量 `dedupe_key`（内联冻结的规范化副本，避免迁移依赖业务模块）；索引 `idx_off_peak_dedupe_status(dedupe_key, status)`；win7 侧基座最大 v41，编号一致无需重编号）。
- 内容键去重（O11）：`dedupe_key = sha256(session_id + "\n" + normalize_prompt(prompt))`，规范化 = 去首尾空白 + 折叠内部空白（不折叠大小写）；`create_or_touch` 按 dedupe_key 查 `queued/running`——RUNNING 命中返回在飞任务（观察者合并，不改列），QUEUED 命中最新胜（含 title 覆盖），未命中走上限检查后插入（BEGIN IMMEDIATE 串行化）。
- 失败分类（O12）：`classify_off_peak_failure` 保守分型（`LLMError(AUTH_FAILED)` 或 `PermissionError` → permanent，其余 transient）；permanent 直接 `mark_failed(failure_kind='permanent')`（不消耗重试预算）；transient 退避重试，耗尽进入 `failure_kind='dead_letter'`；新增 `repo.requeue` + `POST /off-peak/{task_id}/requeue`（仅 failed 可重排，404/409/200，全量重置重试预算）；前端闲时任务详情抽屉展示失败分类徽标（permanent/dead_letter 文案）。

**批次 3C 实施记录（2026-12-09）**

- 迁移：`v44_background_jobs_process_identity`（`background_jobs` 增 `pid INTEGER`、`proc_start_token TEXT`；PRAGMA 判列幂等 ALTER；两分支 v43 均为 `agent_deliveries`，v44 编号一致无需重编号）。
- 进程身份（J10）：`process_start_token(pid)`（Linux `<boot_id>:<starttime ticks>` / macOS `ps lstart` / Windows `wmic CreationDate`，失败返回 None；令牌自带 boot_id 前缀，机器重启后必不等、天然判 reused）；`host_pid_alive`（POSIX `os.kill(pid,0)` 且 PermissionError 视为存活；Windows `tasklist` + 2s TTL）；`classify_process_fate(pid, expected_start_token)` 双因子三态——gone（pid 空/不存活）/ running（无基线令牌或读令牌失败 → 保守不误杀）/ reused（令牌不等）。JobRegistry：register 注册时采集令牌落库；`adopt_from_row` 把存活行的 DB 记录恢复为内存 record（`adopted=True`、无 asyncio task、墙钟派生 elapsed/progress_age）；`reconcile_adopted` 只结算 adopted 记录（reused → LOST cause=`pid_reused`、gone → LOST cause=`process_gone`、STOPPING 宽限已到 → KILLED，不发明退出码）；`_signal_process` 发信号前复验 fate，非 running 绝不发（PID 复用防御）；cancel 对 adopted 记录（无 task）直接 TERM。`recover_lost_background_jobs` 三态分流（≥120s stale 过滤作多实例第一道门）：running → adopt（不推丢失通知）；reused/gone → 有内存记录走 reconcile、无则 mark_lost；无 pid 行维持 v36 行为。
- stalled 接线（J11）：`jobs_list?stalled=true` 接 command route 与 `jobsApi.list(owner, { stalled })`；任务中心 job 卡 stalled 徽章（`no_progress` / `transport_dead` 原因文案，i18n zh/en 三键）。输出尾增量读取已在批次 2E 接通（`/jobs/{id}/output` + JobOutputDrawer），本批次只补齐 stalled 过滤与展示。

**批次 3D 实施记录（2026-12-10）**

- 迁移：`v45_goal_runtime_identity`（`autonomous_goals` 增 `recoverable_at` / `progress_updated_at` / `progress_reminded_at` / `fresh_context`；`goal_execution_rounds` 增 `heartbeat_at`；两分支编号一致，无需重编号）。
- 心跳结算（G11）：执行轮开始/每 30s 写 `goal_execution_rounds.heartbeat_at`；`settle_interrupted_rounds(goal_id, cap=3600)` 崩溃恢复按 `completed = max(started, min(heartbeat_at or started_at, started+cap))` 结算，幂等回填轮账本并补 `autonomous_goals.rounds` JSON 轮（error_message `process interrupted (heartbeat settle)`，同 round_number 跳过）。
- 配额受限（G12）：`GoalStatus.USAGE_LIMITED` + `Goal.recoverable_at`；`mark_usage_limited`（仅 running，revision CAS +1，status_reason `usage-limited`）；`find_due_usage_limited` / `restore_usage_limited_to_pending` 到期恢复为 pending；恢复时长按错误信息推导并夹紧 60s–6h（默认 3600s）；`_apply_usage_limited` CAS 失败静默丢弃（旧轮写回不得覆盖新状态）；同因熔断对 usage_limited 断点、`stop_on_failure` 将 usage_limited 计入停止结果。
- 加权里程碑（G13）：`Checkpoint.weight`（非有限/非正值归一 1.0；domain 层不 import math，用 `weight > 0 and weight < float("inf")` 判定）；`verify_all` progress = passed_weight / total_weight；`touch_progress` 记进度时间，停滞 6h 且 24h 未提醒的 goal 推 `goal_progress` 通知（outbox id `notif_goal_progress_{gid}`，status `progress_stalled`）。
- fresh-context（G14）：`Goal.fresh_context` 开启后每轮以「不可变目标 / 名称 / 描述 / 待达成检查点（前 7）/ 上一轮交接」重建上下文（字段 300 字截断）；handoff status：usage_limited → `usage_limited`、有成功任务 → `progressed`、否则 `failed`。
- operation receipts（G15）：`execute_with_receipt(_async)` 幂等回执——`operation_fingerprint` = sha256(canonical JSON(action, goal_id, payload))；预占 INSERT OR IGNORE → 执行 → 回填，命中判定优先级 `goal-rebound`（回执已绑定他目标）> `operation-conflict`（指纹不同）> `operation-in-progress`（预占未回填）；operation_id 长度上限 128；executor 异常删预占；24h TTL 惰性 prune。
- 前端：`GoalStatus` 新增 `usage_limited` 后补齐 GOAL_STATUS_MAP / STATUS_LABEL / STATUS_VARIANT / STATUS_OPTIONS（「配额受限」/'secondary'），任务中心映射 paused；GoalCard/GoalDetailPage/GoalListPage/unifiedTaskModel 同步。

---

## 6. 风险与依赖

1. **双分支迁移编号**：`main` 与 `release/win7` 的 migration 版本独立计数。批次 1 的 v36 需要 cherry-pick 时按 win7 当前 head 重新编号并跑该分支 smoke（已知陷阱，见项目记忆「win7 门禁数值/稳定」）。
2. **pydantic 1.x 兼容**：新增字段必须有默认值，避免 v2-only API；win7 分支依赖 pydantic 1.x。
3. **JobRegistry 持久化热路径**：写库必须节流（状态变更 + 每秒最多一次进度更新），避免 SQLite 写放大；输出全文走文件，表只存 offset/路径。
4. **stall 语义调整的误伤**：先只做提醒与诊断，不做自动 kill；自动暂停需单独开关与压测。
5. **闲时并发化**：O6 并发执行会提高 API/费用消耗，必须与 O3 预算和 O2 资源门同批上线。
6. **Goal revision CAS 触及所有写路径**：需覆盖 start/pause/resume/cancel/edit/budget 的测试矩阵；数据库旧行 revision 默认 1。
7. **通知行为变更**：quiet hours 下沉与 outbox 语义调整需要设置页开关与迁移兼容；避免影响审批类通知（不走该通道）。
8. **前端新增 IPC**：必须运行 `npm run ipc:manifest` 并同步双分支 manifest（项目已知陷阱）。
9. **架构棘轮**：新文件/新行需检查 `architecture-baseline.json`，避免行数增长红线。
10. **测试覆盖**：新增模块保持 80%+；重点覆盖 misfire/latest-only、claim stale 回收、lost 对账、revision CAS、stall 退避、通知去重。

---

## 7. 验收标准

| 域 | 验收指标 |
|---|---|
| 定时 | leader 切换期间同一槽位重复执行 0 次；missed/expired 在任务页与任务中心可见；重启补跑数量有界；手动触发不改变原计划节奏；follower 新建任务在 leader 一个同步周期内生效 |
| 闲时 | 运行中进程卡死后 ≤1 个 tick 回收；资源高压时 HEAVY 任务不启动且不计重试；超预算任务续跑而非常规失败；闲时轮内无法创建新任务；off-peak 不再阻塞同轮 goal 启动 |
| 后台 | 重启后原 RUNNING 作业显示 `lost` 而非消失；输出可按 offset 增量读取且 UI 可见；stalled 只在真实无进展时出现，提醒指数退避；取消有 stopping 过程且原因可区分；Stop 后 15s 内无级联作业仍在跑，无通知风暴 |
| 目标 | 重启后目标状态为 `PAUSED(restart)` 且需显式恢复；并发编辑/暂停后旧轮写回被 CAS 拒绝；`stop_on_failure` 生效；轮次账本可从表回看；verifier 重复缺口触发熔断；目标计划可按 revision 回看 |
| 跨域 | 任务中心所有状态可见、无轮询空窗；诊断面板展示 leader/lease/stalled/等待原因；同一事件完成后通知与读取只送达一次 |

---

## 8. 实施步骤（跟踪清单）

- [ ] 评审本方案并确定批次拆分与迁移编号
- [ ] 批次 1A：定时任务可靠性（S1–S5）
- [ ] 批次 1B：闲时任务可靠性（O1–O6）
- [ ] 批次 1C：后台任务可靠性（J1–J5）
- [ ] 批次 1D：目标任务一致性（G1–G5）
- [ ] 批次 1E：跨域状态与轮询（X1、X4）
- [x] 批次 2：公平与告知（S6–S8 ✓ / O7–O10 ✓ / J6–J9 ✓ / G6–G10 ✓ / X2–X3 ✓）
- [ ] 批次 3：深度能力（S9–S10 / O11–O12 / J10–J11 / G11–G15）
- [ ] 每批双分支同步（main + release/win7）并补齐测试与文档
