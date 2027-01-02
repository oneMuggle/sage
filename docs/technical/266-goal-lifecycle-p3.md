# 266 — 目标（闲时目标）生命周期 P3：事件触发条件 / 外部证据契约 / 结果收件箱与崩溃对账 / handoff 强化

> 前置：P2（§264，main `4aa9d9896` / win7 `50bff11ce`）。P3 对应 §264 §4 遗留清单：事件触发条件（condition watcher / source→trigger→agent）、外部证据验收契约、结果收件箱、崩溃对账、fresh-context handoff 强化。
> 交付：PR #4105（squash `93bbc8b4c`）；win7 同步 #4106（cherry-pick，squash `6564d36c5`）。**无新迁移**（全部复用既有列 / JSON 字段）。

## 1. 背景

P0–P2 已把目标执行的正确性、预算护栏与收尾体验补齐，但「什么时候值得开始」与「怎么算真的做完」仍是缺口：

- `execution_conditions` 只有 idle / time_window / resource / no_active_tasks / manual 这些「环境型」条件，无法表达「等某个文件出现 / 等某个定时任务跑完」这类外部事件，缺少 source → trigger → agent 的事件驱动入口
- 完成判定依赖检查点与 verifier，但目标契约里的验收标准只是一段自然语言，没有任何「外部证据必须存在」的机器可检声明（例如「报告文件必须落地、某个校验命令必须退出 0」），LLM 自报完成难以拦
- 后台跑完的目标散落在各状态里：待验收 / blocked / failed / usage_limited / 崩溃恢复 / 近期完成，用户没有一个统一视图；进程崩溃后对恢复做了什么也无可观测记录，非 RUNNING 目标残留的开放执行轮账本行会一直悬着
- fresh-context handoff 只有检查点列表 + 上轮摘要，跨轮交接时丢预算位置、丢验证口令、丢近几轮轨迹与证据缺口

## 2. 改动

### 2.1 G19 事件触发条件（`execution_conditions.py` / `condition_evaluator.py` / `autonomous_goals_router.py`）

- `ConditionType` 增 `FILE = "file"`、`TASK = "task"`；快捷构造 `file_condition(path, mode="exists", within_minutes=60)` / `task_condition(task_id, within_minutes=120)`
- `ConditionEvaluator` 两分支（外层 `evaluate` try/except 兜底 → 异常一律按未满足）：
  - `_evaluate_file`：`Path(path).expanduser()`（支持 `~`）；`mode="exists"`（默认）判存在；`mode="modified_within"` 再判 `now_ts - mtime <= within_minutes * 60`（OSError → False）
  - `_evaluate_task`：惰性建 `ScheduledTaskRepository(get_database())`（可经构造参数 `task_repository` 注入桩）；`last_status == "succeeded"` 且 `last_run`（ms epoch）满足 `0 <= now_ms - last_run <= within_minutes * 60_000`
  - `_get_condition_detail` 增两分支诊断：`文件 {path}（模式 {mode}）` / `定时任务 {task_id} 最近 {within} 分钟内成功执行`
- router `_validate_condition_params` 双侧对齐校验：`file` —— path 1–500 非空 str、mode ∈ {exists, modified_within}、within_minutes (0, 10080] 非 bool 数值；`task` —— task_id 1–200 非空 str、within_minutes (0, 10080]（默认 120）；`ExecutionConditionPayload.type` Literal 扩展
- 语义：瞬时窗口条件 —— 满足后由既有 CONDITIONAL 调度闭环在下一个 tick 启动目标

### 2.2 G20 外部证据验收契约（`goal_evidence.py`（新） / `autonomous_goals.py` / `goal_service.py` / `goal_verifier.py`）

- domain：`GoalContract.evidence: str = ""`（is_empty / to_dict / from_dict 补齐）；`ExecutionRound.evidence_results`（JSON，to_dict/from_dict）
- router `ContractPayload.evidence`（max_length 4000，`extra="forbid"`）；`GoalOut.contract` 回读；提案预览契约行循环增 evidence
- 新模块 `goal_evidence.py`（**fail-closed、永不抛错、输出有界**）：
  - `parse_evidence_requirements(text) -> List[dict]`：逐行解析（上限 `MAX_EVIDENCE_REQUIREMENTS = 10`）——`file <glob>` → `{requirement, kind:"file", target}`；`cmd <command>` → `{kind:"cmd", target}`；其他非空行（含无 target 的裸 `file`/`cmd` 前缀）→ `kind:"manual"`（advisory）
  - `EvidenceResult{requirement, kind, passed, detail, advisory}`；`evaluate_evidence(text, cwd=None, timeout_seconds=60.0)`：file 用 `Path.glob`（`~` 展开、绝对路径忽略 cwd、无通配符等价存在性检查）；cmd 用 `asyncio.create_subprocess_shell` 超时 60s，退出码 0 通过，非 0 附退出码 + 输出尾部 ≤500 字，超时标「命令超时」；manual 恒 `advisory=True, passed=True`
  - `hard_failures(results)` 过滤 advisory/passed；`failed_evidence_fingerprint(failures)` 12 字符 sha1（顺序无关，复用 P1 缺口熔断）
- `goal_service.py` 接线：
  - `_contract_text` 契约节增 `("evidence", "外部证据（完成前必须验证）")`（限长 1000，其余 400）；verifier prompt 契约节同步增行
  - `_review_completion` 两处「将 return True」前过 `await self._evidence_allows_completion(goal)`：无 evidence 要求 → True；评估 → 写 `last_round.evidence_results`；无硬失败 → True；有硬失败 → `next_action = "补齐外部证据：…"` + `gap_fingerprint` 补齐 → False（本轮不完成，下一轮补齐）
  - `_round_request_text` 两模式追加 `[外部证据]` 块（列失败 requirement + detail，要求补齐不得伪造声明）
  - `_build_delivery_summary` 增 `### 外部证据` 节（全过「全部满足（N 项）」/ 列失败项；无 evidence_results 不出节）

### 2.3 G21 结果收件箱 + 崩溃恢复对账（`goal_inbox.py`（新） / `task_recovery.py` / `goal_repository.py` / `main.py`）

- 新只读读模型 `build_goal_inbox(repo=None, now=None, recent_days=7, limit=20)`：
  - 四桶：`awaiting_acceptance`（AWAITING_ACCEPTANCE，needs_action=True）/ `needs_attention`（BLOCKED / FAILED / USAGE_LIMITED，带 reason_code/reason_detail）/ `recovered`（PAUSED 且 `status_reason.code == "restart"`）/ `recent_completed`（COMPLETED 且 completed_at ≥ now − recent_days，按 completed_at desc）
  - item 9 字段 `{goal_id, name, status, reason_code, reason_detail, summary, updated_at, completed_at, needs_action}`；`_reason` 优先 status_reason → block_reason → last_error；summary 限 300 字
  - `counts` 四桶全量 + total（limit 只截桶不截计数）；`recovery` = `task_recovery.get_last_recovery_report()`
- 路由 `GET /api/v1/goals/inbox?recent_days=7&limit=20`（recent_days 1–90 / limit 1–100，越界 422）：**注册在 `/{goal_id}` 之前**，API 测试锁定路由顺序
- `task_recovery.py`：模块级 `_last_recovery_report` + `get_last_recovery_report()`（深拷贝）；`recover_interrupted_goals` 每目标记录 `{"goal_id", "reason": "lease_expired"|"orphan"|"waiting", "settled_rounds": n}` 写入报告（`recovered_at` + goals + orphaned_rounds）；新增 `recover_orphaned_goal_rounds(goal_repo=None) -> int` —— `repo.find_goals_with_orphaned_open_rounds()`（`completed_at IS NULL AND g.status != 'running'`）逐个 `settle_interrupted_rounds` 并入报告 `orphaned_rounds`（只结算账本/轮次，不改目标状态，幂等）
- `main.py` `is_leader` 启动恢复块接线 `recover_orphaned_goal_rounds()`（fail-open try/except）

### 2.4 G22 fresh-context handoff 强化（`goal_service.py::_fresh_context_text`）

- 预算行：`预算：轮次 {current_round}/{max_rounds}，tokens {total_tokens_used}/{max_tokens}，时限 {max_hours}h`
- 待达成检查点附验证 hint：`- desc（验证：verification_command or file_path）`（截 80）
- 上轮 `budget_cut` → `截断：上一轮因 {budget_cut} 预算触顶提前终止（部分进展已保留）。`
- `复核意见：{llm_review}`（`_truncate_handoff_field` 限长；与摘要来源重复时不加）
- 近 3 轮轨迹：`最近轮次：第 1 轮 成功 1/2｜verdict incomplete；第 2 轮 成功 3/3｜截断 token-budget`
- 证据缺口：`证据缺口：{硬失败 requirements 前 5 条 join}`（advisory / passed 不报）

## 3. 测试与门禁

- 新增 `backend/tests/unit/test_goal_evidence.py`（17 例）：requirement 解析（file/cmd/manual 顺序、空输入、10 条上限、裸前缀落 manual、大小写不敏感）/ file 评估（存在、glob 多项、缺失、绝对路径忽略 cwd）/ cmd 评估（退出 0、非 0 附输出尾、超时）/ manual advisory / `hard_failures` 过滤 / fingerprint 确定性顺序无关 / `EvidenceResult` 往返
- 新增 `backend/tests/unit/test_goal_lifecycle_p3.py`（19 例）：G19 条件构造 + file（exists、modified_within 用 `os.utime` 显式设 mtime 脱离真实时钟、`~` 展开、空 path）+ task（成功窗口、failed、过期/未来、缺行/异常）+ 诊断文案 / G21 收件箱四桶 counts 与排序、limit 截桶不截计数、恢复报告深拷贝、孤儿开放轮结算幂等 / G22 budget 行、hint、budget_cut、复核意见去重、近 3 轮轨迹、证据缺口行
- `backend/tests/api/test_autonomous_goals_routes.py` 追加 `TestGoalsP3Routes`（6 例）：file+task 条件创建 201 持久化 / 非法 file 与 task 参数 422 / `contract.evidence` 创建回读 / `GET /goals/inbox` 200 结构（路由顺序锁定）/ `recent_days=0` 422
- 回归：main 侧 P3 三文件 63 passed；goal/task 全量 18 文件 363 passed；architecture-check 通过（基线按棘轮协议更新：router 1683→1741、main 2377→2389、goal_service 3415→3557）；ruff 0.4.4 全 backend 干净（PTH111/PTH117/PTH204/PTH207→pathlib、PLR0911 收敛 return、PT018 拆断言）；py38 危险扫描 0
- CI：main run 52756723216 全绿
- win7（py3.8 + pydantic 1.x）：cherry-pick 仅 `architecture-baseline.json` 冲突（保 win7 实值 + 更新 router 1781 / main 2727 / goal_service 3557）；py38 相关 10 文件 247 passed、ruff 干净、py38 危险扫描 0、architecture-check 通过（124 baselined）；CI 全绿

## 4. 遗留

- 事件条件仅 file/task 两种；condition watcher 的推送式触发（免轮询）未做，仍依赖调度器 tick 评估
- 收件箱为只读聚合，无「一键处理」动作（accept / resume / dismiss 动作仍走既有端点）；前端未接入 inbox 视图
- 对账报告仅内存态（进程重启后首次恢复写入），不做持久化与历史查询；`orphaned_rounds` 结算不改目标状态
- 证据 `cmd` 在宿主 shell 执行，无沙箱与白名单；secret 注入面由既有 session 权限模型覆盖
