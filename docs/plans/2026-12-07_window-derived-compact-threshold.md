# 窗口派生压缩阈值方案（修复「不到 20% 就压缩」）

> 日期：2026-12-07
> 分支：`feat/window-derived-compact-threshold`
> 基线：`origin/main` @ `eb606c9fb`
> 来源：用户反馈「上下文压缩太激进，经常不到 20% 上下文就压缩」

## 1. 背景与目标

### 1.1 现象与复现

用户实测：会话历史刚过 ~20% 窗口就被压缩。回放真实会话（`messages.compact_info`
共 13 条压缩记录 + `usage_events.context_breakdown`）确认：

- 首次触发时 **n = 12 条消息，估算 18,231 tokens**；
- 所用模型 `deepseek-flash`，DeepSeek 官方窗口 128K → 触发点仅 **14.2%**；
- 后续每次压缩的 `before` 值在 21,487 / 32,013 之间循环，远未接近窗口容量。

### 1.2 两个根因（缺一不可）

**根因 A —— 压缩阈值与窗口完全脱钩。**
`backend/chat/compaction.py::default_compact_threshold()` 恒定走
`resolve_history_budget(None)` → `max(6000×3, 18000)` = **18,000**。
`resolve_history_budget` 本有「窗口 − 16,384」分支，但调用方永远传 `None`，
窗口信息在压缩链路里**从未被使用**。18,000 与模型真实窗口无关，因此在
128K 窗口上等于 14%、在 1M 窗口上等于 1.8%。

**根因 B —— 手动钉死的窗口值原样透传，把所有预算线一并废掉。**
`backend/model_catalog/context.py::effective_window()` 的手动分支是
`min([fixed, *known])`：catalog 没有 `native/service` 限额时（自建网关的
常见情形——本机 19 条内置 catalog 记录全无限额、`model_catalog_bindings`
0 行），`fixed` 原样返回。而用户设置里的 `maxContext = 128000000`
（= 128M，前端自定义输入上限只有 10M）导致解析出的窗口是 **128,000,000**：

- 历史截断预算 = 窗口 − reserve ≈ 1.28 亿 → 截断路径永不触发；
- run_loop 机械压缩预算 = `resolve_run_budget(128M, …)` ≈ 1.28 亿 → 机械路径
  也永不触发；
- 于是**唯一还在生效的压缩就是那条固定 18K 的 LLM 摘要**——正是用户看到的
  「14% 就压缩」。

两个根因叠加：窗口不可信 → 阈值不敢按窗口派生；阈值又写死 18K → 与窗口
彻底脱钩。

### 1.3 目标

1. 压缩阈值**按模型真实窗口派生**，128K 窗口下从 18K 提升到 ~80K（~62%），
   1M 窗口下同比例放大；
2. 窗口解析**不再接受脏数据**，避免任何预算线被天文数字废掉；
3. 保留全部显式覆盖入口（env / settings），用户随时可手动钉阈值；
4. 无窗口信息时保持旧口径（18K），不破坏手工 `/compact` 端点与既有测试。

## 2. 涉及文件与模块

| 文件 | 改动 | 基线行数约束 |
| --- | --- | --- |
| `backend/chat/context_budget_model.py` | 新增 `derive_compact_threshold()`（窗口派生阈值唯一口径） | 未入棘轮，≤ 800 |
| `backend/chat/compaction.py` | `default_compact_threshold()` 增加窗口入参 + 窗口派生分支；小窗口回退夹取到窗口 | 973 → 974（split 975 = 基线，**零余量**） |
| `backend/api/chat_session_lifecycle.py` | `_maybe_auto_compact_session()` 接收窗口/工具开销并透传；`max_tokens` 缺省按 `LLMConfig` 默认 4096 预留 | 未入棘轮，≤ 800 |
| `backend/api/legacy_routes.py` | 窗口解析上移到压缩钩子之前；把窗口与工具开销喂给钩子；记忆预算复用已解析窗口 | 3372 → 3374（split 3375 = 基线，**零余量**） |
| `backend/chat/token_estimator.py` | 新增 `estimate_agent_tools_tokens()`（工具 schema 估算 fail-open） | 未入棘轮，≤ 800 |
| `backend/model_catalog/context.py` | 手动分支剔除脏数据；新增 `sanitize_manual_window()` | 未入棘轮，≤ 800 |
| `backend/services/context_window.py` | catalog 解析失败时的回退分支同样剔除脏数据 | 未入棘轮，≤ 800 |
| `backend/tests/unit/chat/test_context_budget_model.py` 等 | 单测（AAA + 描述性命名） | — |

**明确不做**：不改 `MODEL_CONTEXT_WINDOWS` 静态表（未知模型仍走 128K 保守
默认，见 §3.4）；不改前端 UI；不做窗口比例（ratio）式阈值——比例式阈值无法
容纳工具 schema 与输出预留这两块刚性开销。

## 3. 技术方案

### 3.1 阈值优先级（三态，显式覆盖最高）

```
显式 env SAGE_COMPACT_THRESHOLD / settings compact_threshold_tokens   ← 最高
      ↓ 未配置
窗口派生阈值 = 窗口 − 输出预留 − 缓冲 − 工具 schema 开销
      ↓ 窗口未知 / 派生不出正数
旧口径 18,000（= max(6000×3, 18000)）
```

### 3.2 窗口派生公式（与机械压缩预算同源）

新增 `context_budget_model.derive_compact_threshold()`：

```
derive_run_budget(window, max_output) = window − min(max_output, 21k) − 13k
derive_compact_threshold = derive_run_budget − tools_tokens
```

与 run_loop 迭代边界的机械压缩预算 `resolve_run_budget()` **同一条公式**
（后者多一层 env 覆盖）。同源的价值：两条路径的触发线永远对齐，不会出现
「窗口派生阈值算出 90K、机械路径 77K 就先动手」这种长期漂移。显式
`SAGE_RUN_CTX_BUDGET_TOKENS > 0` 时，派生阈值同样按该值减工具开销对齐；
`= 0` 表示机械压缩关闭，摘要线退回窗口派生（此时摘要是唯一压缩层）。

以本机 128K 窗口实测参数代入：

| 项 | 值 |
| --- | --- |
| 窗口 | 128,000 |
| 输出预留（max_tokens=4096） | 4,096 |
| 缓冲 `BUFFER_TOKENS` | 13,000 |
| 工具 schema 开销（实测） | ~31,000 |
| **派生阈值** | **≈ 79,904（窗口的 62%）** |

派生阈值与机械压缩预算同值，因此「保留语义的 LLM 摘要」与「直接丢弃的机械
截断」在同一水位触发；由于机械路径比较的是 `system + history` 而摘要路径
比较的是 `history`，实际效果是**摘要先触发、机械路径在其后约一个 system
prompt 宽度（~3K tokens）的窄带内兜底**，顺序符合设计意图。

请求 `llm_config` 未携带 `max_tokens` 时，run_loop 会用 `LLMConfig` 默认
`max_tokens=4096` 构造客户端；压缩钩子因此同样按 4096 预留，否则摘要线会比
机械线高 4096 token，机械截断反而先行（评审 HIGH，已修）。

### 3.3 摘要请求体量不受阈值抬升影响

`sample_messages_for_summary()` 把待摘要 transcript 采样到
`DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS = 160_000` 字符（≈ 45K tokens，三段
采样），因此**阈值从 18K 抬到 80K 不会让摘要请求变大**（仍是 ~45K tokens，
远小于 128K 窗口）。摘要质量随覆盖跨度下降是本机制的固有代价（机械截断
的代价更高：直接丢弃）。

### 3.4 窗口脏数据剔除

新增 `model_catalog.context.sanitize_manual_window(value, model_id)`：

- `value` 缺失/非正 → `None`；
- `value > MAX_PLAUSIBLE_CONTEXT_WINDOW`（10,000,000，与前端
  `CONTEXT_MAX_TOKENS` 对齐）→ 视为脏数据，回落
  `model_context_window(model_id)`：静态表已知模型取表值（如
  `deepseek-chat` → 64K），未知模型取 `DEFAULT_UNKNOWN_CONTEXT_WINDOW`
  （128K）；
- 其余 → 原样保留。

`effective_window()` 手动分支改为：

```python
known = [v for v in (limits.native, limits.service) if v is not None]
if automatic:
    return min(known) if known else model_context_window(model_id)
if known:
    return min([fixed, *known])       # catalog 限额仍然封顶（既有语义不变）
return int(sanitize_manual_window(fixed, model_id) or fixed)
```

**为什么不按静态表封顶「合理但偏大」的钉值**：静态表是**估算**，可能过期
（如 `deepseek-chat` 表内 64K，而厂商现网为 128K）。用过期估算去缩小用户
显式配置，会让压缩提前触发——正是本次要修的问题。只剔除「远超任何真实
窗口」的脏数据，其余尊重用户显式配置。

### 3.5 接线（legacy_routes 的行数约束怎么解）

`legacy_routes.py` 只剩 3 行增长额度，因此：

1. 把 `effective_window` 解析块（21 行）**整体上移**到压缩钩子之前——位置
   安全：`llm_config` 在 868 行之后不再被重新赋值，`data.model /
   data.max_context / data.endpoint_id / data.auto_context` 全程不被改写；
2. 记忆预算处重复的 `_resolve_effective_window(...)` 调用（6 行）改为复用
   已解析的 `effective_window`（−5 行）；
3. 压缩钩子调用追加 `context_window=` / `tools_tokens=`（+2 行）；
4. `tools_tokens` 由新增的 `estimate_agent_tools_tokens(agent)` 得到（+1 行）——
   `agent` 在 848 行已创建；helper 放在未入棘轮的 `token_estimator.py`，
   内部 try/except 降级为 0（评审 MEDIUM：工具枚举异常不得阻塞聊天主链）。

净变化 +2 行（3372 → 3374，split 3375 恰为基线），满足棘轮但零余量。

## 4. 实施步骤

- [x] 步骤 1：诊断与复现（回放真实会话，确认 18,231 tokens / 14.2% 触发点）
- [x] 步骤 2：核对两条压缩路径与预算线，确认根因 A（阈值写死）与根因 B
      （窗口脏数据废掉预算线）
- [x] 步骤 3：核对摘要请求体量上限，确认抬升阈值不会撑爆摘要请求
- [x] 步骤 4：`context_budget_model.derive_compact_threshold()` + 导出
- [x] 步骤 5：`compaction.default_compact_threshold()` 接入窗口派生
      （+1 行，split 975 = 基线；显式覆盖优先级不变）
- [x] 步骤 6：`chat_session_lifecycle._maybe_auto_compact_session()` 透传窗口
      与工具开销
- [x] 步骤 7：`legacy_routes` 窗口解析上移 + 钩子接线（+2 行，split 3375 = 基线）
- [x] 步骤 8：`model_catalog.context.sanitize_manual_window()` +
      `effective_window` 手动分支剔除脏数据
- [x] 步骤 9：`services/context_window.py` 回退分支同样剔除脏数据
- [x] 步骤 10：单测（窗口派生 / 覆盖优先级 / 旧口径回退与窗口夹取 / 派生 ≤ 0 /
      脏数据剔除 / 合理钉值保留 / 工具估算 fail-open）— 87 passed
- [x] 步骤 11：`scripts/lint.sh` + `lint-imports` + `scripts/architecture-check.mjs`
      全绿；评审修复落地（max_tokens 缺省按 4096 预留、run env 对齐、
      工具估算 fail-open、小窗口回退夹取、静态表测试改用 deepseek-chat）
- [x] 步骤 12：commit → PR → CI 绿 → merge（main PR #3583，`67163d7b4`）
- [x] 步骤 13：cherry-pick 同步 `release/win7`（PR #3587，`ca1702018`；py3.8 适配 + 棘轮基线 3393 → 3395）

## 5. 风险评估与依赖

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 阈值抬升后单次摘要覆盖跨度变大，摘要质量下降 | 中 | 摘要请求体量已被 160K 字符采样封顶；保留区 token 随阈值自适应（`min(阈值/5, 20k)` → 79,904 时保留 15,980） |
| 未知模型仍按 128K 估算 | 低 | 沿用项目既有保守默认；可用 `SAGE_UNKNOWN_CONTEXT_WINDOW` 覆盖；已写进文档 |
| 合理但偏大的钉值不被静态表封顶 | 低 | 刻意取舍：静态表可能过期，缩小用户显式配置会加速压缩（本次要修的问题）；脏数据已单独剔除 |
| `legacy_routes` 窗口解析上移改变执行顺序 | 中 | 已核对：`llm_config` 之后不再重新赋值、请求字段不被改写；`llm_config["context_window"]` 本来就在 run_loop 之前注入，语义不变 |
| 手工 `/compact` 端点行为变化 | 低 | 该端点走 `should_compact(messages)` 不传阈值 → 无窗口 → 保持 18K 旧口径，不受影响 |
| 架构棘轮（compaction.py 974 / legacy_routes 3374，split 恰为基线） | 中 | 新逻辑全部落在未入棘轮的模块（`context_budget_model` / `token_estimator` / `model_catalog/context` / `services/context_window`）；调用点只做最小改动 |
| win7 分支 Python 3.8 | 中 | 新代码只用 `Optional[int]` / `Tuple` 等旧式注解；`dict[str, int]` 形式的注解文件已带 `from __future__ import annotations` |
| 双分支同步 | 中 | 按项目规约 cherry-pick 到 `release/win7`，win7 编号独立序列 |

### 依赖

- 无新增第三方依赖；
- 复用既有 `ContextBudget` 单一事实源（`backend/chat/context_budget_model.py`）、
  `estimate_tools_tokens`（`backend/chat/token_estimator.py`）、
  `model_context_window`（`backend/model_catalog/context.py`）。

## 6. 验收标准

1. `default_compact_threshold(context_window=128_000, max_output_tokens=4096,
   tools_tokens=31_000)` ≈ 79,904（≈窗口 62%）；
2. 显式 env / settings 覆盖时仍然优先返回覆盖值；
3. 无窗口时回退 18,000；窗口已知但派生 ≤ 0 时回退 `min(18,000, 窗口)`；
4. `effective_window(ContextLimits(), False, 128_000_000, model_id="deepseek-chat")`
   == 64,000（脏数据回落静态表真实窗口），
   `effective_window(ContextLimits(), False, 128_000_000, model_id="unknown-model")`
   == 128,000（未知模型回落保守默认），而
   `effective_window(ContextLimits(), False, 1_000_000, model_id="unknown-model")`
   == 1,000,000（合理钉值保留）；
5. 既有 `test_model_catalog_context.py` 全绿（手动分支语义未回归）；
6. `scripts/lint.sh` 与 `scripts/architecture-check.mjs` 全绿。
