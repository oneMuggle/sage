# 264 — 目标（闲时目标）生命周期 P2：收尾回合 / 自动等待与续期 / 驱动代际不变量 / 阻塞归并

> 前置：P1（§263，main `e74848a30` / win7 `b81e17056`）。P2 对应 §263 §4 遗留清单的前半：LLM wrap-up 收尾回合、自动 WAIT 生成 + 活动续期、continuation rearm generation 不变量、失败 incident 归并。
> 交付：PR #4099（squash `4aa9d9896`）；win7 同步 #4100（cherry-pick `fb0637895`，squash `50bff11ce`）。**无新迁移**（全部复用既有列 / JSON 字段）。

## 1. 背景

P1 完成后目标执行的正确性与预算护栏齐备，但运行尾巴上还有四类体验/稳健性缺口：

- 目标完成/待验收时的 `delivery_summary` 只有确定性汇编（检查点完成度 + 轮次统计），没有人读的收尾叙述
- 无进展轮直接计入无进展熔断，哪怕目标会话此时仍有活跃后台作业（轮次空转往往只是在等后台任务）；WAIT 的硬到期从进入等待起算，长作业每 30 分钟会被误唤醒一次
- `GoalContinuationDriver` disarm 后再 arm 时，旧代际的在途 `_drive` 循环与新循环并存，可能重复跑轮
- 同一阻塞原因反复发生（用户 resume 后又阻塞）时，每次通知看起来都像第一次，看不出是「同一原因第 N 次」

## 2. 改动

### 2.1 G15 LLM 收尾回合（`backend/services/goal_wrapup.py` + `goal_service.py`）

- 新模块 `goal_wrapup.py`（结构仿 `goal_verifier.py`）：`WRAPUP_MAX_TOKENS = 512`、`WRAPUP_TIMEOUT_SECONDS = 60.0`、`WRAPUP_MAX_CHARS = 600`、`DELIVERY_SUMMARY_LIMIT = 4000`、`WRAPUP_SECTION_TITLE = "### 收尾总结（LLM）"`
- `build_wrapup_prompt(goal, checkpoint_report, base_summary)`：名称/描述/契约（验收标准、停止条件）/检查点报告（[通过]/[未通过] 逐条）/最近轮次 + 确定性摘要，要求输出 ≤ 200 字中文收尾总结（纯文本，无 markdown 标题）；无检查点/无轮次时给兜底文案
- `GoalWrapup.summarize(goal, report, base_summary) -> Optional[str]`：tool-less 收尾总结，`complete_utility(task_type="general")`（注入 `llm_client` 失败退回默认客户端再试一次；无端点/异常/空文本/超时 `asyncio.wait_for` 一律返回 None，**fail-open**）；输出经 `_clean_wrapup` 去代码围栏、压空白、限 600 字
- `append_wrapup(base_summary, narrative) -> str`：追加 `\n\n### 收尾总结（LLM）\n` 节，整体 `[:4000]`；超限时先截确定性摘要为 LLM 节预留空间（保证收尾总结不被吞掉）；空 narrative 原样返回 base
- 服务接线：`GoalService.__init__` 增 `goal_wrapup=` 构造参数注入 `self.wrapup`（默认 `GoalWrapup()`；测试可置 `svc.wrapup = None` 跳过）；`_complete_or_await_acceptance` 改 `async`，先算确定性摘要再经 `_summarize_wrapup` → `append_wrapup` 追加 LLM 节：
  - `require_acceptance` 分支：`transition_to_awaiting_acceptance(goal_id, summary)` 落摘要
  - completed 分支：`try_update_terminal_status` 不写 `delivery_summary` 列，故先 `_save_goal_cas` 持久化 `goal.delivery_summary`（CAS 被丢弃则放弃）
  - LLM 总结绝不影响完成判定与状态迁移 —— 失败仅保留确定性摘要；两处调用方（`_execute_loop` 完成分支、`run_single_round` `_review_completion` 分支）改 `await`

### 2.2 G16 自动 WAIT 生成 + 等待活动续期（`goal_service.py`）

- 常量 `AUTO_WAIT_REASON = "自动等待：目标会话仍有活跃后台作业"`、`WAIT_RENEW_MIN_INTERVAL_SECONDS = 60.0`
- `_maybe_auto_wait(goal, expected_revision=None) -> str`：`job_registry` 非 None 且 `goal.session_id` 且 `_session_has_live_jobs(goal.session_id)` 时，直接改 `goal.status = WAITING`、`wait_on = {"kind": "session", "session_id": ..., "since": ...}`、`status_reason = {"code": WAIT, "detail": AUTO_WAIT_REASON}` 并按 `expected_revision` 走 CAS 落库；返回三值 `"none"`（条件不满足）/ `"waiting"`（落库成功）/ `"discarded"`（CAS 冲突丢弃）；异常降级 `"none"`
- 接线两处（无进展判定处）：`run_single_round` 在 `_save_goal_cas`（PAUSED 落库）之后、`_round_made_no_progress → "blocked"` 之前，若 `_maybe_auto_wait(goal, revision) == "waiting"` → 返回 `"waiting"`（驱动保持 armed 并轮询）；`_execute_loop` 无进展 streak 判定处同样检查，进入自动等待后 `claim_held=False; continue`（循环顶 WAITING 分支 → `_park_until_wait_resolved`）
- `_wait_target_active(wait_on) -> bool`：活跃性判据（不含硬到期）—— job：`status_of(job_id)` 非终态；session/delegation：读 `wait_on["session_id"]` 调 `_session_has_live_jobs`；pid：`_pid_alive(pid)`；`seconds`/未知类型/registry 缺失/异常一律 False
- `_renew_wait_if_active(goal) -> bool`：`wait_on` 为 dict 且 `kind in {"session","delegation","job","pid"}`、`since` 可解析且距今 ≥ 60s（节流防轮询写库）、`_wait_target_active` 为真 → `wait_on["since"] = utc_now().isoformat()` 写回（异常降级 False）
- 接线（每处在 `_wait_barrier_met(goal)` 之前调用）：`resolve_met_waits`、`_park_until_wait_resolved` 循环体、`run_single_round` 的 WAITING 分支
- 语义：硬到期 `MAX_BARRIER_WAIT_SECONDS` 从「最后一次观察到的活动」起算 —— 等待对象仍活跃就续期，避免长作业每 30 分钟被误唤醒；`seconds` 类型不续期（语义即固定时长）；无 job_registry 时不活跃 → 不续期，保持既有 fail-open 到期行为

### 2.3 G17 continuation rearm 代际不变量（`goal_continuation_driver.py`）

- `self._generation: Dict[str, int] = {}`；`_bump_generation(session_id)` 自增；`arm()` 与 `disarm()` 末尾 bump
- `_drive(session_id, delay)`：开始时记 `my_gen`，`while` 条件加 `self._generation.get(session_id, 0) == my_gen` —— disarm→arm 后旧代际循环下一次迭代即退出，防止两条驱动循环并存重复跑轮
- 避免「旧任务未退出时新 arm 的 `_schedule` 因 `_inflight` 单飞冲突被跳过导致无人驱动」：`_schedule` 记录 `_inflight_generation[session_id] = 当前代际`；`_on_done` 弹栈后若 `scheduled_gen != 当前代际 and is_armed and session_id not in self._halted` 则 `_schedule(session_id, 0.0)` 续上驱动

### 2.4 G18 失败 incident 归并（`goal_service.py` + `notification_outbox.py`）

- `_block_repeat_count(goal, code)`（staticmethod）：从 `goal.status_reason`（或 `goal.block_reason`）读上一阻塞 `code`/`repeat`；同 `code` → `repeat = prev + 1`（`repeat` 非数字按 1 兜底，再 +1 得 2），否则 1
- `_apply_auto_block`：`block = BlockReason(code, detail).to_dict()`；`block["repeat"] = str(repeat)`；`goal.block_reason = block; goal.status_reason = dict(block)` —— 落库逻辑（CAS/普通 update）不变；`status_reason` 仍为 `Dict[str, str]`，`repeat` 存字符串数字
- `push_goal_notification`：blocked 状态时若 `repeat` > 1，通知标题追加 `（同一原因第 {n} 次阻塞）`；payload 增 `repeat` 字段（非法值兜底 1）；首次阻塞标题不变
- 兼容：`BlockReason.from_dict` 只读 code/detail，忽略多余键；`resume_execution` 清空 `block_reason/status_reason` → 计数清零（新阻塞周期从 1 起）

## 3. 测试与门禁

- 新增 `backend/tests/unit/test_goal_wrapup.py`（18 例）：wrapup prompt 证据/空证据兜底 / `append_wrapup` 空 narrative·超长截 base·空 base·超长 narrative / `GoalWrapup.summarize` 成功清理·空输出·注入失败·默认客户端失败退回兜底一次·超时·无端点·截断 / 服务接线待验收·完成持久化·异常仍收口·wrapup=None 跳过
- 新增 `backend/tests/unit/test_goal_lifecycle_p2.py`（24 例）：`_maybe_auto_wait` 三分支 / `_wait_target_active` kind 全分支·registry 缺失与异常·pid / `_renew_wait_if_active` 活跃续期·60s 节流·不活跃·seconds 不续期·坏 since·job 续期 / `run_single_round` 有活跃作业 → waiting、无 → blocked / G18 `_block_repeat_count` 全分支·`_apply_auto_block` repeat JSON 与 CAS 丢弃·通知标题/payload.repeat/兜底
- 更新 `backend/tests/unit/test_goal_continuation_driver.py`：追加 `TestRearmGeneration`（G17 旧代际退出 + done_callback 跨代际续调度）
- 回归：main 侧 pytest 三文件 62 passed → goal 全量 22 文件 391 passed；architecture-check 通过（基线按棘轮协议更新：main `goal_service.py` 3236 → 3415；win7 取 win7 侧 scheduler 2073 + goal_service 3415）；ruff 全 backend 干净；py38 危险扫描 0
- CI：main run 52711344800 全绿；win7 run 52715832447 全绿
- win7（py3.8 + pydantic 1.10.13）：cherry-pick 仅 `architecture-baseline.json` 冲突（保 win7 侧 scheduler.py 2073 实值 + goal_service 3415）；P2 相关 6 文件 145 passed、更广 goal 回归 15 文件 241 passed、py38 危险扫描 0、ruff 干净、architecture-check 通过（123 baselined）

## 4. 遗留

§263 §4 遗留清单剩余项（P3 候选，未做）：

- 事件触发条件（standing intents / condition watcher / source→trigger→agent）
- 外部证据验收契约、结果收件箱、崩溃对账、handoff 强化
- 失败 incident 归并仅覆盖自动阻塞（`_apply_auto_block`）来源；运行失败等其他 incident 来源未纳入合并
