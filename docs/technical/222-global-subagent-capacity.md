# 全局子代理容量治理：共享席位池 + 单 run 子代理总数上限（P2-R）

> 2026-12-16 · 第五轮对标（round5）批次 C 之一（编排协作 · 全局容量治理）。

## 1. 背景

- `ChatDispatcher` 的 `asyncio.Semaphore(max_concurrent_subagents)` 是每个
  dispatcher 私有（默认 4）—— 多个并发会话/run 时全局并发子代理可达
  N×4，没有全局上限；
- `orchestration_router._execute_plan_lanes` 另有一套独立信号量（同值）；
- 后台子代理（`agent_background`，每 stream 4 + JobRegistry `job` 通道组预算
  3）与 `dispatch_subagents` 信号量互不感知；`agent` 工具前台子代理调用完全
  不受全局并发约束；
- 没有「单 run 最多派生 N 个子代理」的总数硬顶：conductor 反复
  `dispatch_subagents` / 主 agent 反复调用 `agent` 工具没有硬上限。

## 2. 实现

### 2.1 进程级容量协调器（`backend/orchestration/subagent_capacity.py`）

- `SubagentCapacityGovernor`：
  - **全局并发席位池**：`acquire(run_key)` / `seat(run_key)`（async 上下文
    管理器）申请席位；超过全局并发上限（默认 **12**，env
    `SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS` 覆盖）时 FIFO 排队等待，不拒绝
    不丢任务；席位释放时锁内直接移交给下一个 waiter（`call_soon_threadsafe`
    set_result），等待中取消/已授予后取消均不泄漏席位。
  - 自建 waiter 队列（不绑定事件循环）—— 规避 py3.8 `asyncio.Semaphore` 绑定
    首个事件循环导致跨测试 loop 报错；seat 的 `release()` 幂等。
  - **单 run 子代理总数**：`try_reserve_total(run_key, limit) -> (ok, used)`；
    空 `run_key` 恒放行；`limit<=0` 不限；超限累计 `denied_run_total`；
    `_totals` FIFO 上限 512 键防长进程膨胀。
  - `snapshot()` / `total_for()` 诊断；`get_subagent_governor()` 单例；
    `reset_subagent_governor()` 测试复位（conftest autouse 每用例复位）；
    `resolve_max_total_per_run()`（env → OrchSettings fail-open → 默认 24）。
- 默认上限：全局并发 12（= 3× 默认单 run 并发 4），单 run 总数 24
  （0 = 不限）。

### 2.2 调用点接线（同一容量池）

| 调用点 | 行为 |
|---|---|
| `ChatDispatcher.dispatch` | 建任务状态前 `try_reserve_total(self.run_id, settings.max_total_subagents_per_run)`；超限任务标 `failed`（error 前缀 `subagent_limit_per_run:`）并参与聚合/级联，不进入 wave 执行 |
| `ChatDispatcher._run_one_inner` | `async with self._semaphore, get_subagent_governor().seat(self.run_id):`——每任务占全局席位一次 |
| `orchestration_router._execute_plan_lanes` | `run_one` 入口预留 `api-<team_id>` 总数名额（超限 lane 直接 failed）；`async with sem, governor.seat(api_run_key):` |
| `AgentTool.execute_async`（非后台通路） | `run_key = ctx.stream_id or ctx.session_id`；先 `try_reserve_total`（超限返回 `subagent_limit_per_run` 错误 ToolResult），执行体包在 `governor.seat(run_key)` 内；后台 `_run_background` 也经此通路，一处覆盖、不双计 |

### 2.3 配置（`OrchSettings.max_total_subagents_per_run`，默认 24）

- `backend/orchestration/orch_settings.py`：`maxTotalSubagentsPerRun` →
  `max_total_subagents_per_run: int = 24`（0 = 不限；坏值/布尔回落默认）；
- `backend/data/settings_canonicalizer.py`：`ALIASES` +
  `LEGAL_ORCH_KEYS` 同步（契约测试 33 键）；
- 前端设置同步：`OrchSettings`/`DEFAULT_ORCH_SETTINGS`、`settingsRegistry`
  （`orch.maxTotalSubagentsPerRun`）、设置搜索条目、`OrchestrationTab`
  "并发与迭代"组 NumberField（data-testid
  `orch-max-total-subagents-per-run`）、zh/en i18n。

## 3. 测试

- `backend/tests/unit/test_subagent_capacity.py`（10 例）：默认快照、全局并发
  上限 + FIFO 排队、等待取消不泄漏、已授予后取消回收、release 幂等、per-run
  总数上限/0 不限/空 key、env 覆盖与 reset、`resolve_max_total_per_run`
  env/settings/fail-open；
- `backend/tests/unit/test_chat_dispatcher_capacity.py`（2 例）：超限任务
  failed + `subagent_limit_per_run` 进聚合；两个 dispatcher 跨会话全局并发被
  容量池限制在 2（默认信号量各自 4 叠加）；
- `backend/tests/unit/test_agent_tool_capacity.py`（3 例）：总数超限拒绝且不
  调用执行体、执行中持有席位且退出释放、两次并发调用的全局互斥；
- `backend/tests/unit/test_orchestration_router_exec.py` 增 1 例：API lane
  超总数上限直接 failed；
- `test_orch_settings.py` / `test_settings_schema_parity.py` 新键覆盖；
- 前端设置套件 99 文件 / 616 passed；ruff / py38 兼容扫描 / 架构棘轮通过。

## 4. 风险与后续

- `AgentTool.execute` 同步（worker 线程）通路不占异步全局席位（生产
  run_loop 对 agent 工具优先走 `execute_async`）；如需覆盖可后续接线程安全
  计数器。
- 全局并发上限经 env 配置；UI 未暴露全局并发（per-run 总数已在设置页）。
- 后续批次 C 项：运行中双向消息（`send_message` / `report`）、持久化任务板
  + 有界续跑、权限快照。
