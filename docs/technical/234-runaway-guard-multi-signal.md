# 多信号 Runaway 守卫：result / ABAB / same-error / no-progress 软提醒

> 2026-12-18 · 第五轮对标（round5）剩余 P2 —— 多信号 runaway guard。
> 对标 minimax runaway-guard（exact action repeat / ABAB / same error /
> unchanged progress / polling）与 hermes steer-first guardrail。

## 1. 背景

legacy `run_loop` 的 B2 工具复读守卫只按单一信号判定：相同「工具名+规范化参数」
签名累计计数（软限 3 注入 system 提醒；硬限 5 拦截执行）。以下失控模式漏检：
结果不变但参数微变（轮询）、ABAB 交替循环（每签名各 2 次不到软限）、同类错误
反复（换参数撞同一堵墙）、连续多步无进展。

## 2. 实现

### 2.1 新模块 `backend/core/legacy/runaway_guard.py`（纯逻辑无 IO）

- `RunawayConfig`（`enabled` / `window=8` / `same_error_limit=2` /
  `unchanged_result_limit=3` / `no_progress_limit=3`；`from_env()` 读
  `SAGE_RUNAWAY_GUARD`，`0/false/off/no` 关闭，默认开）。
- `RunawayGuard.record_step(record: StepRecord) -> Tuple[RunawayVerdict, ...]`：
  维护滑动窗口（工具签名 / 结果 digest / 错误 digest 各 window 个）与
  无进展连击计数；每类信号全 run 至多返回一次（`notified_signals`）。
- 信号：
  - `abab_cycle`：最近 4 个工具调用签名呈 A,B,A,B 且 A≠B（detail 仅展示工具名，
    无冒号超长签名截断 60 字符）；
  - `same_error`：窗口内相同错误 digest ≥ `same_error_limit`(2)；
  - `unchanged_result`：窗口内相同**非错误**结果 digest ≥ `unchanged_result_limit`(3)
    （错误结果只走 same_error，不重复提醒）；
  - `unchanged_progress`：连续 `no_progress_limit`(3) 步**工具性**无进展（无新结果
    digest / 文件改动 / 产物 / todo 更新）—— assistant 正文（模型发起重复调用时
    常附一句说明）不算进展；纯正文步（无工具活动，如空响应重试）不计数。
- `RunawayVerdict(signal, detail, nudge)`：中文 system 提醒文本（含简短证据，
  ≤300 字符）。
- `action_repeat`（同签名重复）仍由既有 B2 守卫负责（软提醒/硬拦截），本模块
  不重复。

### 2.2 `iteration_budget` 扩展

- `StepRecord` 增 `result_digests: Tuple[str, ...] = ()`：本步**全部**非空 tool
  结果 digest（不去重，跨步重复保留）—— `unchanged_result` 判定用它；
  `result_hashes`（仅新 digest）与 `productive` 语义不变。
- `build_step_record` 填充：纯空白内容跳过。

### 2.3 `run_loop` 接线（`backend/core/legacy/agent.py`）

- run 级 `_runaway_guard = RunawayGuard.from_env()`。
- 每轮顶部 `build_step_record(...)` 后 `_runaway_guard.record_step(_step_record)`；
  命中新信号 → `logger.warning` + 暂存 `_pending_runaway_nudges`，在**确定进入
  本轮 LLM 调用前**（`_iter_message_start = len(messages)` 之前）统一
  `messages.append({"role": "system", "content": nudge})` —— 预算 break / 中断
  路径不会把从未发送的 system 消息残留在 `messages` 里（评审 L3）。
- 软提醒不硬阻断（与 todo/verify 收尾闸门同款）；既有 B2 `repeat_soft` /
  `repeat_hard` 行为不变。

## 3. 契约与常量

| 名称 | 值 |
|---|---|
| `SIGNAL_ABAB` / `SIGNAL_SAME_ERROR` / `SIGNAL_UNCHANGED_RESULT` / `SIGNAL_UNCHANGED_PROGRESS` | `abab_cycle` / `same_error` / `unchanged_result` / `unchanged_progress` |
| `DEFAULT_WINDOW` | 8 |
| `DEFAULT_SAME_ERROR_LIMIT` | 2 |
| `DEFAULT_UNCHANGED_RESULT_LIMIT` | 3 |
| `DEFAULT_NO_PROGRESS_LIMIT` | 3 |
| env 开关 | `SAGE_RUNAWAY_GUARD`（默认开；`0/false/off/no` 关闭） |

## 4. 测试

- `backend/tests/unit/test_runaway_guard.py`：四类信号判定与 once-per-kind、
  窗口滑动淘汰（result / same_error 两类）、工具性进展清零连击、assistant 正文
  不打断连击（M1）、纯正文步不计数（L4）、错误 digest 排除出 unchanged_result
  （L1）、无冒号签名截断（L2）、window<4 clamp、env 开关、四类 nudge 长度 ≤300、
  `build_step_record` 的 `result_digests`（含重复、跳过空白）、run_loop 集成
  （多信号 system 提醒注入且不破坏 assistant(tool_calls)→tool 消息次序；
  ABAB 提醒；env 关闭无提醒）。
- 既有回归：`test_agent_loop_guards.py` / `test_iteration_budget.py` /
  `test_agent*.py` 510 passed。

## 5. 风险与后续

- 软提醒不阻断；阈值保守（3 步/8 窗口）；被提醒后模型换路即消失。
- `SAGE_RUNAWAY_GUARD=0` 全面回退旧行为。
- 后续（未做）：per-subagent budget 硬上限（run 预算切分）；polling 专属工具
  白名单（当前由 unchanged_result 覆盖）。
