# 全局子代理容量治理（P2-R）实施计划

> 2026-12-16 · 第五轮对标（round5）批次 C 第 1 项 · 双分支交付（main + release/win7）

## 背景与目标

现状（第五轮对标「编排协作缺口 · P0 全局容量治理」）：

- `ChatDispatcher` 的 `asyncio.Semaphore(max_concurrent_subagents)` 是**每个
  dispatcher 私有**（默认 4）—— N 个并发会话/run 时全局并发子代理可达
  N×4，无全局上限；
- `orchestration_router._execute_plan_lanes` 另有独立信号量（同值）；
- 后台子代理（`agent_background`）每 stream 上限 4 + JobRegistry `job`
  通道组预算 3，`dispatch_subagents` 走的是另一套信号量，两者互不感知；
- `agent` 工具前台同步/异步子代理调用完全不受全局并发约束；
- 无单 run 子代理总数上限：conductor 反复 `dispatch_subagents` / 主 agent
  反复调用 `agent` 工具没有「本 run 最多派生 N 个子代理」的硬顶
  （现有 `max_retry_of_chains` 只限重派链）。

目标（对标 DSH `ActivationPool` 进程级容量池 / ZCode seat gate /
openclaw per-parent lane）：

1. **全局并发容量闸门**：进程级共享席位池（默认并发上限 12，env
   `SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS` 可覆盖），`ChatDispatcher`、
   `_execute_plan_lanes`、`agent` 工具（含后台通路）共用同一池；超出排队
   等待（FIFO），不拒绝不丢任务；取消/异常必释放席位。
2. **单 run 子代理总数上限**：`OrchSettings.max_total_subagents_per_run`
   （默认 24，0 = 不限）—— 每个 run（或非编排会话的 stream）派生子代理
   超过上限时明确拒绝并给出可读错误（`subagent_limit_per_run: ...`）。
3. **可观测**：`SubagentCapacityGovernor.snapshot()` 暴露 in_use / waiting /
   peak / per-run totals / denied 计数；测试可 `reset_subagent_governor()`。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/orchestration/subagent_capacity.py`（新） | `SubagentCapacityGovernor`（async 席位 acquire/release + 等待队列；`try_reserve_total` per-run 计数；`snapshot`/`reset`）；`get_subagent_governor()` 单例；`reset_subagent_governor()`；`resolve_max_total_per_run()` |
| `backend/orchestration/orch_settings.py` | `_RAW_KEYS` + `OrchSettings.max_total_subagents_per_run: int = 24`（camel `maxTotalSubagentsPerRun`） |
| `backend/data/settings_canonicalizer.py` | `ALIASES` + `LEGAL_ORCH_KEYS` 增 `maxTotalSubagentsPerRun` |
| `backend/orchestration/chat_dispatcher.py` | `dispatch()` 建 state 前 `try_reserve_total(self.run_id, limit)`，超限任务标 failed + `subagent_limit_per_run`；`_run_one_inner` 的 `async with self._semaphore:` → 同时 `get_subagent_governor().seat(self.run_id)` |
| `backend/api/orchestration_router.py` | `_execute_plan_lanes`：`run_one` 入口 `try_reserve_total(f"api-{team_id}")` + `async with sem, governor.seat(run_key):` |
| `backend/tools/agent_tool.py` | `execute_async` 非后台通路：`run_key = ctx.stream_id or ctx.session_id` → `try_reserve_total` 超限返回 `subagent_limit_per_run`；执行体包在 `governor.seat(run_key)` 内（后台 `_run_background` 也经此通路，一处覆盖） |
| `backend/tests/conftest.py` | autouse fixture 每用例 `reset_subagent_governor()`（防跨用例 totals/waiter 串味） |
| 前端设置同步 | `src/entities/setting/types.ts`（OrchSettings + DEFAULT_ORCH_SETTINGS=24）、`settingsRegistry.ts` 新条目、`settingsSearchEntries.ts`、`OrchestrationTab.tsx` 并发与迭代组新 NumberField + i18n（zh/en）、`settingsAuditExports.ts` 可选字段 |
| 测试 | 新 `backend/tests/unit/test_subagent_capacity.py`、`test_chat_dispatcher_capacity.py`、`test_agent_tool_capacity.py`；`test_orch_settings.py` 新键；`test_settings_schema_parity.py` 33 键；`OrchestrationTab.test.tsx` 默认值/部分更新 |
| 文档 | `docs/technical/222-global-subagent-capacity.md`（win7 §225）+ README 行 + 本计划 |

## 技术方案

### SubagentCapacityGovernor

- 状态用 `threading.Lock` 保护（释放可能跨事件循环/线程）。
- **等待队列**：自定义 `_Waiter(loop, future, granted)` deque，避免
  `asyncio.Semaphore` 在 py3.8 绑定首个事件循环导致跨测试 loop 报错。
  - `acquire(run_key)`：有空位 → `in_use += 1` 返回 seat；否则挂 waiter。
  - `release` / 取消：锁内把席位直接移交下一个未取消 waiter（
    `loop.call_soon_threadsafe(fut.set_result)`）；无 waiter 才 `in_use -= 1`。
  - 等待中取消：若 waiter 已获授予（`granted=True`）→ 锁内继续移交；
    否则从队列移除，不泄漏席位。
- `seat(run_key)` 为 `@asynccontextmanager`，`finally` 调 `seat.release()`
  （幂等）。
- **per-run 总数**：`try_reserve_total(run_key, limit=None) -> (ok, used)`；
  `run_key` 空 / `limit<=0` → 放行；超限 `_denied_run_total += 1` 返回
  `(False, used)`；`_totals` dict FIFO 上限 512 键防无限增长。
- 时钟/打印无需；`snapshot()` 返回 dict 供诊断/测试。

### 集成语义

- 全局席位在**每个实际子代理执行**占用一次：dispatcher 每任务、API lane
  每 lane、agent 工具每次调用（后台作业起跑后同样经 `execute_async` 进入
  `seat`，不双计）。
- 全局并发池默认 12（3× 默认每 run 4），env
  `SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS`；per-run 总数上限走 OrchSettings
  （24，0 = 不限），agent 工具经 `resolve_max_total_per_run()` 读取
  `load_orch_settings()` fail-open 24。
- dispatcher 拒绝超限任务：创建 `ChatTaskState` 后立即标
  `status=failed` / `error="subagent_limit_per_run: ..."` / `finished_at`，
  入 `states` 参与聚合与级联（下游 `blocked_by_failed`），不进入 wave 执行。
- 失败/取消路径不占席位：seat 在 try/finally 中释放；dispatcher 取消检查
  仍在席内（行为不变）。

## 实施步骤

- [x] 步骤 1：写 `subagent_capacity.py` + 单测（并发上限、FIFO 排队、
      取消不泄漏、per-run 总数、env 覆盖、snapshot/reset）
- [x] 步骤 2：`orch_settings` + canonicalizer + 契约测试（33 键）+
      `test_orch_settings` 新用例
- [x] 步骤 3：`chat_dispatcher` 集成（per-run 拒绝 + 全局 seat）+
      `test_chat_dispatcher_capacity.py`
- [x] 步骤 4：`orchestration_router._execute_plan_lanes` +
      `agent_tool.execute_async` 集成 + `test_agent_tool_capacity.py`
- [x] 步骤 5：conftest autouse reset；前端设置同步（类型/默认/registry/搜索/
      OrchestrationTab/i18n/审计导出）+ vitest
- [x] 步骤 6：ruff / py38 扫描 / 架构棘轮基线（实测值）/ pytest 定向回归
- [ ] 步骤 7：PR main → cherry-pick win7（冲突解决，章节 §225）→ 双合并 →
      计划删除 PR → worktree/分支清理 → 记忆更新

## 风险评估与依赖

- **测试跨事件循环**：自建 waiter 队列不绑定 loop；取消路径与 release
  幂等由单测覆盖；conftest 每用例 reset 防止 totals 跨用例累积。
- **既有 dispatcher/agent 测试**：默认上限 12/24 大于既有用例并发规模，
  且 conftest reset 保证隔离；per-run 总数只对显式 >24 次派生的用例生效。
- **架构棘轮**：`chat_dispatcher.py` / `agent_tool.py` /
  `orchestration_router.py` 与新增测试文件超 800 行者按实测
  `split('\n')` 值入 `architecture-baseline.json`。
- **win7**：py38 兼容（无 `X | Y` 注解 / 无 `zip(strict=)`）；win7 章节号
  按当前最新（main §222 / win7 §225）；settings 前端同步 cherry-pick。
