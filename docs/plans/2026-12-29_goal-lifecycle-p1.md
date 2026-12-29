# 目标（闲时目标）生命周期 P1：验收与预算护栏（v56 后续，无新迁移）

- **日期**：2026-12-29
- **分支**：`feat/goal-lifecycle-p1`（worktree `.worktrees/feat-goal-lifecycle-p1`）
- **前置**：P0 已合并（main `6cceb7967` / win7 `dfbed218a` / §261 归档 `3f5d1ea21`）
- **范围**：`backend/services/goal_service.py`、`goal_verifier.py`、新 `goal_budget_infer.py`、`api/autonomous_goals_router.py`、`domain/autonomous_goals.py`、前端 `goalApi/GoalDetailPage`

## 1. 背景与目标

P0 交付后的 P1 纵深（对应 §261 §4 遗留清单的可行子集）：

- **G1 verifier 强化**：证据窗口（工具活动/门禁/上轮复核进 prompt）；LLM 响应解析失败独立来源 `parse-failed`（与传输/调用失败分开计数、各自熔断）；连续 `not_met` 达 5 轮熔断（notMetStreak，不论缺口是否相同）
- **G2 轮内预算硬栅栏**：`execute_round` 任务间预算检查 + 任务执行中看门狗（`interrupt_event` 优雅中断），触顶即停止派发剩余任务（部分进展保留），`ExecutionRound.budget_cut` 记录维度
- **G3 无进展 nudge 两阶段**：尾部连续无进展 ≥1 轮 → 下一轮请求注入 `[无进展提醒]`（改变策略）；≥3 轮仍自动阻塞（既有）
- **G4 显式预算识别**：从目标描述/契约文本推断显式数值上限（最多 N 轮 / N 小时内 / N 分钟内 / N 天 / N 万 tokens），只收紧不放宽、含糊措辞不推断
- **G5 运行中追加检查点 + 定义漂移护栏**：`POST /goals/{id}/checkpoints`（追加验收标准、刷新 approved_digest、上限 30、终态 400）+ 执行前 `approved_digest` 比对（绕过 update 路径的定义改写 → BLOCKED `definition-drift`）

**不做**：LLM wrap-up 收尾回合、自动 WAIT 生成、失败 incident 归并、事件触发、外部证据验收契约（留 P2）；**无新迁移**（全部复用 v56 列/JSON 字段）。

## 2. 技术方案

### 2.1 G1 verifier（`goal_verifier.py` + `goal_service.py`）

- `build_verifier_prompt` 最近轮次行补：`本轮无工具动作`（`tool_activity=False`）/`上轮复核：{verdict}`/`门禁失败：{command}`（各限长；仍 3 轮有界）
- `_parse_verdict` 不可解析 → `replace(fallback, source="parse-failed", confidence=0.0, reasoning=...)`（fail-open 保持：is_complete 仍取启发式，`vetoes()` 仅认 `source=="llm"`，无检查点完成路径仅认 `source=="llm"`）
- `GoalService`：`VERIFIER_PARSE_FAILURE_THRESHOLD = 3` / `CONSECUTIVE_NOT_MET_THRESHOLD = 5`；`_verifier_parse_failure_streak`（尾部连续 parse-failed，跳过未跑轮，非 parse-failed 打断）；`_consecutive_not_met_streak`（尾部连续 `verifier_verdict=="not_met"` 且 source ∉ {failed, parse-failed}）；`_round_breaker_reason` 顺序：同缺口（3）→ 连续 not_met（5）→ 解析失败（3）→ 调用失败（3），均 `VERIFIER_IMPOSSIBLE`

### 2.2 G2 轮内预算硬栅栏（`goal_service.py`）

- `BUDGET_WATCH_INTERVAL_SECONDS = 15.0`；`_round_budget_exceeded(goal, tokens_used, elapsed_seconds) -> Optional[(code, detail)]`（max_tokens / active-seconds+本轮已耗时 ≥ max_hours）
- `execute_round`：每任务开始前检查（token 用 `tracker.session_usage_since(usage_session_id, since_ms) - tokens_before`；时长 `utc_now()-started_at`）→ 触顶 `budget_cut=code` break；任务执行期间创建 `_budget_watchdog`（每 15s 检查，触顶 `interrupt_event.set()` 优雅中断子代理并记录维度），`finally` 取消清理；任务返回后若触顶 → break
- `ExecutionRound` 新可选字段 `budget_cut: Optional[str]`（to_dict/from_dict 兼容）；轮结果照常返回，外层 `_budget_stop_reason` 在轮边界收口 PAUSED

### 2.3 G3 无进展 nudge（`goal_service.py`）

- `_derived_no_progress_streak(rounds)`：反向扫尾部轮，无进展 = `tasks_succeeded<=0` 且 `checkpoints_verified` 未超前轮；`usage_limited` 为断点
- `_round_request_text`：streak≥1 追加 `[无进展提醒]`（说明连续 N 轮无进展 + 要求改变策略 + 连续 3 轮自动阻塞）；既有 streak≥3 自动 BLOCKED 与 driver 阈值 3 不变

### 2.4 G4 显式预算识别（新 `backend/services/goal_budget_infer.py`）

- `infer_explicit_budget(text) -> Dict[str, Any]`：正则白名单（「最多/不超过/至多 N 轮|小时|分钟|天|tokens|万 tokens」与「N 轮|小时|分钟|天|tokens 以内/之内/内」）；只认阿拉伯数字；天→×24h、分钟→/60、万→×10000；钳到合法区间（rounds 1..1000 / hours 0.1..24 / tokens 1000..1e8）
- `create_goal`：文本 = description + contract 非空字段；`_tighten_budget_with_inference` 只收紧（推断值 < 当前值才覆盖），日志记录

### 2.5 G5 追加检查点 + 定义漂移护栏

- `GoalReasonCode.DEFINITION_DRIFT = "definition-drift"`；`_definition_drift_detail(goal)`（`approved_digest` 为空跳过；`compute_approved_digest(goal) != approved_digest` → 说明）；`_execute_loop` 条件复核后 / `run_single_round` skip 集后检查 → `_apply_auto_block(..., DEFINITION_DRIFT)`（loop 路径 CAS；续跑返回 "blocked"）
- `GoalService.append_checkpoints(goal_id, checkpoints)`：终态 400；id 去重后为空 400；总数 > 30 400；追加后 `update_goal`（刷新 digest）
- 路由 `POST /goals/{goal_id}/checkpoints`（`AppendCheckpointsIn{checkpoints: List[CheckpointIn]}`，空列表 400；幂等回执）
- 前端：`goalApi.appendCheckpoints`；`GoalDetailPage` 检查点卡加内联「追加检查点」（每行一条 `type=custom`）

### 2.6 测试

- `backend/tests/unit/test_goal_lifecycle_p1.py`（verifier parse-failed 来源 / prompt 证据窗口 / not_met streak / parse streak / 预算触顶 helper / 推断纯函数全套 / create 收紧语义 / nudge 注入 / 派生无进展 streak / append_checkpoints 服务 / definition-drift 续跑 block）
- `backend/tests/api/test_goal_lifecycle_p1_routes.py`（append 端点 200/400/422 与 digest 刷新的路由层验证）
- 更新：`test_goal_verifier.test_unparseable_falls_back`（source=parse-failed）
- 前端：tsc 即可（无新组件单测）

## 3. 实施步骤

- [x] 步骤 1：G1 verifier（parse-failed / 证据窗口 / streak 熔断）
- [x] 步骤 2：G2 轮内预算栅栏（ExecutionRound.budget_cut + execute_round + watchdog）
- [x] 步骤 3：G3 无进展 nudge
- [x] 步骤 4：G4 显式预算识别（新模块 + create_goal 接线）
- [x] 步骤 5：G5 append_checkpoints（服务/端点/前端）+ definition-drift 护栏
- [x] 步骤 6：后端测试 + ruff + py38 扫描
- [x] 步骤 7：前端 tsc/eslint/architecture-check
- [ ] 步骤 8：提交 + PR + CI
- [ ] 步骤 9：win7 同步（cherry-pick + 适配）
- [ ] 步骤 10：文档归档（§262）+ 删 plan

## 4. 风险评估

- 无迁移；`goal_service.py` 行数增长（当前 2898）→ 基线按棘轮协议更新
- win7 兼容：新增均为纯 Python（正则/字符串/asyncio），无 pydantic v2 专有语法（`AppendCheckpointsIn` 用普通 List 字段，空列表在端点校验）
- verifier `source` 新枚举值 `parse-failed`：旧轮记录无该值不受影响；`vetoes()`/无检查点完成判定均不受影响（fail-open 语义保持）
