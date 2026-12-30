# 闲时目标生命周期 P2：收尾回合 / 自动等待与续期 / 驱动代际不变量 / 阻塞归并

> 状态：进行中（实施完成后并入 `docs/technical/264-goal-lifecycle-p2.md` 并删除本文件）

## 背景与目标

P0（v56 四阶段生命周期 + 正确性修补）与 P1（verifier 强化 / 轮内预算栅栏 / 无进展 nudge / 预算识别 / 追加检查点 + 漂移护栏）已合并。P2 聚焦「目标运行尾巴上的体验与稳健性」四件事，全部复用既有列/JSON 字段，**无新迁移**：

1. **G15 LLM 收尾回合**：目标完成/待验收时，由 tool-less 的 wrap-up 调用生成一段人读收尾总结，追加进 `delivery_summary`（`### 收尾总结（LLM）` 节）。确定性交付摘要仍是底座，LLM 调用任何失败（无端点 / 超时 / 异常）都静默降级为仅确定性摘要（fail-open）。
2. **G16 自动 WAIT 生成 + 等待活动续期**：
   - 无进展轮（`_round_made_no_progress` 为真）但目标会话仍有活跃后台作业时，自动进入 `WAITING(kind=session)` 而不是计入无进展熔断 —— 轮次空转往往只是在等后台任务。
   - WAIT 期间若等待对象仍活跃（session/delegation 有非终态作业、job 非终态、pid 存活），续期 `wait_on["since"]`，使 `MAX_BARRIER_WAIT_SECONDS` 硬到期从「最后一次观察到的活动」起算，避免长作业每 30 分钟被误唤醒。
3. **G17 continuation rearm 代际不变量**：`GoalContinuationDriver` 为每个 session 维护 arm 代际计数；`arm()`/`disarm()` 递增。旧代际的在途 `_drive` 循环在下一次迭代检查代际后自行退出，防止「disarm 后又 arm」时两条驱动循环并存重复跑轮。
4. **G18 失败 incident 归并**：`_apply_auto_block` 在同一阻塞原因（`code` 相同）重复发生时把 `repeat` 计数写入 `status_reason`/`block_reason` JSON；通知标题追加「（同一原因第 N 次阻塞）」。`resume_execution` 清空阻塞信息时计数自然清零（新的阻塞周期重新从 1 开始）。

## 涉及的文件与模块

| 文件 | 变更 |
|---|---|
| `backend/services/goal_wrapup.py`（新） | `GoalWrapup`：tool-less 收尾总结，`complete_utility(task_type="general")` + 普通客户端兜底，超时 60s，fail-open 返回 None |
| `backend/services/goal_service.py` | G15：`_complete_or_await_acceptance` 改 async 并接入 wrap-up；G16：`_maybe_auto_wait` / `_renew_wait_if_active` 及接线（`run_single_round`、`_execute_loop`、`resolve_met_waits`、`_park_until_wait_resolved`）；G18：`_apply_auto_block` repeat 计数 |
| `backend/services/notification_outbox.py` | G18：`push_goal_notification` 阻塞标题带重复次数 |
| `backend/services/goal_continuation_driver.py` | G17：`_generation` 代际计数 |
| `backend/tests/unit/test_goal_wrapup.py`（新） | G15 收尾回合单测（拆分自 p2 文件，守 800 行棘轮） |
| `backend/tests/unit/test_goal_lifecycle_p2.py`（新） | G16/G18 单测 |
| `backend/tests/unit/test_goal_continuation_driver.py` | G17 代际测试追加（`TestRearmGeneration`） |
| `architecture-baseline.json` | `goal_service.py` 基线 3236 → 3415（+179 行） |

不改：数据库 schema（无 v57）、API 形状（`status_reason` 仍为 Dict[str, str]，`repeat` 存字符串数字）、前端。

## 技术方案

### G15 LLM 收尾回合（`backend/services/goal_wrapup.py`）

- 结构仿 `goal_verifier.py`：`WRAPUP_MAX_TOKENS = 512`、`WRAPUP_TIMEOUT_SECONDS = 60.0`。
- `build_wrapup_prompt(goal, checkpoint_report, base_summary)`：给名称/描述/契约/检查点报告/最近轮次 + 确定性摘要，要求输出 ≤ 200 字中文收尾总结（纯文本，不要 markdown 标题）。
- `GoalWrapup.summarize(goal, report, base_summary) -> Optional[str]`：无端点 / 异常 / 空文本 → None；超时用 `asyncio.wait_for`。
- 输出清理：去代码围栏、压空白、限 600 字。
- `append_wrapup(base_summary, narrative) -> str`：`base_summary + "\n\n### 收尾总结（LLM）\n" + narrative`，整体 `[:4000]`（与 `_build_delivery_summary` 上限一致）；超限时先截确定性摘要为 LLM 节预留空间（保证收尾总结不被吞掉）。
- `GoalService._complete_or_await_acceptance` 改 `async`：
  - 先算确定性摘要（`require_acceptance` 或 completed 路径都要有 `delivery_summary`），再经 `_summarize_wrapup` → `append_wrapup` 追加 LLM 节（`GoalService.__init__` 接 `goal_wrapup=` 注入到 `self.wrapup`，默认 `GoalWrapup()`；测试注入 stub 或置 `svc.wrapup = None` 跳过）。
  - `require_acceptance` 分支：`transition_to_awaiting_acceptance(goal_id, summary)` 前把 resume 后的 `goal.delivery_summary` 落好（保持既有 CAS 保存路径）；completed 分支：在 `try_update_terminal_status` 前先把 `goal.delivery_summary = summary` 经 `_save_goal_cas` 持久化（若 CAS 被丢弃则放弃）。
  - LLM 总结绝不影响完成判定与状态迁移 —— 失败仅保留确定性摘要。
- 两个调用方（`_execute_loop` 完成分支、`run_single_round` `_review_completion` 分支）改 `await`。

### G16 自动 WAIT + 等待续期

- 常量 `AUTO_WAIT_REASON = "自动等待：目标会话仍有活跃后台作业"`、`WAIT_RENEW_MIN_INTERVAL_SECONDS = 60.0`。
- `GoalService._maybe_auto_wait(goal, expected_revision=None) -> str`：`self.job_registry is not None` 且 `goal.session_id` 且 `self._session_has_live_jobs(goal.session_id)` 时，直接改 `goal.status = WAITING`、`goal.wait_on = {"kind": "session", "session_id": ..., "since": ...}`、`goal.status_reason = {"code": WAIT, "detail": AUTO_WAIT_REASON}` 并按 `expected_revision` 走 CAS 落库；返回 `"none"`（条件不满足）/ `"waiting"`（落库成功）/ `"discarded"`（CAS 冲突丢弃）。异常降级 `"none"`。
- `run_single_round`：在 `_save_goal_cas`（PAUSED 落库）之后、`_round_made_no_progress → "blocked"` 之前插入：若 `_round_made_no_progress(...)` 为真且 `self._maybe_auto_wait(goal, revision) == "waiting"` → 返回 `"waiting"`。驱动对 `"waiting"` 结果保持 armed 并轮询。
- `_execute_loop`：无进展 streak 判定处插入同样检查：进入自动等待后 `claim_held=False; continue`（循环顶 WAITING 分支 → `_park_until_wait_resolved`）。
- `GoalService._wait_target_active(wait_on) -> bool`：活跃性判据（不含硬到期）——job：`status_of(job_id)` 非终态；session/delegation：读 `wait_on["session_id"]` 调 `_session_has_live_jobs`；pid：`_pid_alive(pid)`；`seconds`/未知类型/registry 缺失/异常一律 False。
- `GoalService._renew_wait_if_active(goal) -> bool`：`goal.wait_on` 为 dict 且 `kind in {"session","delegation","job","pid"}`，`since` 可解析且距今 ≥ 60s（`WAIT_RENEW_MIN_INTERVAL_SECONDS`，防轮询写库），`_wait_target_active` 为真 → `wait_on["since"] = utc_now().isoformat()` 写回（`self.goal_repo.update(goal)`，异常降级 False）。
- 接线（每处在 `_wait_barrier_met(goal)` 之前调用）：`resolve_met_waits`、`_park_until_wait_resolved` 循环体、`run_single_round` 的 WAITING 分支。
- 副作用审视：`seconds` 类型不续期（其语义就是固定时长）；无 job_registry（None）时不活跃 → 不续期，保持既有 fail-open 到期行为。

### G17 continuation rearm 代际不变量（`goal_continuation_driver.py`）

- `self._generation: Dict[str, int] = {}`；`_bump_generation(session_id)` 自增。
- `arm()` 与 `disarm()` 末尾 `_bump_generation`。
- `_drive(session_id, delay)`：开始时 `my_gen = self._generation.get(session_id, 0)`；`while` 条件加 `self._generation.get(session_id, 0) == my_gen`；每次 `sleep` 返回后 `continue` 到 while 判定即可自然检查。
- 语义：disarm→arm 后旧循环下一次迭代即退出。为避免旧任务尚未退出时新 `arm` 的 `_schedule` 因 `_inflight` 冲突被跳过导致「无人驱动」：`_schedule` 记录 `_inflight_generation[session_id] = 当前代际`，`_on_done` 弹栈后若 `scheduled_gen != 当前代际 and is_armed and session_id not in _halted` 则 `_schedule(session_id, 0.0)` 续上驱动。`_inflight` 单飞保证不会并存两条循环。

### G18 失败 incident 归并

- `_apply_auto_block(goal, code, detail, expected_revision=None)`：
  - `_block_repeat_count(goal, code)`（staticmethod）：从 `goal.status_reason`（或 `goal.block_reason`）读上一阻塞 `code`/`repeat`；同 `code` → `repeat = prev + 1`（`repeat` 非数字按 1 兜底），否则 1。
  - `block = BlockReason(code, detail).to_dict()`；`block["repeat"] = str(repeat)`；`goal.block_reason = block; goal.status_reason = dict(block)`。
  - 落库逻辑不变（CAS/普通 update）。
- `push_goal_notification`（notification_outbox.py）：blocked 状态时若 `repeat` > 1，标题追加 `（同一原因第 {n} 次阻塞）`；payload 增 `repeat` 字段（非法值兜底 1）。
- 现有 `status_reason["code"]` / `from_dict` 消费保持兼容；`BlockReason.from_dict` 只读 code/detail，忽略多余键。
- `resume_execution` 清空 `block_reason/status_reason` → 计数清零（新周期从 1 起）。

## 实施步骤

- [x] 1. 新建 `backend/services/goal_wrapup.py`（G15）：prompt 构建、`GoalWrapup.summarize`、`append_wrapup`
- [x] 2. `goal_service.py` G15：`_complete_or_await_acceptance` 改 async 并接入 wrap-up；两处调用方 await；completed 路径持久化 delivery_summary；构造参数注入点
- [x] 3. `goal_service.py` G16：`_maybe_auto_wait` / `_renew_wait_if_active` + 接线
- [x] 4. `goal_service.py` G18：`_apply_auto_block` repeat 计数；`notification_outbox.py` 标题/载荷
- [x] 5. `goal_continuation_driver.py` G17：代际计数 + 退出重调度
- [x] 6. 单测：`test_goal_wrapup.py`（G15）+ `test_goal_lifecycle_p2.py`（G16/G18）+ `test_goal_continuation_driver.py`（G17）
- [x] 7. 验证：pytest（sage-backend env）、ruff、architecture-check（更新基线）、py38 hazard 扫描
- [ ] 8. PR → CI → squash 合并 → win7 cherry-pick 同步 → 归档 §264 + 删计划 → memory → 清理 worktree

## 风险评估与依赖

- **wrap-up 增加完成路径延迟**：单次 LLM 调用在完成/待验收时触发一次，60s 超时 fail-open；失败不影响完成。可接受（收尾一次）。
- **completed 路径 delivery_summary 持久化**：`try_update_terminal_status` 不写 delivery_summary 列，所以需在终态写入前走 `_save_goal_cas` 落 `goal.delivery_summary`。CAS 被并发丢弃时不写（丢弃路径已存在）。
- **自动 WAIT 可能拉长目标生命周期**：有活跃后台作业时目标保持 WAITING 而非 BLOCKED；硬到期续期以活跃为条件，作业不活跃则不续期照常唤醒。风险可控。
- **G17 重调度**：done_callback 重调度需保证 disarm 后不再拉起（检查 `is_armed`）。`_halted` 时也不拉（用户 active run 期间）。
- **win7 兼容**：全部新代码 py38 安全（无 `|` 类型、无 `match`），文件头按需加 py38 noqa；`complete_utility` 现存于双分支。
