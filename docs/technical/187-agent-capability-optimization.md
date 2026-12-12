# 智能体能力优化（Agent Capability Optimization v1）

> 实施日期：2026-12-03 ~ 2026-12-04
> 分支：`feat/agent-capability-optimization`（worktree `.worktrees/feat-agent-capability-optimization`）；win7 同步分支 `feat/agent-capability-optimization-win7`
> 参考实现：`/home/fz/project/agent` 工作区 8 个 agent harness（Hermes / OpenClaw / deepseek-harness 等）
> 上游承接：`docs/plans/2026-12-02_agent-orchestration-display-optimization.md` §6 延后项（token / 重试 / step 摘要进 canonical payload）

## 1. 背景与目标

前一轮对 sage 编排能力的优化建议共 10 项。逐项复核后，**三项建议的前提已变化**（能力此前已部分实现），**一项被架构棘轮否决**，修正后的真实差距为 10 项，按 5 个波次拆成 M1–M11 补齐。

### 1.1 复核结论

| 项 | 前次建议 | 复核结论 | 修正 |
|---|---|---|---|
| 结构化输出契约 | 从零建 `output_schema` | `SubagentRunner` 已读 `task.parameters["output_schema"]`，但校验失败**降级为原文**不报错 | 改为**可选严格模式**，非新建 |
| Lane 持久化 | "Lane 仅在内存" | `LaneRegistry` **已是** `OrchLaneRepository` 的 SQLite 薄 façade（表 `orch_lanes`） | 只处理**真正在内存**的 `ExecutionRegistry` 与 run 状态 |
| Plan 审批门禁 | 从零建审批流 | `PlanApprovalBar` + `confirmRun` + `confirmed_at` + 409 锁**已存在** | 改为**复杂任务强制门禁 + markdown 落地 + 修订历史** |
| Token 徽章 | 前端加徽章 | 2026-12-02 方案已把该项**明确延后**到后端扩展 `_publish_task_lifecycle` | 本方案承接，先扩后端 payload |
| Lane 崩溃恢复 | "Lane 状态没持久化" | 持久化已有；真正缺口是**进程重启后 RUNNING lane 永远停在 running** | 改为**启动期状态对账** |

### 1.2 修正后的差距清单

| 维度 | 优化前现状 | 参考实现 | 差距 |
|------|-----------|---------|------|
| 事实侦察 | `scout_facts` 是一次性内存列表，随 chat 消息即弃 | Hermes FactKit + FactLedger：`(scope, subject, predicate)` 唯一、带 `valid_to` / `superseded_by` 时序、矛盾标 `contested` | 缺**事实账本**：无法跨会话复用、无法识别矛盾、无法追溯失效 |
| 事实侦察 | scout 每次都跑 LLM，无缓存 | 缓存按 topic hash 命中 | 重复侦察成本高 |
| 编排协作 | wave 内 `asyncio.gather` 并发，每个子 agent 独立烧 prompt cache | Hermes `PrefixCacheGate`：共享前缀才复用缓存 | 多 agent 场景 token 浪费 |
| 编排协作 | 级联失败一刀切置 failed | 策略化 `on_upstream_failure ∈ {fail, skip, continue}` | 无策略粒度 |
| 执行韧性 | 进程重启后 RUNNING lane 永久停留 | 启动期对账 + 续跑决策 | 崩溃后编排卡死 |
| 可观测性 | canonical RunEvent payload 只有 `goal` / `agent_id` / `output_preview` / `error` | LaneCard 显示 token / 模型 / 当前工具 / 父子关系 | 2026-12-02 方案 §6 延后项 |
| 任务规划 | `orch_runs.plan_json` 单版本覆盖 | 计划修订留痕 + markdown 落地 | 修订无历史、不可归档 |
| 任务规划 | scout 固定走 deep research | 按问题类型路由到学术 / 代码 / 网页检索 | 路由单一 |
| 任务规划 | decompose 无模板库 | 模板化任务分解 | 重复劳动 |
| 平台化 | 进度只在 Electron 内部 IPC 传递 | SSE 端点，跨平台可订阅 | Web / 远程客户端拿不到实时进度 |

## 2. 数据层（M1）

### 2.1 迁移 v29

> 注：计划原文编号为 v28；实施期间 rebase 到最新 main 时，上下文管理 v6（PR #3483）已占用 v28（`v28_compaction_events`），本特性顺延为 **v29**，两迁移共存（28 与 29 均在 `backend/data/migrations/runner.py` 注册）。

三表一次加齐（均 `IF NOT EXISTS` 幂等）：

```sql
-- 事实账本：(scope, subject, predicate) 唯一，带时序
CREATE TABLE IF NOT EXISTS orch_facts (
    fact_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,          -- 会话/项目/全局
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT,
    confidence REAL DEFAULT 1.0,
    status TEXT DEFAULT 'active',  -- active | superseded | contested | retracted
    valid_from INTEGER NOT NULL,  -- ms
    valid_to INTEGER,             -- ms，NULL = 仍有效
    superseded_by TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE(scope, subject, predicate, valid_from)
);
CREATE INDEX IF NOT EXISTS idx_orch_facts_scope ON orch_facts(scope);
CREATE INDEX IF NOT EXISTS idx_orch_facts_lookup ON orch_facts(scope, subject, predicate);
CREATE INDEX IF NOT EXISTS idx_orch_facts_status ON orch_facts(status);

-- 侦察缓存：topic hash + TTL
CREATE TABLE IF NOT EXISTS orch_scout_cache (
    cache_key TEXT PRIMARY KEY,    -- sha256(goal + 相关文件哈希)
    scope TEXT NOT NULL,
    goal TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orch_scout_cache_expiry ON orch_scout_cache(expires_at);

-- 计划修订历史
CREATE TABLE IF NOT EXISTS orch_plan_revisions (
    revision_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    plan_json TEXT NOT NULL,
    reason TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE(run_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_orch_plan_revisions_run ON orch_plan_revisions(run_id);
```

新增迁移必须同步更新 `backend/tests/unit/test_schema_migrations.py` 的版本集合（`{1..29}`），否则 CI 红。

### 2.2 OrchSettings 新增开关

`backend/orchestration/orch_settings.py`（字段 + `_RAW_KEYS` 两处都要改）：

| 字段 | 默认 | 作用 |
|------|------|------|
| `fact_ledger_enabled` | `True` | 事实入账开关 |
| `scout_cache_enabled` | `True` | 侦察缓存开关 |
| `scout_cache_ttl_hours` | `24` | 缓存有效期 |
| `prompt_cache_gate_enabled` | `True` | 前缀缓存闸门 |
| `require_plan_approval_complex` | `False` | 复杂任务强制审批 |

## 3. 事实账本（M2 / M3）

### 3.1 领域模型与写入语义

`backend/orchestration/fact_ledger.py`（纯逻辑无 IO）+ `backend/data/fact_ledger_repository.py`（SQLite 持久化）。

写入语义对齐 Hermes FactLedger：

1. 新事实与既有 `(scope, subject, predicate)` 且仍 `active` 的事实 **value 相同** → 幂等跳过（复用既有 `fact_id`）
2. **value 不同** → 旧事实置 `status='superseded'`、写 `valid_to=now`、`superseded_by=new_id`；新事实 `active`
3. **来源冲突且置信度相近** → 新旧均置 `status='contested'`（不自动取代，避免错误事实覆盖正确事实）
4. **删除 = 软失效**：`valid_to=now`、`status='retracted'`，不物理删除

**输入归一**：`scout_facts.parse_scout_facts` 产出自由文本 `{text, source}`，经 `normalize_fact(text)` 拆为 `(subject, predicate, value)`。采用**保守启发式**：无法可靠拆分时**跳过入账**（计入 `unparsed`），不猜测 —— fail-open 降级但不写入脏数据。

### 3.2 REST API（`backend/api/orchestration_facts_router.py`，prefix `/api/v1/orchestration`）

| 端点 | 方法 | 说明 |
|------|------|------|
| `/facts` | GET | 按 `scope` / `subject` / `status` 过滤分页（`limit` 1..500, `offset ≥ 0`） |
| `/facts` | POST | 写入一条事实（scope + text + source + confidence；归一化失败 → 422） |
| `/facts/{fact_id}` | GET | 单条详情 |
| `/facts/{fact_id}` | DELETE | 软失效 |
| `/facts/stats` | GET | 按 scope 聚合：total / active / superseded / contested / retracted |

> `/facts/stats` 必须注册在 `/facts/{fact_id}` **之前**，否则被路径参数吞掉。

### 3.3 前端

- `FactReconBlock` 区块底部新增"事实账本"入口（`data-testid="fact-recon-ledger-open"`）；保留既有来源分类 `classifySource` 与展开态
- 新组件 `src/widgets/orchestration/FactLedgerPanel.tsx`：按 `status` 分组（active / contested / superseded），`contested` 项高亮（`data-testid="fact-ledger-item-contested-${index}"`），每项显示 `(subject, predicate) = value` + 来源 + 生效区间
- 状态管理：`src/entities/orchestration/factLedgerStore.ts`（Zustand，复用 laneBoardStore 模式）
- API 客户端：`src/shared/api/factLedgerClient.ts`

## 4. 侦察缓存与工具事实提取（M4）

- **缓存键**：`sha256(goal_normalized + "|" + 相关文件 mtime+size 哈希)` —— 文件变了缓存自然失效
- **TTL**：`scout_cache_ttl_hours`（默认 24h）；命中则**跳过 scout LLM 调用**，复用缓存 payload（仍 emit 进度，标 `status="skipped", kind="skip_reason"`）
- **失败处理**：cache 读写异常一律吞掉并继续 —— 缓存是优化，不是正确性依赖
- **工具结果自动提取**：scout agent 每轮工具调用返回后，对结构化结果按已知键名映射为 `(subject, predicate, value)` 入账（`backend/orchestration/tool_fact_extractor.py`）；无法识别的不入账

涉及模块：`backend/orchestration/scout_cache.py`、`tool_fact_extractor.py`、`scout_fact_pipeline.py`、`plan_preflight.py`（scout 缓存 + 研究路由 + 事实入账接线）。

## 5. Prompt Cache 共享（M5）

`backend/orchestration/prompt_cache_gate.py`：

```python
class PromptCacheGate:
    """串行化首批派发，让首个请求把共享前缀写入 provider prompt cache。"""
    async def gather(self, coros, *, prefix_key): ...
```

- 接入点：`chat_dispatcher.py` wave 循环内，`asyncio.gather(...)` → `self._cache_gate.gather(...)`
- `min_group=1`（单任务）→ 行为与原来完全一致（不引入延迟）；默认 `min_group=2`
- 首个任务失败 → 后续照常并发（**不 fail-open 成整组失败**）
- gate 只**排序**，不改变任务语义与并发上限（`max_concurrent_subagents` 信号量仍在 `_run_one_inner` 内生效）

## 6. Lane 可观测性增强（M6）

`ChatDispatcher._publish_task_lifecycle` payload 扩展：

```python
payload = {
    "goal": state.goal,
    "agent_id": state.agent_id,
    "used_tokens": state.used_tokens,       # 新增
    "model": state.model,                    # 新增
    "current_tool": state.current_tool,      # 新增
    "parent_task_id": state.parent_task_id,  # 新增
    "retry_count": state.retry_count,        # 新增
    "duration_ms": ...,                      # 新增
}
```

`used_tokens` / `current_tool` 由 `SubagentRunner` 经 `event_sink` 上报（subagent 每次工具调用后发 `subagent_event`），dispatcher 在 `_run_one` 收尾汇总。

前端：

- `laneBoardStore.applyCanonicalEvent` 解析新字段到 lane
- `LaneCard`：token 徽章（`lane-tokens`）、模型徽章（`lane-model`）、当前工具（`lane-current-tool`）、父子指示（`lane-parent`）
- `BoardSummaryBar`：总 token / 总耗时聚合（`board-summary-tokens` / `board-summary-elapsed`）

## 7. 执行韧性（M7）

### 7.1 级联策略（`backend/orchestration/cascade.py`）

```python
CASCADE_POLICIES = ("fail", "skip", "continue")

def apply_cascade_failure(by_id, deps_by_id, newly_failed, cumulative_failed,
                          emit_status, policy="fail") -> None:
    """fail=下游置 failed（原行为）；skip=下游置 skipped；continue=仅记录不阻断"""
```

策略默认 `fail`（向后兼容）。从 `chat_dispatcher.py` 抽出级联块，净减行数以满足架构棘轮。

### 7.2 崩溃恢复（`backend/orchestration/lane_recovery.py`）

启动期对账（`reconcile_orphaned_lanes`）：

1. 经 `LaneRegistry.get_stalled_lanes` 查 `status='running'` 且心跳超时的 lane
2. 判为 **orphaned** → 置 `failed`，`error="orphaned_after_restart"`
3. 若其所属 run 的 `orch_runs.status` 仍为 `running` → 置 `interrupted`，交用户显式 `rerunFailed` 恢复（**不自动续跑**，避免重启后重复副作用）

> **已知 bug 规避**：`backend/orchestration/heartbeat.py` 的 `check_heartbeats()` 把秒级 `time.time()` 与毫秒级 `last_ping_at` 混用，永不触发。新代码**只用** `LaneRegistry.get_stalled_lanes` / `LaneFreshness`，不碰该 monitor。

## 8. Plan 生命周期（M8）

- **强制门禁**：`require_plan_approval_complex=True` 时，complex 计划必须经 `confirmRun` 才能派发（复用 `PlanApprovalBar` UI，仅补后端拦截）
  - 拦截点：`ChatDispatcher.dispatch()`（唯一派发咽喉，覆盖前台 + 后台路径）
  - 复杂度来源：拆解时把 message 级 `complexity` 结论写进 `orch_runs.plan_json["complexity"]`；修订计划时该字段**必须保留**（否则用户编辑后门禁失效）
  - 失败语义：配置读取失败 → 视为门禁关闭（不误拦）；门禁开启后持久化读取失败 → fail-closed
- **修订历史**：每次 `updatePlan` 写一条 `orch_plan_revisions`（`revision` 自增），`orch_runs.plan_json` 仍是当前版本
- **markdown 落地**：计划确认时写 `docs/plans/<run_id>-plan.md`，响应返回仓库相对路径

模块：`backend/orchestration/plan_approval_gate.py`、`plan_revisions.py`、`backend/api/orchestration_plans_router.py`（挂在 `orch_routes.router` 之下，路径与拆分前一致）。

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/v1/orch/runs/{run_id}/plan` | POST | 更新计划（每次写入一条修订历史；派发后 409 锁） |
| `/api/v1/orch/runs/{run_id}/plan/revisions` | GET | 读取修订历史（按 revision 升序） |
| `/api/v1/orch/runs/{run_id}/plan/markdown` | POST | 导出当前计划为 markdown |

## 9. 研究技能路由（M9）

`backend/orchestration/research_router.py`：

| 问题类型 | 判据 | 后端 |
|---------|------|------|
| `academic` | 含"论文/文献/citation/研究综述"等 | 文献调研管线 |
| `code` | 含"实现/重构/API/报错"等 + 含代码标识符 | GitHub 代码检索 |
| `web` | 其余 | 通用 web 检索 |

路由结果写进 `scout_facts_detail.research_report`，进度流以 `kind="tool_call"` 标注实际后端。**路由失败降级为默认 `web`**（不阻断侦察）。

## 10. Plan 模板库（M10）

`backend/orchestration/plan_templates/` 内置 4 个 JSON 模板：`bug-fix.json` / `feature-implementation.json` / `refactor.json` / `research.json`。每个含 `id` / `match_keywords` / `tasks`（goal + acceptance + deps 形状）。

`decompose` 前先尝试模板命中，命中则用模板骨架 + LLM 填充具体 goal；**命中失败直接走原 LLM 分解路径**（无回归风险）。

> **打包**：模板为静态 JSON 数据文件，已加入 `scripts/backend.spec` 的 `datas`（`(plan_templates 目录, "backend/orchestration/plan_templates")`），否则发行包中模板命中恒为空。

## 11. SSE 跨平台进度推送（M11）

`backend/api/orchestration_events_router.py`（prefix `/api/v1/orchestration/runs`）：

```
GET /api/v1/orchestration/runs/{run_id}/events?after_seq=0   (text/event-stream)
```

- 复用 `backend/orchestration/event_hub.py` 的 `EventHub`（订阅实例经 `backend/api/orch_run_control.py::get_event_hub` 获取），把 canonical `RunEvent` 逐条以 SSE 帧下发：`id: <seq>\nevent: <type>\ndata: <json>\n\n`
- `after_seq` 支持断线重放（先重放后实时）
- 响应头：`Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no`
- 客户端断连时 `finally` 取消订阅任务，避免连接泄漏
- **鉴权**：受 `LocalAuthMiddleware` 保护，`Authorization: Bearer` 头照常校验（Web 端用 `fetch` 读流或 `EventSource` + header 注入）

> 计划原文写作 `backend/domain/orch_events.py`，实际实现位于 `backend/orchestration/event_hub.py`（本归档以实际为准）。

## 12. 新增/修改文件一览

新增（均 ≤ 800 行，满足架构棘轮 `maxFileLines`）：

| 文件 | 职责 |
|------|------|
| `backend/orchestration/fact_ledger.py` | 事实账本领域模型 + 唯一性 / 时序 / 矛盾判定（纯逻辑） |
| `backend/data/fact_ledger_repository.py` | `orch_facts` SQLite 持久化 |
| `backend/orchestration/scout_cache.py` | 侦察结果缓存（SQLite + TTL + topic hash） |
| `backend/orchestration/tool_fact_extractor.py` | 工具结果 → 事实提取 |
| `backend/orchestration/prompt_cache_gate.py` | 前缀缓存闸门 |
| `backend/orchestration/cascade.py` | 级联失败策略 |
| `backend/orchestration/lane_recovery.py` | 启动期 lane 状态对账 |
| `backend/orchestration/research_router.py` | 研究技能路由 |
| `backend/orchestration/plan_approval_gate.py` / `plan_revisions.py` | Plan 审批门禁 / 修订历史 |
| `backend/orchestration/plan_templates/*` | 模板库（4 JSON + `__init__.py`） |
| `backend/api/orchestration_facts_router.py` | 事实账本 REST API |
| `backend/api/orchestration_events_router.py` | SSE 事件流端点 |
| `backend/api/orchestration_plans_router.py` | 计划修订 / markdown API |
| `src/widgets/orchestration/FactLedgerPanel.tsx` | 事实账本前端面板 |
| `src/entities/orchestration/factLedgerStore.ts` | 账本状态管理 |
| `src/shared/api/factLedgerClient.ts` | 账本 API 客户端 |

修改：`backend/main.py`（注册 3 router + 启动期对账）、`chat_dispatcher.py`（gate / 账本 / payload / 级联抽出）、`subagent_runner.py`（严格模式 + token / 工具用量上报）、`orch_settings.py`、`plan_preflight.py`（scout 缓存 + 路由 + 入账）、`models.py`（`output_schema` / `output_schema_strict`）、`backend/data/migrations/runner.py`、`backend/tests/unit/test_schema_migrations.py`、`scripts/backend.spec`、前端 `LaneBoard.tsx` / `laneBoardStore.ts` / `orchRunClient.ts`、i18n 文案等。

## 13. 测试与验证

- 后端（main，sage-backend / py3.10 / pydantic 2.x）：M1–M11 套件 240 passed；架构棘轮、ruff、py38 门禁全绿；`/api/v1/orchestration/facts*` 与 `/api/v1/orchestration/runs/{run_id}/events` 均已在 `backend.main.app` 注册
- 前端：typecheck 通过；相关 vitest 46 passed（FactLedgerPanel / FactReconBlock / factLedgerStore / factLedgerClient / commandRoutes）
- win7（sage-backend-py38 / py3.8 / pydantic 1.10.13）：M1–M11 套件 253 passed + `test_orch_plan_revisions` / `test_chat_dispatcher` 58 passed；py38 严格门禁 44 个改动文件 0 违规；ruff 全绿
- pydantic 1.x 专项：`field_validator` 一律经 `backend.compat.win7.pydantic_compat` 导入（v1 无 v2 API）；已在隔离 venv（pydantic 1.10.13）实测 `@field_validator + @classmethod` 组合可用

## 14. 双分支同步与 win7 适配

main 合并后 cherry-pick 到 `release/win7`，适配点：

| 文件 | 适配 |
|------|------|
| `backend/api/orchestration_plans_router.py` | `field_validator` 从 `pydantic` 改从 `backend.compat.win7.pydantic_compat` 导入 |
| `backend/orchestration/lane_recovery.py` | 去掉 `affected_run_ids: set[str]` 注解（py38 严格门禁拦截 PEP 585 赋值注解；`from __future__ import annotations` 不豁免） |
| `backend/data/migrations/runner.py` / `test_schema_migrations.py` | win7 无 v28 冲突，保留 v29 编号 |
| `backend/api/orch_routes.py` | 保留 win7 既有 `pydantic_compat.field_validator` 导入 + 新增 plans router include |
| `scripts/backend.spec` | 仅打包 win7 实际存在的 `plan_templates` 目录（不含 main 独有的 `research_writing/templates`） |
| `architecture-baseline.json` | 按 win7 实值更新（main.py / chat_dispatcher.py / test_chat_dispatcher.py 三个增长条目） |

## 15. 风险与已知取舍

| 风险 | 缓解 |
|------|------|
| 架构棘轮：`chat_dispatcher.py` 余量极小 | 新逻辑全部落新模块；级联块抽出净减行数；每波次跑 `scripts/architecture-check.mjs`；基线行数 = `wc -l` + 1 |
| py38 兼容 | 新代码统一 `Optional[X]` / `List[X]` / `Dict[X]`；函数局部注解也要检查 |
| 迁移版本集合 | 新增迁移必改 `test_schema_migrations.py`（`{1..29}`） |
| Prompt cache 语义变更 | `min_group=2` 门槛；单任务不触发；首个失败不牵连后续 |
| 事实误判 | 拆不出不入账，只计 `unparsed`；矛盾标 `contested` 不自动取代 |
| SSE 连接泄漏 | 客户端断连时 `finally` 取消订阅任务 |
| 依赖审计 | 零新增 pip / npm 依赖（手写最小校验器，不引入 `jsonschema`） |

## 16. M12–M15 编排闭环增强（2026-12-04）

> 对照 `/home/fz/project/agent` 八个参考项目（hermes-agent / OpenClaw / OpenCode / deepseek-harness / ZCode / claw-code / minimax-code / pi）的差距分析后落地的四项闭环补强。

### 16.1 M12 事实账本回读

`backend/orchestration/fact_context.py`：按会话 scope 读取 active + contested 事实（`FactLedgerRepository.list_facts`），格式化为「事实账本」区块。接入点：

- `planner.py::_build_decomposition_prompt` 消费 context 键 `fact_context`（与 `scout_facts` 并列）；
- `legacy_routes.py` preflight 后注入 `fact_context`，plan_mode 系统提示追加同区块；
- `chat_dispatcher.py::_run_subagent_impl` 写入 `parameters["fact_context"]`，`subagent_runner.py` 将其前置到子代理 user prompt。

全部 fail-open：账本不可用 → 空串，prompt 与旧版逐字一致。

### 16.2 M13 计划演进事件

`ChatDispatcher._publish_plan_updated`：`update_pending_task` / `add_task_to_plan` / `cancel_pending_task` 成功后递增 `plan_revision`，发：

- chat 事件 `plan_updated`（`{revision, plan_change, plan}`）——前端 `orchestrationEvents.ts` 整盘替换任务板计划、标记 adjusted、丢弃 revision 倒退事件；
- canonical `run.plan.updated`（EventHub，entity.task_id，payload 同源）——供编排页/回放消费。

`plan_revision` 随 `orch_runs.plan_json.revision` 持久化，resume 后继续递增。载荷键用 `plan_change`（`change` 已被 `workspace_changed` 占用）。

### 16.3 M14 结构化失败恢复

`backend/orchestration/failure_recovery.py::classify_failure(error)` → `{failure_class, recovery_actions[{action,label}]}`，规则：timeout / permission / budget / blocked_by_failed / context_overflow / acceptance / unknown。

`task_status(failed)` 与 canonical `task.failed` 载荷均携带；`RunSummaryPanel` 在失败任务下渲染 chips，`retry` / `retry_upstream` 复用既有 rerun-failed 通路，其余为信息性标签。

### 16.4 M15 聊天子任务执行账本

`TaskKind.CHAT_SUBTASK` + `backend/orchestration/subtask_ledger.py`：`_run_subagent_impl` 每次执行 begin 一条 `task_run_ledger` 记录（name `chat:<run>:<task>`），finally 按完成/失败/取消三态收口，携带秒数与 per-task token（`UsageTracker.task_usage_since`）。与 B2/B3 的 scheduler/off-peak/evolution/GOAL 路径共同构成统一执行审计；崩溃恢复沿用 `task_recovery.fail_all_running`。

### 16.5 验证

- 后端：`test_fact_context` / `test_planner_fact_context` / `test_subagent_runner_fact_context` / `test_chat_dispatcher_plan_events` / `test_failure_recovery` / `test_subtask_ledger` + `test_chat_dispatcher*` 套件 110 passed；
- 前端：typecheck 通过；`orchestrationEvents*.test.ts` / `RunSummaryPanel*.test.tsx` 51 passed；ESLint 改动文件 0 error；架构棘轮全绿；
- 基线更新：`chat_dispatcher.py` 2893、`legacy_routes.py` 3332、`chatStreamStore.ts` 1033、`chatAndEventTypes.ts` 1129。

### 16.6 win7 同步注意

新模块只用 `typing.Optional/List/Dict/Tuple/Sequence`，无 PEP 585 注解、无 `X | Y`；`subtask_ledger` 通过 `backend.services.task_core` 延迟导入，避免循环依赖。cherry-pick 后需按 win7 实值更新 `architecture-baseline.json`。
