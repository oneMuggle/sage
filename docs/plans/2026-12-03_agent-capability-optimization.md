# 智能体能力优化方案（Agent Capability Optimization v1）

> 日期：2026-12-03
> 分支：`feat/agent-capability-optimization`（worktree：`.worktrees/feat-agent-capability-optimization`）
> 参考：`/home/fz/project/agent` 工作区 8 个 agent harness（Hermes / OpenClaw / deepseek-harness 等）
> 关联：`docs/plans/2026-12-02_agent-orchestration-display-optimization.md`（LaneBoard 展示优化，其 §6 明确把 token / 重试 / step 摘要延后到后端扩展 canonical payload —— 本方案承接该延后项）
> 归档目标：`docs/technical/186-agent-capability-optimization.md`

## 背景与目标

前一轮优化建议共 10 项。对照 sage 现有实现逐项复核后，发现**三项建议的前提已变化**（部分能力此前已实现），另有**一项被架构棘轮否决**。修正后的差距如下。

### 复核结论（修正前次建议）

| 项 | 前次建议 | 复核结论 | 修正 |
|---|---|---|---|
| 结构化输出契约 | 从零建 `output_schema` 支持 | `SubagentRunner` 已读 `task.parameters["output_schema"]`，但校验失败**降级为原文**不报错 | 改为**可选严格模式**，非新建 |
| Lane 持久化 | "Lane 仅在内存" | `LaneRegistry` **已是** `OrchLaneRepository` 的 SQLite 薄 façade（表 `orch_lanes`） | 改为只处理**真正在内存**的 `ExecutionRegistry` 与 run 状态 |
| Plan 审批门禁 | 从零建审批流 | `PlanApprovalBar` + `confirmRun` + `confirmed_at` + 409 锁**已存在** | 改为**复杂任务强制门禁 + markdown 落地 + 修订历史** |
| Token 徽章 | 前端加徽章 | 2026-12-02 方案已把该项**明确延后**到后端扩展 `_publish_task_lifecycle` | 本方案承接，先扩后端 payload |
| Lane 崩溃恢复 | "Lane 状态没持久化" | 持久化已有；真正缺口是**进程重启后 RUNNING lane 永远停在 running** | 改为**启动期状态对账 + 续跑** |

### 修正后的差距清单

| 维度 | sage 现状 | 参考实现 | 差距 |
|------|---------|---------|------|
| 事实侦察 | `scout_facts` 是**一次性内存列表**，随 chat 消息即弃 | Hermes FactKit + FactLedger：`(scope, subject, predicate)` 唯一、带 `valid_to`/`superseded_by` 时序、矛盾标 `contested` | 缺**事实账本**：无法跨会话复用、无法识别矛盾、无法追溯失效 |
| 事实侦察 | scout 每次都跑 LLM，无缓存 | 缓存按 topic hash 命中 | 重复侦察成本高 |
| 编排协作 | wave 内 `asyncio.gather` 并发，**每个子 agent 独立烧 prompt cache** | Hermes `PrefixCacheGate`：共享前缀才复用缓存 | 多 agent 场景 token 浪费 |
| 编排协作 | 级联失败**一刀切置 failed** | 策略化：`on_upstream_failure ∈ {fail, skip, continue}` | 无策略粒度 |
| 执行韧性 | 进程重启后 RUNNING lane 永久停留 | 启动期对账 + 续跑 | 崩溃后编排卡死 |
| 可观测性 | canonical RunEvent payload 只有 `goal`/`agent_id`/`output_preview`/`error` | LaneCard 显示 token / 模型 / 当前工具 / 父子关系 | 2026-12-02 方案的 §6 延后项 |
| 任务规划 | `orch_runs.plan_json` 单版本覆盖 | 计划修订留痕 + markdown 落地 | 修订无历史、不可归档 |
| 任务规划 | scout 固定走 deep research | 按问题类型路由到学术 / 代码 / 网页检索 | 路由单一 |
| 任务规划 | decompose 无模板库 | 模板化任务分解 | 重复劳动 |
| 平台化 | 进度只在 Electron 内部 IPC 传递 | SSE 端点，跨平台可订阅 | Web / 远程客户端拿不到实时进度 |

**目标**：按 5 个波次补齐上述 10 项缺口，每个里程碑独立可验证、可回滚。

## 涉及的文件与模块

### 新增文件（新增文件必须 ≤ 800 行 —— 架构棘轮 `maxFileLines`）

| 文件 | 职责 |
|------|------|
| `backend/orchestration/fact_ledger.py` | 事实账本领域模型 + 唯一性 / 时序 / 矛盾判定（纯逻辑，无 IO） |
| `backend/data/fact_ledger_repository.py` | `orch_facts` SQLite 持久化 |
| `backend/orchestration/scout_cache.py` | 侦察结果缓存（SQLite + TTL + topic hash） |
| `backend/orchestration/prompt_cache_gate.py` | 前缀缓存闸门（判定共享前缀 + 串行化首批派发） |
| `backend/orchestration/cascade.py` | 级联失败策略（从 `chat_dispatcher.py` 抽出 + 策略化） |
| `backend/orchestration/lane_recovery.py` | 启动期 lane 状态对账 + 续跑决策（纯逻辑） |
| `backend/orchestration/research_router.py` | 研究技能路由（问题类型 → 检索后端） |
| `backend/orchestration/plan_templates/__init__.py` | 模板库索引 + 选择 |
| `backend/orchestration/plan_templates/*.json` | 任务分解模板（≥4 个） |
| `backend/api/orchestration_facts_router.py` | 事实账本 REST API |
| `backend/api/orchestration_events_router.py` | SSE 事件流端点 |
| `backend/api/orchestration_plans_router.py` | 计划修订 / markdown 导出 API |
| `src/widgets/orchestration/FactLedgerPanel.tsx` | 事实账本前端面板 |

### 修改文件

> ⚠️ **棘轮约束**：`backend/orchestration/chat_dispatcher.py` 基线 2689 行、当前 2688 行，**仅 1 行余量**；
> `backend/api/orchestration_router.py` 基线 807 行、当前 806 行，**仅 1 行余量**。
> 二者**均不得增长**——所有新逻辑必须落在新模块，旧代码就近抽出以腾出行数。

| 文件 | 变更 | 行数影响 |
|------|------|-------------------|
| `backend/orchestration/chat_dispatcher.py` | 接入 gate / 账本 / 缓存 / 策略 / payload 扩展 | **必须净减**（抽出级联块 ~22 行） |
| `backend/orchestration/models.py` | `TaskPacket` 增 `output_schema` / `output_schema_strict` | +4（410→414，未超 800） |
| `backend/orchestration/orch_settings.py` | 新增 5 个开关 | +8（306→314） |
| `backend/orchestration/subagent_runner.py` | 严格模式 + token/工具用量上报 | +25（587→612） |
| `backend/orchestration/plan_preflight.py` | scout 缓存 + 研究路由 + 事实入账 | +20（710→730） |
| `backend/data/migrations/v28_fact_ledger.py` | 三张新表 | 新增 |
| `backend/data/migrations/runner.py` | 注册 v28 | +2 |
| `backend/tests/unit/test_schema_migrations.py` | **版本集合 `{1..27}` → `{1..28}`**（必改，否则 CI 红） | +1 |
| `backend/main.py` | 注册 3 个新 router | +3 |
| `src/widgets/orchestration/LaneBoard.tsx` | token / 模型 / 父子徽章 | +40（384→424） |
| `src/widgets/chat/FactReconBlock.tsx` | 账本入口 + 矛盾标记 | +50（222→272） |
| `src/entities/orchestration/laneBoardStore.ts` | canonical payload 新字段解析 | +25（328→353） |
| `src/shared/api/orchestrationClient.ts` | 账本 / SSE / 修订 API 客户端 | +40 |

### 依赖约束

- **不新增任何 pip 依赖**（`jsonschema` 虽在 `sage-backend` 环境里，但**未在 `backend/requirements.txt` 声明**；手写最小校验器，避免触发依赖审计门禁与 win7 py38 风险）
- **不新增 npm 依赖**
- 新表统一走 **迁移 v28**（一次加齐三表：`orch_facts` / `orch_scout_cache` / `orch_plan_revisions`）

## 技术方案

### M1：迁移 v28 + 设置扩展

**三表设计**（均 `IF NOT EXISTS` 幂等）：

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
    status TEXT DEFAULT 'active',  -- active | superseded | contested
    valid_from INTEGER NOT NULL,  -- ms
    valid_to INTEGER,             -- ms，NULL = 仍有效
    superseded_by TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE(scope, subject, predicate, valid_from)
);
CREATE INDEX IF NOT EXISTS idx_orch_facts_scope ON orch_facts(scope);
CREATE INDEX IF NOT EXISTS idx_orch_facts_lookup ON orch_facts(scope, subject, predicate);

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

**`OrchSettings` 新增开关**（`orch_settings.py` + `_RAW_KEYS` 两处都要改）：

| 字段 | 默认 | 作用 |
|------|------|------|
| `fact_ledger_enabled` | `True` | 事实入账开关 |
| `scout_cache_enabled` | `True` | 侦察缓存开关 |
| `scout_cache_ttl_hours` | `24` | 缓存有效期 |
| `prompt_cache_gate_enabled` | `True` | 前缀缓存闸门 |
| `require_plan_approval_complex` | `False` | 复杂任务强制审批 |

### M2：Fact Ledger 后端内核

**领域模型**（`backend/orchestration/fact_ledger.py`，纯逻辑无 IO）：

```python
@dataclass(frozen=True)
class Fact:
    fact_id: str
    scope: str
    subject: str
    predicate: str
    value: str
    source: Optional[str] = None
    confidence: float = 1.0
    status: str = "active"      # active | superseded | contested
    valid_from: int = 0         # ms
    valid_to: Optional[int] = None
    superseded_by: Optional[str] = None
```

**写入语义**（对齐 Hermes FactLedger）：

1. 新事实与既有 `(scope, subject, predicate)` 且仍 `active` 的事实 **value 相同** → 幂等跳过（复用既有 `fact_id`）
2. **value 不同** → 旧事实置 `status='superseded'`、写 `valid_to=now`、`superseded_by=new_id`；新事实 `active`
3. **来源冲突且置信度相近** → 新旧均置 `status='contested'`（不自动取代，避免错误事实覆盖正确事实）

**输入归一**：`scout_facts.parse_scout_facts` 产出的是自由文本 `{text, source}`，需经 `normalize_fact(text)` 拆成 `(subject, predicate, value)`。采用**保守启发式**：无法可靠拆分时**跳过入账**（记入 `unparsed` 计数），不做猜测 —— 遵循项目 fail-open 降级纪律（解析失败不阻断流程，但也不写入脏数据）。

**查询 API**（`backend/api/orchestration_facts_router.py`）：

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/v1/orchestration/facts` | GET | 按 `scope` / `subject` / `status` 过滤分页 |
| `/api/v1/orchestration/facts` | POST | 写入一条事实（入账通道；归一化失败 → 422） |
| `/api/v1/orchestration/facts/{fact_id}` | GET | 单条详情 |
| `/api/v1/orchestration/facts/{fact_id}` | DELETE | 软失效（`valid_to=now`, `status='retracted'`） |
| `/api/v1/orchestration/facts/stats` | GET | 按 scope 聚合：total / active / superseded / contested |

> 路由须把 `/facts/stats` 注册在 `/facts/{fact_id}` **之前**，否则被路径参数吞掉。
>
> 实际落地（比初稿多一项 `POST /facts`）：只有读端点则账本无入账通道，
> 事实只能靠 M4 的内部写入路径产生 —— 前端「手动补录」与 M3 的面板交互
> 都需要一个公开写入端点，故补 `POST /facts`（scope + text + source + confidence）。

### M3：Fact Ledger 前端呈现

`FactReconBlock` 已有来源分类（`classifySource`）与展开态。扩展：

- 区块底部加 **"事实账本"** 入口按钮 → `data-testid="fact-recon-ledger-open"`
- 新组件 `FactLedgerPanel`（`src/widgets/orchestration/FactLedgerPanel.tsx`）：
  - 按 `status` 分组（active / contested / superseded）
  - `contested` 项高亮 + `data-testid="fact-ledger-item-contested-${index}"`
  - 每项显示 `(subject, predicate)` = `value` + 来源 + 生效区间
- 状态管理：复用 `laneBoardStore` 模式，新建 `src/entities/orchestration/factLedgerStore.ts`（Zustand）

### M4：侦察缓存 + 工具事实提取

**缓存键**：`sha256(goal_normalized + "|" + 相关文件 mtime+size 哈希)` —— 文件变了缓存自然失效。
**TTL**：`scout_cache_ttl_hours`（默认 24h）。命中则**跳过 scout LLM 调用**，直接复用缓存 payload（仍走 `emit` 进度，标 `status="skipped", kind="skip_reason"`）。
**失败处理**：cache 读写异常一律 `try/except` 吞掉并继续（缓存是优化，不是正确性依赖）。

**工具结果自动提取 facts**：scout agent 每轮工具调用返回后，对结构化结果（如 `{"title":..., "url":..., "snippet":...}`）按已知键名映射为 `(subject=url, predicate=title/snippet, value=content)` 入账；无法识别的工具结果**不入账**。

### M5：Prompt Cache 共享（PrefixGate）

**问题**：wave 内 `asyncio.gather` 同时发起 N 个子 agent，每个都独立计费前缀 token。Hermes 的做法是**先发一个"前缀锚"请求把公共前缀写进 cache，后续请求命中**。

**实现**（`backend/orchestration/prompt_cache_gate.py`）：

```python
class PromptCacheGate:
    """串行化首批派发，让首个请求把共享前缀写入 provider prompt cache。"""
    def __init__(self, enabled: bool = True, min_group: int = 2):
        ...
    async def gather(self, coros: List[Awaitable], *, prefix_key: str) -> List[Any]:
        # 组内首个先跑（写入 cache），其余在首个完成后并发
        ...
```

**接入点**：`chat_dispatcher.py` wave 循环内，把
`await asyncio.gather(*(_run_one(s) for s in runnable))`
替换为
`await self._cache_gate.gather([_run_one(s) for s in runnable], prefix_key=...)`。

**语义保证**：
- `min_group=1`（单任务）→ 行为与现在完全一致（不引入延迟）
- 首个任务失败 → 后续照常并发（**不 fail-open 成整组失败**）
- gate 只**排序**，不改变任务语义与并发上限（`max_concurrent_subagents` 信号量仍在 `_run_one_inner` 内生效）

> **行数控制**：接入需 ~8 行。为腾出行数，同波次把级联失败块抽出（见 M7），净减 ~22 行。

### M6：Lane 可观测性增强（承接 2026-12-02 方案 §6）

**后端**：扩展 `ChatDispatcher._publish_task_lifecycle` 的 payload：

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

`used_tokens` / `current_tool` 由 `SubagentRunner` 通过 `event_sink` 上报（subagent 每次工具调用后发 `subagent_event`），dispatcher 在 `_run_one` 收尾时汇总。

**前端**：
- `laneBoardStore.applyCanonicalEvent` 解析新字段到 lane
- `LaneCard` 增加：token 徽章（`lane-tokens`）、模型徽章（`lane-model`）、当前工具（`lane-current-tool`）、父子指示（`lane-parent`）
- `BoardSummaryBar` 增加 **总 token / 总耗时** 聚合（`board-summary-tokens` / `board-summary-elapsed`）

### M7：执行韧性（级联策略 + 崩溃恢复）

**级联策略**（抽出到 `backend/orchestration/cascade.py`）：

```python
CASCADE_POLICIES = ("fail", "skip", "continue")

def apply_cascade_failure(by_id, deps_by_id, newly_failed, cumulative_failed,
                          emit_status, policy="fail") -> None:
    """policy: fail=下游置 failed（现行为）；skip=下游置 skipped；continue=仅记录不阻断"""
```

策略由 `TaskPacket.escalation_policy` / `OrchSettings` 决定，默认 `fail`（保持现行为，向后兼容）。

**崩溃恢复**（`backend/orchestration/lane_recovery.py`）：启动期对账——

1. 查 `orch_lanes` 中 `status='running'` 且心跳超时的 lane
2. 判为 **orphaned** → 置 `failed`，`error="orphaned_after_restart"`
3. 若其所属 run 的 `orch_runs.status` 仍为 `running` → 置 `interrupted`，交由用户显式 `rerunFailed` 恢复（**不自动续跑**，避免重启后重复副作用）

> **已知 bug 规避**：`backend/orchestration/heartbeat.py` 的 `check_heartbeats()` 把秒级 `time.time()` 与毫秒级 `last_ping_at` 混用，永不触发。新代码**只用** `LaneRegistry.get_stalled_lanes` / `LaneFreshness`，不碰该 monitor。

### M8：Plan 生命周期（强制审批 + markdown + 修订历史）

- **强制门禁**：`require_plan_approval_complex=True` 时，`complexity_classify` 判定为 complex 的计划**必须**经 `confirmRun` 才能派发（现有 `PlanApprovalBar` UI 复用，仅补后端拦截）
  - 拦截点：`ChatDispatcher.dispatch()`（唯一派发咽喉，覆盖前台 + 后台路径）
  - 复杂度来源：拆解时把 message 级 `complexity` 结论写进 `orch_runs.plan_json["complexity"]`；修订计划时该字段**必须保留**（否则用户编辑后门禁失效）
  - 失败语义：配置读取失败 → 视为门禁关闭（不误拦）；门禁开启后持久化读取失败 → fail-closed（拦截）
- **修订历史**：每次 `updatePlan` 写一条 `orch_plan_revisions`（`revision` 自增），`orch_runs.plan_json` 仍是当前版本；提供 `GET /api/v1/orch/runs/{run_id}/plan/revisions`
- **markdown 落地**：计划确认时写 `docs/plans/<run_id>-plan.md`（与本方案同格式），并在响应中返回仓库相对路径

### M9：研究技能路由

`backend/orchestration/research_router.py`：

| 问题类型 | 判据 | 后端 |
|---------|------|------|
| `academic` | 含"论文/文献/citation/研究综述"等 | 文献调研管线 |
| `code` | 含"实现/重构/API/报错"等 + 含代码标识符 | GitHub 代码检索 |
| `web` | 其余 | 通用 web 检索 |

路由结果写进 `scout_facts_detail.research_report`，并在进度流里以 `kind="tool_call"` 标注实际走的后端。**路由失败降级为默认 `web`**（不阻断侦察）。

### M10：Plan 模板库

`backend/orchestration/plan_templates/` 放 ≥4 个 JSON 模板（bug 修复 / 功能实现 / 重构 / 调研），每个含 `id` / `match_keywords` / `tasks`（goal + acceptance + deps 形状）。`decompose` 前先尝试模板命中，命中则用模板骨架 + LLM 填充具体 goal。**命中失败直接走原 LLM 分解路径**（无回归风险）。

### M11：SSE 跨平台进度推送

`backend/api/orchestration_events_router.py`：

```
GET /api/v1/orchestration/runs/{run_id}/events   (text/event-stream)
```

复用 `backend/domain/orch_events.py` 的 `EventHub.subscribe`，把 canonical `RunEvent` 逐条以 SSE 帧下发。Web / 远程客户端不再依赖 Electron IPC。

> **鉴权**：受 `LocalAuthMiddleware` 保护，`Authorization: Bearer` 头照常校验；SSE 走 `fetch` 读流或 `EventSource` + header 注入。

## 实施步骤

- [x] M1：迁移 v28 + `OrchSettings` 扩展 + `test_schema_migrations.py` 版本集合更新
- [x] M2：Fact Ledger 后端内核（模型 + 仓储 + API）
- [x] M3：Fact Ledger 前端呈现（store + panel + FactReconBlock 入口）
- [x] M4：侦察缓存 + 工具事实提取
- [x] M5：Prompt Cache 共享（PrefixGate）
- [x] M6：Lane 可观测性增强（后端 payload + 前端徽章 + 汇总）
- [x] M7：执行韧性（级联策略 + 崩溃恢复）
- [x] M8：Plan 生命周期（强制审批 + 修订历史 + markdown）
- [x] M9：研究技能路由
- [x] M10：Plan 模板库
- [x] M11：SSE 跨平台进度推送
- [ ] 双分支同步：cherry-pick 到 `release/win7` + py38 兼容适配
- [ ] 归档：并入 `docs/technical/186-agent-capability-optimization.md`，删除本 plan 文件

## 风险评估

| 风险 | 等级 | 缓解 |
|------|------|------|
| **棘轮超限**：`chat_dispatcher.py` 仅 1 行余量，改动必超 | 高 | 所有新逻辑落新模块；级联块抽出净减 22 行；每波次跑 `scripts/architecture-check.mjs` |
| **py38 兼容**：win7 严格版拦截 `list[str]` / `tuple[...]`（**函数局部注解也拦**） | 高 | 新代码统一 `Optional[X]` / `List[X]` / `Dict[X]`；`from __future__ import annotations` **不豁免** dataclass 字段注解的 PEP 585 |
| **迁移版本集合**：新增迁移必改 `test_schema_migrations.py` | 中 | M1 同批改，断言集合 `{1..28}` |
| **Prompt cache 语义变更**：串行化首批可能拉长首批延迟 | 中 | `min_group=2` 门槛；单任务不触发；首个失败不牵连后续 |
| **事实误判**：启发式拆 `(subject, predicate)` 可能拆错 | 中 | 拆不出**不入账**，只计 `unparsed`；矛盾标 `contested` 不自动取代 |
| **SSE 连接泄漏** | 中 | 客户端断连时 `finally` 取消订阅任务 |
| **依赖审计门禁** | 低 | 零新增依赖；`jsonschema` 不引入 |
| **ruff ERA001 / Q000** | 低 | 中文注释改 docstring；字符串统一双引号 |

## 依赖

- Python：`sage-backend`（main）/ `sage-backend-py38`（win7）
- Node：`/home/fz/.nvm/versions/node/v25.9.0/bin/node`
- 参考实现：`/home/fz/project/agent` 工作区（Hermes / OpenClaw / deepseek-harness）
- 上游方案：`docs/plans/2026-12-02_agent-orchestration-display-optimization.md`（§6 延后项由本方案 M6 承接）
