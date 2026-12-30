# 闲时目标生命周期 P3：事件触发条件 / 外部证据验收 / 结果收件箱与崩溃对账 / handoff 强化

> 状态：进行中（实施完成后并入 `docs/technical/265-goal-lifecycle-p3.md` 并删除本文件）

## 背景与目标

P0（v56）、P1（verifier 强化 / 轮内预算栅栏）、P2（LLM 收尾 / 自动 WAIT / 驱动代际 / 阻塞归并）已双分支交付。P3 补齐 P0–P2 遗留清单里的四件事，全部复用既有列/JSON 字段，**无新迁移**：

1. **G19 事件触发条件**：`execution_conditions` 新增 `file`（文件到达/新近修改）与 `task`（定时任务最近成功执行）两种条件类型，让「等某个文件出现 / 等某个任务跑完」这类外部事件可直接作为目标触发条件，配合既有 CONDITIONAL 模式与调度器评估闭环，形成 source → trigger → agent 的事件驱动入口。
2. **G20 外部证据验收契约**：`GoalContract` 新增 `evidence` 字段（每行 `file <glob>` / `cmd <command>` 的声明式证据要求）；完成判定前由确定性评估器逐条验证，硬失败（file 不存在 / cmd 非 0 退出）阻断完成并写入本轮 `evidence_results`，下一轮提示词列出缺口要求补齐；advisory 项（无法机检的行）只透传提示不阻断。
3. **G21 结果收件箱 + 崩溃对账报告**：新增只读读模型 `GET /goals/inbox`，把「待验收 / 需要关注（blocked+failed+usage_limited）/ 崩溃恢复（paused 且 reason=restart）/ 近期完成」四桶结果聚合给用户；`task_recovery` 记录结构化启动对账报告（每目标恢复原因 + 结算轮数），并新增孤儿开放轮账本清理（非 RUNNING 目标残留的 open 账本行 + 轮次结算）。
4. **G22 handoff 强化**：`_fresh_context_text` 的「上一轮交接」增补预算行、待达成检查点附验证 hint、`budget_cut` 提示、近 3 轮轨迹、llm_review 复核行与外部证据缺口提示，减少跨轮上下文丢失与重复踩坑。

## 涉及的文件与模块

| 文件 | 变更 |
|---|---|
| `backend/domain/execution_conditions.py` | G19：`ConditionType.FILE="file"` / `TASK="task"` + `file_condition()` / `task_condition()` 快捷构造 |
| `backend/services/condition_evaluator.py` | G19：`_evaluate_file` / `_evaluate_task` 分支 + `_get_condition_detail` 两分支诊断 |
| `backend/api/autonomous_goals_router.py` | G19：`_validate_condition_params` file/task 校验、`ExecutionConditionPayload.type` Literal 扩展；G20：`ContractPayload.evidence`（max_length 4000）+ `to_domain` + 提案预览契约行；G21：`GET /goals/inbox`（声明在 `/{goal_id}` 之前） |
| `backend/domain/autonomous_goals.py` | G20：`GoalContract.evidence`（is_empty/to_dict/from_dict）、`ExecutionRound.evidence_results`（to_dict/from_dict） |
| `backend/services/goal_evidence.py`（新） | G20：`parse_evidence_requirements` / `EvidenceResult` / `evaluate_evidence`（确定性 file/cmd 评估，永不抛错） |
| `backend/services/goal_verifier.py` | G20：verifier prompt 契约节增 evidence 行 |
| `backend/services/goal_service.py` | G20：`_contract_text` 增 evidence 行；`_review_completion` 完成闸门接 `_evidence_allows_completion`；`_round_request_text` 追加 `[外部证据]` 块；`_build_delivery_summary` 加 `### 外部证据` 节；G22：`_fresh_context_text` 强化 |
| `backend/services/goal_inbox.py`（新） | G21：`build_goal_inbox` 只读读模型（四桶 + counts + recovery） |
| `backend/services/task_recovery.py` | G21：`_last_recovery_report`/`get_last_recovery_report()`；`recover_interrupted_goals` 记录每目标明细；新增 `recover_orphaned_goal_rounds()` |
| `backend/data/goal_repository.py` | G21：`find_goals_with_orphaned_open_rounds()` |
| `backend/main.py` | G21：`is_leader` 启动恢复块接线 `recover_orphaned_goal_rounds` |
| `backend/tests/unit/test_goal_lifecycle_p3.py`（新） | G19/G21/G22 单测 |
| `backend/tests/unit/test_goal_evidence.py`（新） | G20 评估器单测（拆分守 800 行棘轮） |
| `backend/tests/api/test_autonomous_goals_routes.py` | G19/G20/G21 路由校验与 inbox 端点测试追加 |
| `backend/tests/unit/test_task_system_batch3d.py` | G22：fresh-context 相关断言按需更新 |
| `architecture-baseline.json` | 相关文件行数基线更新 |

不改：数据库 schema（无 v57）、前端、既有列形状（`execution_conditions` / `rounds` 是 JSON 列，新键无迁移）。

## 技术方案

### G19 事件触发条件（file / task）

- `ConditionType` 增 `FILE = "file"`、`TASK = "task"`。
- 参数契约（router `_validate_condition_params` 与 evaluator 双侧一致）：
  - `file`：`path` 必填非空 str（≤500，支持 `~` 展开）；`mode` ∈ {`exists`（默认）, `modified_within`}；`within_minutes` ∈ (0, 10080]，默认 60。
    - `exists`：`os.path.exists(path)`（`~` 展开）。
    - `modified_within`：存在且 `now.timestamp() - mtime <= within_minutes * 60`。
  - `task`：`task_id` 必填非空 str；`within_minutes` ∈ (0, 10080]，默认 120。
    - 读 `ScheduledTaskRepository.get(task_id)`：`last_status == "succeeded"` 且 `last_run`（ms epoch）满足 `0 <= now_ms - last_run <= within_minutes * 60_000`。
- evaluator：`_evaluate_task` 惰性建 `ScheduledTaskRepository(get_database())`（可经构造参数 `task_repository` 注入测试桩）；`_evaluate_file`/`_evaluate_task` 各自异常由外层 try 兜底为未满足。`_get_condition_detail` 增两分支诊断文本（「文件存在 / 文件不存在」「任务成功于 N 分钟前 / 任务未成功」）。
- 语义：file/task 条件为「瞬时窗口」条件 —— 满足后由既有 CONDITIONAL 调度闭环在下一个 tick 启动目标。

### G20 外部证据验收契约

**契约字段**
- `GoalContract.evidence: str = ""`：`is_empty` 任一字段非空；`to_dict`/`from_dict` 补齐；`ContractPayload.evidence` max_length 4000。
- 提案预览契约行循环增 evidence；`_contract_text` 增 `("evidence", "外部证据（完成前必须验证）")`，evidence 限长 1000（其余 400）；verifier prompt 契约节增 evidence 行。

**证据要求语法（`goal_evidence.py`）**
- 逐行解析（`parse_evidence_requirements(text) -> List[dict]`，上限 10 条）：
  - `file <glob>` → `{"requirement": 原文, "kind": "file", "target": glob}`
  - `cmd <command>` → `{"requirement": 原文, "kind": "cmd", "target": command}`
  - 其他非空行 → `{"requirement": 原文, "kind": "manual", "target": ""}`（advisory）
- `EvidenceResult`：`{requirement, kind, passed, detail, advisory}`（to_dict/from_dict，存进 `ExecutionRound.evidence_results` JSON）。
- `async evaluate_evidence(text, cwd=None) -> List[EvidenceResult]`：
  - file：在 cwd（缺省进程 cwd）下 `glob.glob(target, recursive=True)`；target 无通配符则 `os.path.join(cwd_or_".", target)` 直接 `os.path.exists`；命中→passed，未命中→detail「文件尚未生成：<glob>」。
  - cmd：`asyncio.create_subprocess_shell(cwd=cwd)`，超时 60s；退出 0 → passed；非 0 → detail 附退出码 + 输出尾部（≤500 字）；超时 → detail「超时」。
  - manual：`advisory=True, passed=True`（不阻断，只在下一轮提示里透传）。
  - 任何异常 → 保守 `passed=False`（fail-closed，防伪造完成）但永不抛错。

**闸门接线（goal_service.py）**
- `_review_completion` 两处「将 return True」前改过 `await self._evidence_allows_completion(goal)`：
  - 无 contract / evidence 为空 / 无要求 → True。
  - 评估 → 写 `last_round.evidence_results = [r.to_dict() for r in results]`；全过（advisory 不计）→ True。
  - 有硬失败 → `last_round.next_action = "补齐外部证据：" + "..."`；若 `gap_fingerprint` 空则设 `sha1("|".join(sorted(失败 requirement)))[:12]`（让 P1 的重复缺口熔断自然覆盖证据反复失败）→ 返回 False（本轮不完成，进入下一轮）。
- `_round_request_text`：两种模式都追加 `[外部证据]` 块（存在硬失败时列出 requirements + detail，要求补齐不得伪造声明）。
- `_build_delivery_summary`：`### 外部证据` 节 —— 读 last_round.evidence_results，全过「全部满足（N 项）」，否则列出失败项；无 evidence_results 则不出节。
- `_tighten_budget_with_inference` 暂不纳入 evidence（避免误收紧）。

### G21 结果收件箱 + 崩溃对账

**读模型 `goal_inbox.py`**
- `build_goal_inbox(repo=None, now=None, recent_days=7, limit=20) -> dict`：
  - `awaiting_acceptance`：AWAITING_ACCEPTANCE 全部（needs_action=True）。
  - `needs_attention`：BLOCKED / FAILED / USAGE_LIMITED（needs_action=True），含 reason_code/reason_detail。
  - `recovered`：PAUSED 且 `status_reason.code == "restart"`（needs_action=True，提示人工恢复）。
  - `recent_completed`：COMPLETED 且 completed_at ≥ now - recent_days（needs_action=False，按 completed_at desc，limit）。
  - item 形状：`{goal_id, name, status, reason_code, reason_detail, summary, updated_at, completed_at, needs_action}`；summary = delivery_summary[:300]（completed/awaiting）或 last_error[:300]（blocked/failed）或 status_reason detail。
  - `counts`：四桶长度；`recovery`：`task_recovery.get_last_recovery_report()`（无则 None）。
- 端点 `GET /api/v1/goals/inbox?recent_days=7`：**必须声明在 `/{goal_id}` 路由之前**（FastAPI 路径匹配顺序），用 API 测试锁定。

**task_recovery**
- 模块级 `_last_recovery_report: Optional[Dict[str, Any]]`；`get_last_recovery_report()` 返回拷贝。
- `recover_interrupted_goals` 收集 `entries = [{"goal_id", "reason": "lease_expired"|"orphan"|"waiting", "settled_rounds": n}]`；结束时写入报告（`recovered_at` + goals 列表）。
- 新增 `recover_orphaned_goal_rounds(goal_repo=None) -> int`：`repo.find_goals_with_orphaned_open_rounds()` → 逐个 `settle_interrupted_rounds` + 把结果并入报告的 `"orphaned_rounds"` 字段（不改变目标状态——非 RUNNING 目标的开放账本行仅结算）。
- `goal_repository.find_goals_with_orphaned_open_rounds()`：`SELECT DISTINCT r.goal_id FROM goal_execution_rounds r JOIN autonomous_goals g ON g.id = r.goal_id WHERE r.completed_at IS NULL AND g.status != 'running'`。
- `main.py` `is_leader` 块：现有 `recover_interrupted_goals()` 等调用后增 `recover_orphaned_goal_rounds()`（fail-open try/except 保持）。

### G22 handoff 强化（`_fresh_context_text`）

在现有「上一轮交接」节内追加/强化（既有行格式不动，只插入新行）：
- 待达成检查点行附验证 hint：`- desc（验证：verification_command or file_path）`（截 80）。
- 「## 当前进度」后加预算行：`预算：轮次 {current_round}/{max_rounds}，tokens {total_tokens_used}/{max_tokens}，时限 {max_hours}h`。
- 上一轮若 `budget_cut` → `截断：上一轮因 {budget_cut} 预算触顶提前终止（部分进展已保留）。`
- `复核意见：{llm_review 限长}`（`_truncate_handoff_field`），非空且与 verifier 复核行不重复时追加。
- 近 3 轮轨迹：`最近轮次：第 1 轮 成功 2/3（verifier: incomplete）；…`（紧凑单行，每轮 `#{n} 成功{suc}/{exec}` + 有 verdict 附 `｜verdict` + 有 budget_cut 附 `｜cut`）。
- 若 last_round.evidence_results 有硬失败 → `证据缺口：{失败 requirements join}`。
- 既有测试断言（`test_task_system_batch3d.py::TestG14FreshContext`、`test_goal_lifecycle_p0.py`）必须保持通过。

## 实施步骤

- [x] 1. G19：`execution_conditions.py` 新类型 + 快捷构造；`condition_evaluator.py` 两分支评估与诊断；router 校验与 Literal
- [x] 2. G20 domain：`GoalContract.evidence`、`ExecutionRound.evidence_results`；router `ContractPayload.evidence` + 提案预览；`goal_verifier.py` 契约节
- [x] 3. G20 新模块 `goal_evidence.py`：解析 + 评估（file/cmd/manual）+ 单测
- [x] 4. G20 `goal_service.py` 接线：`_contract_text` / `_review_completion` 闸门 / `_round_request_text` `[外部证据]` / `_build_delivery_summary` `### 外部证据`
- [x] 5. G21 `goal_inbox.py` + router `GET /goals/inbox`（`/{goal_id}` 之前）；`task_recovery` 报告 + `recover_orphaned_goal_rounds`；`goal_repository.find_goals_with_orphaned_open_rounds`；`main.py` 接线
- [x] 6. G22：`_fresh_context_text` 强化 + 既有测试断言回归
- [x] 7. 单测：`test_goal_lifecycle_p3.py`（G19/G21/G22）+ `test_goal_evidence.py`（G20）+ router API 测试追加
- [x] 8. 验证：pytest（sage-backend env）、ruff 0.4.4、architecture-check（更新基线）、py38 hazard 扫描
- [ ] 9. PR → CI → squash 合并 → win7 cherry-pick 同步 → 归档（§265，先重查占用）+ 删计划 → memory → 清理 worktree

## 风险评估与依赖

- **事件条件误触发**：file/task 条件依赖外部状态；评估失败一律按未满足处理（外层 try 兜底），不会误启动。task 条件依赖 `last_status/last_run` 列（既有），只读。
- **证据评估引入完成判定延迟**：仅在「即将完成」时跑一次 file/cmd 检查；cmd 超时 60s 有界；评估失败 fail-closed（宁可多一轮也不放行未验证完成）；重复缺口共享 P1 缺口熔断（gap_fingerprint 复用），不会无限重试。
- **inbox 只读**：纯读模型 + 既有 repo 查询，不改状态；`/{goal_id}` 路由顺序必须以 API 测试锁定。
- **崩溃对账报告**：仅内存态（进程重启后首次恢复写入），不落库；`recover_orphaned_goal_rounds` 只结算账本/轮次，不改目标状态（非 RUNNING 天然安全）。
- **G22 提示词变长**：fresh 文本节制增行（预算 1 行 + 轨迹 1 行 + 复核 1 行 + 截断 1 行），仍受 `_truncate_handoff_field` 限长。
- **win7 兼容**：全部 py38 安全（无 `|` 类型 / match / 新语法），isinstance tuple 用 `# noqa: UP038 — py38 兼容` 或单类型写法。
