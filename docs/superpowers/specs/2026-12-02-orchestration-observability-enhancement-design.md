# 智能体编排可观测性增强设计方案

> **日期**: 2026-12-02
> **分支**: `feat/orchestration-observability`（worktree: `.worktrees/feat-orchestration-observability`）
> **参考项目**: deepseek-harness (dsh)、ZCode
> **状态**: 待用户评审

---

## 1. 背景与目标

### 1.1 现状（已核验的代码事实）

本节所有结论均来自对当前代码的逐条核对，行号以 `main` 基线为准。

| 维度 | 现状 | 痛点 |
|------|------|------|
| **智能体展示** | `src/widgets/chat/SubagentLivePanel.tsx:35-38` 只渲染 `status === 'running'` 且有 `liveStep` 的行，前缀是纯文本 `[task_id · agent_id]` | 同一轮多个 agent 无法区分；完成/失败的 agent 在运行期完全不可见；run 结束后由 `RunSummaryPanel` 接手，但只列**失败**任务，成功任务无痕迹 |
| **编排协作** | `backend/orchestration/topology.py:52 build_waves` 已实现 Kahn 拓扑分层，`backend/orchestration/chat_dispatcher.py:1323-1338` 已按波次调度（波内并行、波间屏障、级联失败） | 波次信息**从未被发出**——前端全仓 `grep -rn "wave" src/` 无任何命中。用户看不到"现在跑到第几阶段" |
| **预先调研** | `backend/orchestration/plan_preflight.py` 已实现 clarify → complexity_classify → scout/scout_deep 四阶段 | **活 bug**：后端发 `{"state":"orch_preflight","phase":"clarify"}`，前端读 `evt.preflight_phase`（`src/features/send-message/orchestrationEvents.ts:42`）。全仓 `grep -rn "preflight_phase" backend/` **零命中** → 前端永远拿到 `undefined` → 预检进度指示条**从不渲染** |
| **事实侦察** | scout_lite 返回**纯字符串**（`plan_preflight.py:426 _scout`），经 `context["scout_facts"]` 注入 planner prompt（`planner.py:502-517`） | 事实无置信度标注，planner 无法区分"已核实"与"推测"；用户也看不到侦察依据 |
| **任务规划** | `Planner`（`planner.py:234 Plan`）产出 DAG + `reasoning`，前端 `PlanCard` 已展示 | 规划的**事实依据**（scout_facts）与**历史经验**不可见、不可复用；重复任务反复调研 |

### 1.2 目标（映射用户提出的五个维度）

| 用户维度 | 本方案对应 |
|----------|-----------|
| 智能体调用展示 | §4.1 智能体视觉身份 + 状态三色灯 |
| 编排协作 | §4.2 波次进度可见化 |
| 预先调研 | §4.3 预检阶段指示修复 + 事实置信度分级 |
| 事实侦察 | §4.3 事实置信度分级（结构化事实） |
| 任务规划 | §4.4 历史会话引用注入 planner prompt |

**核心判断**：sage **已经**具备波次调度、预检四阶段、scout 只读侦察、planner 事实注入等全部机制。本次工作**不发明新编排模型**，而是把既有能力**暴露出来**并修掉一个让既有能力完全失效的字段 bug。工程量因此从"重构编排内核"降到"接线 + 呈现"。

---

## 2. 范围

### 2.1 本次包含

- **P0** — 修复 `orch_preflight` 事件字段不匹配（预检进度指示条当前完全失效）
- **P0** — 智能体视觉身份（稳定配色）+ 状态三色灯
- **P0** — 波次进度可见化（把既有 `build_waves` 结果发出并渲染）
- **P1** — 侦察事实置信度分级（verified / likely / unknown）+ 前端展示
- **P1** — 历史会话引用（bounded snapshot 注入 planner prompt）

### 2.2 本次不包含

- 动态工作流脚本（架构级变更，独立 PR）
- 可续子智能体 / 智能体间通信工具（独立 PR）
- 横向时间线 UI（ZCode `WorkflowTimeline` 风格，投入大，后续迭代）
- `orchestration_router._execute_plan_lanes` 路径的波次化 —— 该路径按设计**全并行**（`backend/api/orchestration_router.py:655` docstring："不强制 DAG 拓扑"），与 ChatDispatcher 语义不同，本次只覆盖 ChatDispatcher

---

## 3. 关键事实核验（本方案的事实基础）

### 3.1 事件传输链路（新增事件零后端基建成本）

```
后端 dict {"state": "<discriminator>", ...}
  → entry_queue.put_nowait(event)          # chat_dispatcher.py:1813 附近 _emit_task_status
  → SSE 逐行 JSON                          # backend/api/chat_stream_sinks.py:27 StreamEventSink
  → JSON.parse(trimmed) as AgentEvent      # src/shared/api/llmStream.ts:200（纯透传，不做字段改名）
  → applyOrchestrationEventToBoard(evt, sid)  # src/features/send-message/orchestrationEvents.ts
  → useChatStreamStore 槽位写入
```

**结论**：新增一个 `state` 只需要改 ① 后端 emit dict ② `AgentEvent` state 联合类型 ③ `orchestrationEvents.ts` 加 handler。前端无传输层改动。

### 3.2 波次机制已存在

`backend/orchestration/topology.py:52`：

```python
def build_waves(task_ids: List[str], deps_by_id: Dict[str, List[str]]) -> List[List[str]]:
    """Kahn 分层：第 i 波的所有依赖都在前 i-1 波内完成。"""
```

`backend/orchestration/chat_dispatcher.py:1331-1338`：

```python
for wave in waves:
    runnable = [by_id[tid] for tid in wave if by_id[tid].status not in ("failed", "cancelled")]
    await asyncio.gather(*(_run_one(s) for s in runnable))
```

依赖来源：`plan_item["depends_on"]` + `followup_parent_id`（`chat_dispatcher.py:1295-1308`）。重派任务会剥离指向重派源的依赖（`:1310-1317`）。

**注意**：`Task.depth`（`backend/orchestration/models.py:35`）是**计划层级**深度（parent 归属与展示），**不是** DAG 深度，不可用作波次键。波次索引才是正确的"阶段"标识。

### 3.3 preflight 字段不匹配（活 bug，已确认）

| 位置 | 字段 |
|------|------|
| 后端 `plan_preflight.py:222, 244, 338, 429` | `"phase": "clarify" / "scout_deep" / "scout" / "complexity_classify"` |
| 后端 `preflight_phase` | **全仓零命中** |
| 前端 `orchestrationEvents.ts:42` | `if (evt.state === 'orch_preflight' && evt.preflight_phase)` |
| 前端 `chatAndEventTypes.ts:760` | `preflight_phase?: 'clarify' \| 'scout' \| 'complexity_classify' \| 'execution_mode_classify'` |
| 前端 `chatStreamStore.ts:261` | 同上联合类型（**缺 `'scout_deep'`**） |

SSE 是原始 JSON 透传（`llmStream.ts:200`），后端改名为唯一修法。前端侧同时补 `'scout_deep'`。

### 3.4 scout 事实链路

- `_scout(client, message, emit, clarifications, max_iterations)` → `str`（`plan_preflight.py:426`），截断至 `SCOUT_FACTS_MAX_CHARS = 4000`（`:59`）
- prompt 在 `plan_preflight.py:102 _SCOUT_SYSTEM_PROMPT`，要求"最后输出分点事实清单（每条一句话并注明来源）"
- 结果写入 `result["scout_facts"]`，经 `legacy_routes.py:958-975` 透传到 planner context
- planner 在 `planner.py:502-517` 渲染为独立区块："侦察发现（只读侦察员产出，拆解的事实依据）"
- **complex 任务另有 scout_deep**：`scout_deep.research()` → `ResearchReport`（`backend/orchestration/research_report.py`，含 `findings[].relevance` / `confidence`），走 `research_complete` 事件 + `ResearchSummaryCard`，**不在本次范围**

### 3.5 前端 token 现状（重要）

`tailwind.config.js` 实际可用的语义 token：

- 状态色：`bg-success` / `bg-error` / `bg-warning` / `bg-info` / `bg-faint`
- 文字：`text-text` / `text-text-secondary` / `text-text-muted` / `text-text-inverse`
- 背景：`bg-bg` / `bg-bg-muted` / `bg-bg-subtle` / `bg-bg-hover` / `bg-bg-active`
- 字号：`text-ui-xl` / `ui-lg` / `ui-base` / `ui-caption` / `ui-sm` / `ui-2xs` / `ui-xs`
- 圆角：`rounded-radius-sm` ~ `rounded-radius-2xl`

**不存在**：`bg-destructive`（应为 `bg-error`）、`bg-foreground-subtlest`（应为 `bg-faint`）、`bg-agent-*`（无 agent 配色机制）。

**已知历史问题**：`text-text-tertiary` 在全仓被大量使用（如 `SubagentLivePanel.tsx:60`、`RunSummaryPanel.tsx:73`），但 `tailwind.config.js` 的 `text` 子键只有 `DEFAULT/secondary/muted/inverse` → 该类名**不生成任何 CSS**（静默失效，颜色继承父级）。本方案的新代码**不使用** `text-text-tertiary`，改用 `text-text-muted`；历史存量问题不在本次范围内单独修（涉及 1284 处引用，应作为独立清理任务）。

### 3.6 架构棘轮约束

`architecture-policy.json`：`maxFileLines = 800`，`architecture-baseline.json` 记录存量文件的行数上限（只增不减地棘轮）。

| 文件 | 当前 | baseline | 处置 |
|------|------|----------|------|
| `backend/orchestration/chat_dispatcher.py` | 2417 | 2418 | 新增代码放**新模块**，dispatcher 内只加调用行 → 需 bump baseline 至实际行数 |
| `src/features/send-message/chatStreamStore.ts` | 936 | 937 | 新增槽位 → 需 bump baseline |
| `src/shared/api/types/chatAndEventTypes.ts` | 962 | 963 | 新增事件类型 → 需 bump baseline |
| `backend/orchestration/plan_preflight.py` | 511 | 未收录 | 限额 800，余量充足 |
| `backend/orchestration/planner.py` | 643 | 未收录 | 限额 800，余量 157 行 |
| `backend/data/session_repo.py` | 1218 | 1218 | **只读使用，不改动** |

棘轮 baseline 需在 `main` 与 `release/win7` **两个分支各自独立更新**（两分支基线不同）。

### 3.7 Python 3.8 兼容（release/win7 分支）

`scripts/check_py38_compat.py` 拒绝 `backend/` 与 `packages/sage-core/` 中的 PEP 585 内建泛型与 PEP 604 联合类型注解，**函数局部注解同样被拦截**。本方案所有后端代码：

- 用 `List[str]` / `Dict[str, Any]` / `Optional[...]`，**不用** `list[str]` / `dict | None`
- Pydantic 字段用 `Optional[...]`，**不用** `X | None`
- 新模块避免依赖 3.9+ 语法

---

## 4. 设计方案

### 4.1 智能体视觉身份 + 状态三色灯

#### 4.1.1 设计取舍

参考 ZCode：agent 头像用**固定调色板按实例索引**着色，**绝不编码状态**；状态由独立的"站台灯"（station lamp）表达。

因此本方案拆成两个正交维度：

| 维度 | 载体 | 语义 |
|------|------|------|
| **身份**（谁） | 彩色圆点 | 恒定，同一 agent 永远同色 —— 帮助用户在多 agent 并行时区分 |
| **状态**（怎么样） | 语义灯 | 运行中/成功/失败/排队 —— 用语义 token，随主题变化 |

ZCode 的关键约束是"身份色不得承载状态信息"。本方案遵循：彩色圆点只用固定 HEX（不随主题变化，身份稳定），状态灯用 Tailwind 语义 token（随主题变化）。

**为何用固定 HEX 而非扩展 `role-*` Tailwind 家族**：`tailwind.config.js:61-70` 的 `role-*` 只有 blue/green/purple/orange 四色，且每色需在 `src/index.css` 同步维护浅色/深色两套 CSS 变量（约 8 个新变量 × 2 主题）。身份色是**装饰性**的，不承载语义，也不需要随主题切换 —— 固定 HEX 更省事且与 ZCode 一致。状态色才用语义 token。

#### 4.1.2 身份色分配（新增 `src/shared/lib/agentIdentity.ts`）

```ts
// src/shared/lib/agentIdentity.ts
/**
 * 智能体身份色（固定调色板）。
 *
 * 身份色只表达"这是哪个 agent"，不承载状态信息 —— 状态由
 * getStatusLampClass() 的语义 token 表达。调色板对齐 ZCode 的
 * 九色固定盘，取中明度以便在浅色/深色主题下都可读。
 */
export const AGENT_IDENTITY_PALETTE = [
  '#4C8DF6', // blue
  '#26A96C', // green
  '#E8833A', // orange
  '#8B5CF6', // purple
  '#0EA5E9', // sky
  '#EC4899', // pink
  '#14B8A6', // teal
  '#EAB308', // amber
  '#6366F1', // indigo
] as const;

export type AgentStatusValueLite =
  | 'queued'
  | 'running'
  | 'done'
  | 'failed'
  | 'cancelled'
  | 'skipped';

export interface AgentIdentity {
  /** 固定 HEX 身份色（inline style 用，不走 Tailwind） */
  color: string;
  /** 身份色在调色板中的下标，便于测试断言 */
  index: number;
}

/** FNV-1a 32 位散列 —— 同一 agent_id 恒定映射到同一色。 */
export function getAgentIdentity(agentId: string): AgentIdentity {
  const key = agentId || 'unknown';
  let hash = 0x811c9dc5;
  for (let i = 0; i < key.length; i++) {
    hash ^= key.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  const index = hash % AGENT_IDENTITY_PALETTE.length;
  return { color: AGENT_IDENTITY_PALETTE[index], index };
}

/** 状态灯 —— 语义 token，随主题变化。 */
export function getStatusLampClass(status: AgentStatusValueLite | undefined): string {
  switch (status) {
    case 'running':
      return 'bg-warning animate-pulse';
    case 'done':
      return 'bg-success';
    case 'failed':
      return 'bg-error';
    case 'queued':
      return 'bg-info';
    case 'cancelled':
    case 'skipped':
      return 'bg-faint';
    default:
      return 'bg-faint';
  }
}
```

> 放在 `src/shared/lib/`（而非 `.tsx`）以避开 `react-refresh/only-export-components` 约束。

#### 4.1.3 运行期面板（改 `SubagentLivePanel.tsx`）

保持"只渲染运行中"的既有语义（与 `RunSummaryPanel` 的终态职责互斥，见 `Chat.tsx:724` 注释与 `RunSummaryPanel.test.tsx:46`），但每行升级为：状态灯 + 身份色圆点 + agent_id + goal 摘要 + liveStep。

```tsx
// src/widgets/chat/SubagentLivePanel.tsx（改写 rows 渲染部分）
// 注意：仓库用 `import { clsx } from 'clsx'`，没有 cn() 包装器。
const rows = taskBoard.plan
  .map((item) => ({
    item,
    live: taskBoard.live?.[item.task_id],
    status: taskBoard.statuses[item.task_id]?.status,
  }))
  .filter(
    ({ item, live }) =>
      taskBoard.statuses[item.task_id]?.status === 'running' && Boolean(live?.liveStep),
  );

// …渲染
{rows.map(({ item, live }) => {
  const identity = getAgentIdentity(item.agent_id);
  return (
    <li key={item.task_id} className="flex items-center gap-2 min-w-0">
      <span
        className={clsx('w-1.5 h-1.5 rounded-full shrink-0', getStatusLampClass('running'))}
        aria-hidden="true"
      />
      <span
        className="w-2 h-2 rounded-full shrink-0"
        style={{ backgroundColor: identity.color }}
        title={item.agent_id}
        aria-hidden="true"
      />
      <span className="text-text-secondary shrink-0 max-w-[140px] truncate">
        {item.agent_id}
      </span>
      <span className="text-text-muted truncate">{live!.liveStep}</span>
    </li>
  );
})}
```

> 过滤条件保持原样（仅 `running` 且有 `liveStep`）—— 这条约束是 `RunSummaryPanel` 终态互斥的一半，不能放宽。

保留：`data-testid="subagent-live-panel"` / `subagent-live-toggle`、终端面板打开时自动折叠、`evaluateSubagentLivePanelAudit` / `exportSubagentLivePanelAuditJson` 及其审计测试。

#### 4.1.4 终态名册（改 `RunSummaryPanel.tsx`）

在既有"本次运行 / 未完成的任务 / 文件变更"之间插入**智能体名册**区块：列出本 run 全部任务，每行 = 状态灯 + 身份色圆点 + agent_id + goal 摘要。

这补上了当前的能力缺口：成功任务的 agent 在 run 结束后完全不可见。

名册数据源：`taskBoard.plan`（任务清单）+ `taskBoard.statuses`（权威状态）。

```tsx
// src/widgets/chat/RunSummaryPanel.tsx
// 名册：以 plan 为任务全集，以 statuses 为状态来源（缺失视为 queued）。
const roster = (taskBoard.plan ?? []).map((item) => {
  const status = taskBoard.statuses?.[item.task_id];
  return {
    taskId: item.task_id,
    agentId: item.agent_id,
    goal: status?.goal ?? item.goal,
    status: status?.status ?? 'queued',
  };
});
```

```tsx
{/* 智能体名册 */}
{roster.length > 0 ? (
  <div data-testid="run-summary-roster">
    <div className="mb-0.5 text-text-muted">智能体执行名册</div>
    <ul className="space-y-0.5">
      {roster.map(({ taskId, agentId, goal, status }) => {
        const identity = getAgentIdentity(agentId);
        return (
          <li key={taskId} className="flex items-center gap-1.5 min-w-0">
            <span
              className={clsx('w-1.5 h-1.5 rounded-full shrink-0', getStatusLampClass(status))}
              aria-hidden="true"
            />
            <span
              className="w-2 h-2 rounded-full shrink-0"
              style={{ backgroundColor: identity.color }}
              aria-hidden="true"
            />
            <span className="text-text-secondary shrink-0 max-w-[120px] truncate">{agentId}</span>
            <span className="text-text-muted truncate">{goal}</span>
          </li>
        );
      })}
    </ul>
  </div>
) : null}
```

> 空壳守卫同步调整：早退条件加上 `roster.length === 0`，保证"无进度 / 无失败 / 无文件变更 / 无名册"时仍不渲染（既有测试 `RunSummaryPanel.test.tsx:184` 「三个维度全空时不渲染空壳」依赖这一点 —— 该用例 `plan: []`，名册为空，行为不变）。

---

### 4.2 波次进度可见化

#### 4.2.1 后端：发出波次事件

在 `chat_dispatcher.py` 的波次循环前后发出事件。**波次计算与调度逻辑完全不动**，只在循环边界加 emit。

新增事件形态（沿用 `{"state": "<disc>"}` 判别式）：

```json
{
  "state": "wave_progress",
  "run_id": "...",
  "wave_index": 0,
  "total_waves": 3,
  "task_ids": ["t1", "t2"],
  "status": "started",
  "completed_count": 0,
  "failed_count": 0
}
```

`status` 取值：`started`（本波开始） / `completed`（本波全部终态）。`completed_count` / `failed_count` 在 `completed` 时给出本波累计统计。

为把 dispatcher 的新增行数压到最小、且不让 2417 行的巨型文件继续膨胀，**emit 逻辑放进新模块** `backend/orchestration/wave_progress.py`：

```python
# backend/orchestration/wave_progress.py
"""波次进度事件 —— 把既有的拓扑分波结果暴露给前端。

编排内核（topology.build_waves）已实现 Kahn 分层调度，本模块只负责
把分波结果翻译成前端可消费的事件，不改变任何调度语义。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


def wave_started_event(
    run_id: str,
    wave_index: int,
    total_waves: int,
    task_ids: List[str],
) -> Dict[str, Any]:
    return {
        "state": "wave_progress",
        "run_id": run_id,
        "wave_index": wave_index,
        "total_waves": total_waves,
        "task_ids": list(task_ids),
        "status": "started",
        "completed_count": 0,
        "failed_count": 0,
    }


def wave_completed_event(
    run_id: str,
    wave_index: int,
    total_waves: int,
    task_ids: List[str],
    completed_count: int,
    failed_count: int,
) -> Dict[str, Any]:
    return {
        "state": "wave_progress",
        "run_id": run_id,
        "wave_index": wave_index,
        "total_waves": total_waves,
        "task_ids": list(task_ids),
        "status": "completed",
        "completed_count": completed_count,
        "failed_count": failed_count,
    }
```

dispatcher 内（`chat_dispatcher.py:1331` 附近）：

```python
for wave_index, wave in enumerate(waves):
    self._emit_wave_progress(
        wave_started_event(self.run_id, wave_index, len(waves), wave)
    )
    runnable = [...]
    await asyncio.gather(*(_run_one(s) for s in runnable))
    self._emit_wave_progress(
        wave_completed_event(
            self.run_id, wave_index, len(waves), wave,
            completed_count=sum(1 for t in wave if by_id[t].status == "done"),
            failed_count=sum(1 for t in wave if by_id[t].status in ("failed", "cancelled")),
        )
    )
    …
```

`_emit_wave_progress` 与既有 `_emit_task_status` 同款：**队列满 / 队列关闭时静默降级**（进度尽力而为，绝不阻塞调度）。

> `chat_dispatcher.py` 当前 2417 行 / baseline 2418。新增约 8-10 行 → 需按棘轮协议把该文件 baseline 条目 bump 到新行数（只改这一个条目）。dispatcher 是 2400+ 行的巨型文件，是本方案唯一触碰的巨型文件；新增逻辑全部外置。

#### 4.2.2 前端：波次进度条

**类型**（`src/shared/api/types/chatAndEventTypes.ts`）：

```ts
// 编排波次进度 —— 后端 topology.build_waves 的分波结果透出。
export interface WaveProgressEvent {
  state: 'wave_progress';
  run_id: string;
  wave_index: number;
  total_waves: number;
  task_ids: string[];
  status: 'started' | 'completed';
  completed_count: number;
  failed_count: number;
}
```

并在 `AgentEvent` 的 state 联合类型中追加 `'wave_progress'`。

**Store 槽位**（`src/features/send-message/chatStreamStore.ts`）：

```ts
export interface WaveProgressState {
  runId: string;
  totalWaves: number;
  currentIndex: number;
  /** 每个波次一条，索引 = wave_index */
  waves: Array<{
    taskIds: string[];
    status: 'started' | 'completed';
    completedCount: number;
    failedCount: number;
  }>;
}
```

新增槽位 `waveProgress: WaveProgressState | null`，并加入 `SessionStreamSlots` / `EMPTY_SLOTS` / `setWaveProgress` action（不可变更新）。

**事件应用**（`src/features/send-message/orchestrationEvents.ts`）：

```ts
if (evt.state === 'wave_progress' && evt.run_id) {
  const wave = evt as WaveProgressEvent;
  board.setWaveProgress(sid, wave.run_id, (prev) => {
    const waves = [...(prev?.waves ?? [])];
    waves[wave.wave_index] = {
      taskIds: wave.task_ids,
      status: wave.status,
      completedCount: wave.completed_count,
      failedCount: wave.failed_count,
    };
    return {
      runId: wave.run_id,
      totalWaves: wave.total_waves,
      currentIndex: wave.wave_index,
      waves,
    };
  });
  return true;
}
```

**组件**（新增 `src/widgets/chat/WaveProgressBar.tsx`）：横向节点条，节点 = 一个波次；`completed` → `bg-success`，`started` → `bg-warning animate-pulse`，未开始 → `bg-faint`；节点间连线按状态着色。渲染在 `Chat.tsx` 的 `PlanApprovalBar` 之下、`SubagentLivePanel` 之上。

> `Chat.tsx` 已是千行级文件，新增仅一个 JSX 标签 + 一个 import。

---

### 4.3 预检阶段指示修复 + 事实置信度分级

#### 4.3.1 字段修复（P0，最小改动）

**后端**（`backend/orchestration/plan_preflight.py`）：4 处 emit 的 `"phase"` 改为 `"preflight_phase"`。

```python
await _emit(emit, {"state": "orch_preflight", "preflight_phase": "clarify"})
```

**兼容性**：保留 `"phase"` 键不动（旧前端仍可读），新增 `"preflight_phase"`。这样不破坏任何在途的客户端假设，也避免"改名即破坏"。

**前端**：

- `chatAndEventTypes.ts:760` 与 `chatStreamStore.ts:261` 的联合类型补 `'scout_deep'`（后端 `:244` 已在发，但类型里没有）。
- `orchestrationEvents.ts:42` 改为兼容读两个键：

```ts
if (evt.state === 'orch_preflight') {
  const phase = evt.preflight_phase ?? (evt as { phase?: string }).phase;
  if (phase) {
    board.setPreflightPhase(sid, phase);
    return true;
  }
}
```

**修复效果**：`PlanApprovalBar.tsx:310-318` 的预检指示条（澄清 / 复杂度分类 / 执行模式分类）**首次真正可见**。

#### 4.3.2 事实置信度分级

**新增 `backend/orchestration/scout_facts.py`**：

```python
"""侦察事实的解析与置信度分级。

scout_lite 的产出是一段纯文本（分点事实清单）。本模块把它解析成
结构化事实并标注置信度，供前端展示、供 planner 区分"已核实/推测"。

置信度由 scout 输出行的前缀决定：
    [verified] 事实描述     —— 直接读到源码/文档，可核实
    [likely]   事实描述     —— 由上下文推断，大概率成立
    [unknown]  事实描述     —— 不确定，需进一步确认

无前缀的行按 [unknown] 处理（保守默认）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List

VERIFIED = "verified"
LIKELY = "likely"
UNKNOWN = "unknown"

_CONFIDENCE_VALUES = (VERIFIED, LIKELY, UNKNOWN)

_FACT_LINE = re.compile(
    r"^\s*[-*·]?\s*\[(?P<confidence>[a-zA-Z]+)\]\s*(?P<content>.+?)\s*$"
)


@dataclass
class ScoutFact:
    """一条侦察事实。"""

    content: str
    confidence: str = UNKNOWN
    source: str = ""


def parse_scout_facts(raw: str, max_items: int = 20) -> List[ScoutFact]:
    """把 scout 纯文本解析为结构化事实列表。

    解析失败不抛异常 —— 解析不出任何事实时返回空列表，调用方按
    "无分级事实" 降级（与 sage 既有的"增强项失败不阻断"口径一致）。
    """
    facts: List[ScoutFact] = []
    if not raw:
        return facts
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        match = _FACT_LINE.match(text)
        if match:
            confidence = match.group("confidence").strip().lower()
            content = match.group("content").strip()
            if confidence not in _CONFIDENCE_VALUES or not content:
                continue
            facts.append(ScoutFact(content=content, confidence=confidence))
            continue
        # 无前缀的裸事实行 → 保守判为 unknown
        if text.startswith(("-", "*", "·")):
            content = text.lstrip("-*· ").strip()
            if content:
                facts.append(ScoutFact(content=content, confidence=UNKNOWN))
        if len(facts) >= max_items:
            break
    return facts
```

> py38 安全：`List[...]` + `from __future__ import annotations`。

**prompt 改造**（`plan_preflight.py:102 _SCOUT_SYSTEM_PROMPT`）：在现有"输出分点事实清单"要求后追加前缀约定：

```
最后输出分点事实清单，每条一句话并注明来源，且**必须**以置信度前缀开头：
- [verified] 直接从代码/文件/文档读到的内容（可核实）
- [likely]   基于上下文推断、大概率成立但未直接核实的内容
- [unknown]  不确定、需要进一步确认的内容
示例：
- [verified] 用户认证中间件位于 backend/api/auth_middleware.py:42
- [likely] 该接口的前端调用方只有移动端
```

**事件扩展**：`orch_preflight` 的 scout 事件带上结构化事实（限量 20 条，防事件体膨胀）：

```python
facts = parse_scout_facts(raw)
await _emit(
    emit,
    {
        "state": "orch_preflight",
        "preflight_phase": "scout",
        "phase": "scout",          # 兼容旧前端
        "facts": [f.__dict__ for f in facts],
    },
)
```

**前端**：

- `chatAndEventTypes.ts`：`preflight_phase` 事件增加可选 `facts?: Array<{content: string; confidence: string; source?: string}>`。
- `chatStreamStore.ts`：新增槽位 `preflightFacts`。
- 新增 `src/widgets/chat/FactConfidenceList.tsx`：事实列表 + 置信度徽标。
  - `verified` → `bg-success/10 text-success`，标 `✓`
  - `likely` → `bg-warning/10 text-warning`，标 `~`
  - `unknown` → `bg-faint/20 text-text-muted`，标 `?`
- 渲染位置：`PlanApprovalBar` 的预检指示条内（`PlanApprovalBar.tsx:310-318`），侦察阶段展开事实列表。

> 徽标用 `bg-success/10` 这类**透明度修饰**是 Tailwind v3 对语义色 token 的标准用法（`bg-success` 是 `rgb(var(--color-success-rgb) / <alpha-value>)`，支持 `/10`）。`bg-faint` 同理。

---

### 4.4 历史会话引用（Session Reference）

#### 4.4.1 设计取舍

参考 dsh `session-reference`：把**其他会话的有界快照**注入当前上下文，避免重复调研。

**本次不引入 embedding**。理由：项目已有 `SessionRepository.search()`（标题 LIKE）与 `.list()`，用**关键词重合度 + 时间衰减**打分即可满足"避免重复调研"的核心诉求；引入 embedding 会带来模型加载、索引维护、win7 离线环境的额外风险（`release/win7` 默认气隔）。embedding 版本留待后续迭代。

#### 4.4.2 新增 `backend/orchestration/session_reference.py`

```python
"""历史会话引用 —— 为当前请求检索相关的过往会话快照。

DSH 对标 session-reference：从其它会话抽取**有界**快照注入当前上下文，
避免对相似任务重复调研。

本实现是**纯关键词**版本（标题 token 重合度 + 时间衰减），不依赖
embedding —— win7 分支默认气隔，加模型依赖的收益/风险比不合适。
打分与检索全程只读，失败返回空列表（绝不阻断规划）。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

_TOKEN_RE = re.compile(r"[a-z0-9_一-鿿]+")

# 时间衰减半衰期（天）
_HALF_LIFE_DAYS = 14.0


@dataclass
class SessionReference:
    """一条历史会话引用（注入 planner prompt 的有界快照）。"""

    session_id: str
    title: str
    created_at: int
    score: float
    snippet: str = ""


def _tokenize(text: str) -> Set[str]:
    return {t for t in _TOKEN_RE.findall((text or "").lower()) if len(t) > 1}


def _score(query_tokens: Set[str], title: str, updated_at: int) -> float:
    """关键词重合度 × 时间衰减。"""
    if not query_tokens:
        return 0.0
    title_tokens = _tokenize(title)
    if not title_tokens:
        return 0.0
    overlap = len(query_tokens & title_tokens)
    if overlap == 0:
        return 0.0
    overlap_ratio = overlap / float(len(query_tokens))
    age_days = max(0.0, (time.time() * 1000 - updated_at) / 86400000.0)
    decay = 0.5 ** (age_days / _HALF_LIFE_DAYS)
    return overlap_ratio * decay


class SessionReferenceResolver:
    """按查询检索相关历史会话。"""

    def __init__(self, repository: Any) -> None:
        self._repo = repository

    def resolve(
        self,
        query: str,
        limit: int = 3,
        max_age_days: int = 30,
    ) -> List[SessionReference]:
        """返回最相关的至多 limit 条历史会话引用。

        只读、纯计算。任何异常都被吞掉并返回空列表 —— 引用是增强项，
        不是规划的前置门。
        """
        try:
            sessions = self._repo.list(limit=100, offset=0, archived=False)
        except Exception:  # noqa: BLE001 — 增强项失败不影响主流程
            return []

        query_tokens = _tokenize(query)
        if not query_tokens:
            return []

        cutoff = time.time() * 1000 - max_age_days * 86400000
        scored: List[SessionReference] = []
        for session in sessions:
            if session.updated_at < cutoff:
                continue
            score = _score(query_tokens, session.title, session.updated_at)
            if score <= 0:
                continue
            scored.append(
                SessionReference(
                    session_id=session.id,
                    title=session.title,
                    created_at=session.created_at,
                    score=score,
                )
            )
        scored.sort(key=lambda ref: (-ref.score, -ref.created_at))
        return scored[:limit]


def format_session_references(refs: List[SessionReference]) -> str:
    """渲染成注入 planner prompt 的文本块。"""
    if not refs:
        return ""
    lines = ["相关历史会话（可参考既有结论，避免重复调研）:"]
    for ref in refs:
        lines.append(f"- {ref.title}（{ref.session_id}）")
    return "\n".join(lines)
```

#### 4.4.3 接入 planner

`plan_preflight.run_plan_preflight` 已把 `clarifications` / `scout_facts` 写进返回 dict，`legacy_routes.py:958-975` 透传给 planner context，`planner.py:502-517` 渲染成独立区块。

沿用**同一模式**新增 `session_references` 具名键：

- `plan_preflight.py`：`result["session_references"] = format_session_references(refs)`
- `planner.py:_build_decomposition_prompt`：新增第三个具名键渲染区块

```python
elif key == "session_references" and isinstance(value, str) and value.strip():
    session_references = value.strip()
…
if session_references:
    sections.append(session_references)
```

`Planner` 本身不做检索（保持 Planner 纯 LLM 拆解职责），检索在 preflight 侧完成 —— 与 `scout_facts` 的分工一致。

**降级纪律**：无历史会话 / 检索异常 → 该键缺失 → prompt 中无该区块 → 规划行为与今天完全一致。

#### 4.4.4 前端呈现（最小）

在 `PlanCard` 的"规划思路"（`reasoning`）下方，若本次引用了历史会话，显示一行：

```
参考了 2 个历史会话
```

数据来源：`task_plan` 事件新增可选字段 `session_ref_count: number`（由 planner/preflight 透出）。若不引入该字段，则完全不做前端呈现 —— **本项前端呈现为可选，不阻塞后端能力交付**。

---

## 5. 实施步骤

### Phase 1 — 智能体视觉身份 + 状态三色灯（P0）

- [ ] 1.1 新增 `src/shared/lib/agentIdentity.ts`（调色板 + 散列 + 状态灯映射）
- [ ] 1.2 新增 `src/shared/lib/__tests__/agentIdentity.test.ts`（散列稳定性 / 状态映射全覆盖）
- [ ] 1.3 改 `src/widgets/chat/SubagentLivePanel.tsx`：行内加状态灯 + 身份色圆点 + agent_id
- [ ] 1.4 改 `src/widgets/chat/RunSummaryPanel.tsx`：新增"智能体执行名册"区块
- [ ] 1.5 更新 `Message.r2ReadingPolish.test.tsx` / `RunSummaryPanel.test.tsx` 断言

### Phase 2 — 波次进度可见化（P0）

- [ ] 2.1 新增 `backend/orchestration/wave_progress.py`（纯事件构造）
- [ ] 2.2 `backend/orchestration/chat_dispatcher.py`：波次循环前后 emit（外置逻辑，本文件只加调用行）
- [ ] 2.3 bump `architecture-baseline.json` 的 `backend/orchestration/chat_dispatcher.py` 条目
- [ ] 2.4 新增 `backend/tests/unit/test_wave_progress.py`（事件形状 + 边界）
- [ ] 2.5 前端：`chatAndEventTypes.ts` 加 `WaveProgressEvent` + state 联合类型；bump baseline
- [ ] 2.6 前端：`chatStreamStore.ts` 加 `waveProgress` 槽位与 action；bump baseline
- [ ] 2.7 前端：`orchestrationEvents.ts` 加 `wave_progress` handler
- [ ] 2.8 新增 `src/widgets/chat/WaveProgressBar.tsx` + 在 `Chat.tsx` 挂载
- [ ] 2.9 新增前端测试（wave_progress → 槽位 → 渲染）

### Phase 3 — 预检阶段修复 + 事实置信度（P0 修复 + P1 分级）

- [ ] 3.1 `backend/orchestration/plan_preflight.py`：4 处 emit 增加 `preflight_phase`（保留 `phase` 兼容）
- [ ] 3.2 前端：`chatAndEventTypes.ts` + `chatStreamStore.ts` 的 phase 联合类型补 `'scout_deep'`；bump baseline
- [ ] 3.3 前端：`orchestrationEvents.ts` 兼容读 `preflight_phase` / `phase`
- [ ] 3.4 新增 `backend/orchestration/scout_facts.py` + 单测
- [ ] 3.5 改 `_SCOUT_SYSTEM_PROMPT` 要求置信度前缀
- [ ] 3.6 scout emit 带上 `facts`；`chatAndEventTypes.ts` 扩展 facts 载荷
- [ ] 3.7 前端：`chatStreamStore.ts` 加 `preflightFacts` 槽位；bump baseline
- [ ] 3.8 新增 `src/widgets/chat/FactConfidenceList.tsx` + 挂到 `PlanApprovalBar` 预检指示条
- [ ] 3.9 新增前后端测试

### Phase 4 — 历史会话引用（P1）

- [ ] 4.1 新增 `backend/orchestration/session_reference.py` + 单测
- [ ] 4.2 `plan_preflight.py` 接入检索 → `result["session_references"]`
- [ ] 4.3 `planner.py:_build_decomposition_prompt` 渲染第三个具名区块
- [ ] 4.4 前端可选呈现（`PlanCard` 显示引用会话数）

### Phase 5 — 双分支同步与验收

- [ ] 5.1 win7 兼容改造：确认所有新增后端代码通过 `scripts/check_py38_compat.py`
- [ ] 5.2 双分支各跑：后端单测 + 前端 vitest + `npm run lint` + `npm run build`
- [ ] 5.3 两分支各自 bump 自己的 `architecture-baseline.json`
- [ ] 5.4 cherry-pick 到 `release/win7`，适配 pydantic 1.x（如涉及）
- [ ] 5.5 文档：`docs/technical/` 增补编排可观测性章节

---

## 6. 约束与风险

| 风险 | 等级 | 缓解 |
|------|------|------|
| `chat_dispatcher.py` 2417 行巨型文件再增长 | 中 | 新增逻辑全部外置到 `wave_progress.py`；dispatcher 内只加 emit 调用；baseline 单条目 bump（棘轮协议允许） |
| `chatStreamStore.ts` / `chatAndEventTypes.ts` 逼近 baseline | 中 | 新增代码集中且短；bump baseline 时只改对应条目；避免把可提取的类型塞进这两个文件 |
| 预检字段修复可能影响旧客户端 | 低 | **同时保留** `phase` 与 `preflight_phase` 两个键，双读双写 |
| scout LLM 不遵守前缀格式 | 中 | 解析器对无前缀行保守判 `unknown`；解析不出事实 → 空列表 → 前端不渲染该区块，行为降级不报错 |
| 会话引用检索不准确 | 中 | 纯关键词打分只作为**提示**注入 prompt，不作为约束；召回为空时行为与今天完全一致 |
| 身份色在深浅主题下对比度不足 | 低 | 调色板取中明度（`#4C8DF6` 一类），不使用极暗/极亮色 |
| win7 py38 语法不兼容 | 高 | 全部后端代码用 `List[...]` / `Optional[...]`；合并前必跑 `scripts/check_py38_compat.py` |
| 历史 `text-text-tertiary` 静默失效 | 低 | 新代码一律用 `text-text-muted`；存量清理另开任务（1284 处引用，不在本次范围） |

---

## 7. 验收标准

1. **预检指示条可见**：发起一次需要澄清的请求，聊天区出现"需求澄清中 / 复杂度分类中"指示（当前完全不可见）
2. **智能体可区分**：多 agent 并行时，运行期面板每行有独立身份色圆点与 agent_id；run 结束后 `RunSummaryPanel` 列出全部 agent 名册（含成功任务）
3. **状态灯语义正确**：running=黄脉冲、done=绿、failed=红、queued=蓝、cancelled/skipped=灰
4. **波次进度可见**：有依赖关系的任务编排时，聊天区显示"第 N/M 波"进度条，波次推进时更新
5. **事实带置信度**：侦察阶段结束后展示事实清单，每条带 ✓ / ~ / ? 置信度标记
6. **历史引用生效**：重复性请求的 planner prompt 含"相关历史会话"区块；无历史时 prompt 与今天一致
7. **回归**：`backend/tests/unit/` + 前端 vitest 全绿；`npm run lint` / `npm run build` 无新增告警；`scripts/check_py38_compat.py` 通过

---

## 8. 双分支同步

本方案同时适用于 `main` 与 `release/win7`。同步方式：**cherry-pick + 手工适配**，绝不 merge。

- 后端：win7 需 Python 3.8 兼容（`List` / `Optional`）+ pydantic 1.x 适配
- 前端：win7 Electron 21 / Chromium 106 —— 本方案用到的 CSS（`animate-pulse`、`rounded-full`、透明度修饰）均受支持
- `architecture-baseline.json`：两分支**各自独立** bump（两分支文件行数基线不同）

---

**下一步**：用户评审此方案 → 调用 `writing-plans` skill 产出详细实施计划 → 分阶段实施。
