# 263 — 目标（闲时目标）生命周期 P1：验收与预算护栏

> 前置：P0（§261，main `6cceb7967` / win7 `dfbed218a`）。P1 对应 §261 §4 遗留清单的可行子集：verifier 强化、轮内预算硬栅栏、无进展 nudge、显式预算识别、运行中追加检查点 + 定义漂移护栏。
> 交付：PR #4094（squash `e74848a30`）；win7 同步 #4097（cherry-pick `a49d77bef` + 基线适配 `13e7afbb8`，squash `b81e17056`）。**无新迁移**（全部复用 v56 列 / JSON 字段）。

## 1. 背景

P0 完成后无人值守闭环可用，但仍有五类护栏缺口：

- verifier 复核只看结论不看证据，且 LLM 响应不可解析时与调用/传输失败混为一谈（同一熔断计数）；连续 not_met 无独立上限
- 预算（max_tokens / max_hours）只在轮边界检查 —— 一轮内多个任务可以连续超支
- 连续无进展（0 成功任务、检查点不前进）直到第 3 轮才自动阻塞，中途没有任何策略提醒
- 用户描述里的显式预算（「最多 5 轮」「2 小时内」「50 万 tokens 以内」）不会被识别，只能靠手填预算表单
- 目标执行中无法追加验收检查点；定义被绕过 update 路径改写后没有护栏

## 2. 改动

### 2.1 G1 verifier 强化（`backend/services/goal_verifier.py` + `goal_service.py`）

- **证据窗口**：`build_verifier_prompt` 最近轮次行补三项证据（仍 3 轮有界、各限长）：`本轮无工具动作`（该轮 `tool_activity=False`）、`上轮复核：{verdict}`、`门禁失败：{gate command}`
- **解析失败独立来源**：`_parse_verdict` 不可解析 → `replace(fallback, source="parse-failed", confidence=0.0, reasoning="verifier 响应无法解析（非 JSON），回落检查点启发式")`。fail-open 语义保持：`is_complete` 仍取启发式结果，`vetoes()` 与无检查点完成路径仅认 `source=="llm"`
- **双 streak 熔断**：`VERIFIER_PARSE_FAILURE_THRESHOLD = 3`、`CONSECUTIVE_NOT_MET_THRESHOLD = 5`；`_verifier_parse_failure_streak`（尾部连续 parse-failed，跳过未跑轮、非 parse-failed 打断）、`_consecutive_not_met_streak`（尾部连续 `verifier_verdict=="not_met"` 且 source ∉ {failed, parse-failed}，跳过空 verdict）；`_round_breaker_reason` 判定顺序：同缺口（3）→ 连续 not_met（5）→ 解析失败（3）→ 调用失败（3），均以 `VERIFIER_IMPOSSIBLE` 阻塞

### 2.2 G2 轮内预算硬栅栏（`goal_service.py`）

- 常量 `BUDGET_WATCH_INTERVAL_SECONDS = 15.0`；新 helper `_round_budget_exceeded(goal, tokens_used, elapsed_seconds) -> Optional[(code, detail)]`（`TOKEN_BUDGET`：max_tokens；`TIME_BUDGET`：`_active_seconds(goal) + elapsed >= max_hours`）
- `execute_round` 三处检查：
  1. 每个任务开始前检查（token 用 `tracker.session_usage_since(usage_session_id, since_ms) - tokens_before`，时长 `utc_now() - started_at`）→ 触顶记 `budget_cut` 并 break（部分进展保留）
  2. 任务执行期间起 `_budget_watchdog` 后台协程（每 15s 检查；触顶写 `watchdog_state["cut"]` 并 `interrupt_event.set()` 优雅中断子代理；闭包变量以默认参数绑定满足 ruff B023），`finally` 中 cancel 并吞 `CancelledError`
  3. 任务返回后若看门狗已标记触顶 → 记 `budget_cut` 并 break
- `ExecutionRound` 新可选字段 `budget_cut: Optional[str] = None`（`to_dict`/`from_dict` 兼容）；两处返回均带 `budget_cut`。轮结果照常持久化，外层 `_budget_stop_reason` 在轮边界收口 PAUSED

### 2.3 G3 无进展 nudge（`goal_service.py`）

- `_derived_no_progress_streak(rounds)`：反向扫尾部轮，无进展 = `tasks_succeeded <= 0` 且 `checkpoints_verified` 未超前轮（`usage_limited` 为断点）
- `_round_request_text`：streak ≥ 1 时在反馈块后追加 `[无进展提醒]`（说明连续 N 轮无进展、要求改变策略、连续 3 轮将自动阻塞）；既有 streak ≥ 3 自动 BLOCKED 与 continuation driver 阈值 3 不变

### 2.4 G4 显式预算识别（新 `backend/services/goal_budget_infer.py`）

- `infer_explicit_budget(text) -> Dict[str, Any]`：正则白名单，前缀式（「最多 / 不超过 / 至多 / 超过 … N 轮 | 小时 | 分钟 | 天 | (万) tokens」，边界词与数字间允许 ≤6 个非数字字符）与后缀式（「N 轮 | 小时 | 分钟 | 天 | (万) tokens 以内 / 之内 / 内」）；只认阿拉伯数字；换算：天 ×24h、分钟 /60、万 ×10000；钳到合法区间（`MAX_ROUNDS_RANGE=(1,1000)`、`MAX_HOURS_RANGE=(0.1,24.0)`、`MAX_TOKENS_RANGE=(1000,100_000_000)`）
- `create_goal`：`_tighten_budget_with_inference(budget, description, contract)` —— 文本 = description + contract 非空字段，**只收紧不放宽**（推断值 < 当前值才覆盖），含糊措辞不推断

### 2.5 G5 追加检查点 + 定义漂移护栏

- `GoalReasonCode.DEFINITION_DRIFT = "definition-drift"`；`_definition_drift_detail(goal)`（`approved_digest` 为空跳过；`compute_approved_digest(goal) != goal.approved_digest` → 返回说明）。`_execute_loop` 条件复核后与 `run_single_round` skip 集后各设一道闸：命中 → `_apply_auto_block(goal, DEFINITION_DRIFT, detail)`（loop 路径带 `expected_revision` CAS，续跑路径返回 `"blocked"`）
- `GoalService.append_checkpoints(goal_id, checkpoints)`：终态拒绝（400）、按 id 去重后为空拒绝（ValueError "non-empty"）、超 `MAX_CHECKPOINTS_PER_GOAL = 30` 拒绝（ValueError "limit"）；追加后走 `update_goal`（刷新 `approved_digest`，合法改写不触发漂移）
- 路由 `POST /goals/{goal_id}/checkpoints`（`AppendCheckpointsIn{checkpoints: List[CheckpointIn]}`，空列表 400，幂等回执 `append_checkpoints`，ValueError → 400）
- 前端：`goalApi.appendCheckpoints(goalId, checkpoints)`；`GoalDetailPage` 检查点卡内联 textarea +「追加检查点」按钮（每行一条 `type=custom`，completed/failed/cancelled 隐藏）

## 3. 测试与门禁

- 新增 `backend/tests/unit/test_goal_lifecycle_p1.py`（33 例：parse-failed 来源与 prompt 证据窗口 / not_met 与 parse streak 熔断 / `_round_budget_exceeded` 与 `budget_cut` / 无进展 nudge 与派生 streak / 推断纯函数全套 / create 收紧语义 / append_checkpoints 服务 / definition-drift 续跑 block）
- 新增 `backend/tests/api/test_goal_lifecycle_p1_routes.py`（4 例：append 200 且 digest 刷新 / 空列表 400 / 终态 400 / 非法检查点 422）
- 更新 `backend/tests/unit/test_goal_verifier.py`：`test_unparseable_falls_back` 断言 `confidence == 0.0`、`source == "parse-failed"`
- 回归：目标 pytest 68 passed / tsc / eslint / architecture-check（基线按棘轮协议更新：main router 1683、goal_service 3236；win7 router 1723、goal_service 3236）
- CI：main run 52507864251 全绿；win7 run 52512491284 全绿（Backend py3.8 24m / Frontend 26m）
- win7（py3.8 + pydantic 1.10.13）：cherry-pick 仅 `architecture-baseline.json` 冲突（取 win7 侧按实值适配）；相关 pytest 171 passed、py38 危险扫描 0、ruff 干净

## 4. 遗留 / P2 后续

- LLM wrap-up 收尾回合（当前交付摘要为确定性汇编）
- 自动 WAIT 生成 + 活动续期、continuation rearm generation 不变量
- 失败 incident 归并、事件触发条件（standing intents / condition watcher / source→trigger→agent）
- 外部证据验收契约、结果收件箱、崩溃对账、handoff 强化
