# 185 · 上下文管理优化（v1–v7 · 对标 DSH / ZCode / hermes-agent）

> 2026-11-30 ~ 2026-12-04 · main PR #3405 / #3418 / #3444 / #3454 / #3457 / #3460 / #3474 · win7 PR #3455 / #3458 / #3461 / #3476
> v6: PR #3467 / #3468 · v7 P0: main PR #3492 · win7 分支 `feat/context-mgmt-v7-p0-win7`
> v6–P2 的完整归档见 [196 上下文管理优化 v6 → P2](./196-context-management-v6-p2.md)。
> 参考：[deepseek-harness](https://github.com/deepseek-harness)（Shadow Price Protocol / recallable compaction）、ZCode v3.14.0（microcompact + policy）、pi（增量摘要 / 文件操作追踪）、claw-codes（健康探针 / 扁平化合并防通胀）、opencode（Context Epoch 快照）、hermes-agent（compaction 管线 benchmark）

## 1. 背景

Sage 在 2026-11 之前有 5 个各自为政的压缩层散布在 `backend/core/legacy` 与 `backend/application/services`，触发条件各异、token 估算粗糙、截断会拆散 `tool_call ↔ tool` 配对、未知模型回退 4096 浪费 128K+ 窗口。四轮优化把它们收敛成一条 5 层渐进压缩管线。

### 1.1 四轮演进总览

| 轮 | 主题 | 交付 |
|---|---|---|
| v1 | 统一编排 + 估算精度 + 安全截断 | M1–M8（#3405） |
| v2 | 大结果可取回 + KV cache 复用 + 跨会话检索 + 溢出恢复 + per-model 策略 | Spill / Cache-reusing summarization / MicroCompact 配置化 / 跨会话检索 / 溢出恢复 / Per-model policy（#3418 + #3444 v2） |
| v3 | 对标 DSH / ZCode 的 P0（4 项）+ P1（4 项） | #3454（P0）+ #3457/#3460（P1） |
| v4 | 对标 DSH / ZCode 的 H1（估算自校准）+ H3（熔断）+ H4（7 节摘要）+ M3（续接定向） | 见 §7 |
| v5 | 对标 pi/claw-codes/ZCode 的 M1（增量摘要）+ M2（防通胀）+ M3（Rapid Refill 防护）+ M4（健康验证）+ M5（文件操作追踪）+ 800 行棘轮拆分 | 见 §12 |

## 2. 5 层压缩管线

`backend/chat/context_pipeline.py` 的 `ContextPipeline`：

| 层 | 名称 | LLM 调用 | 实现位置 |
|---|---|---|---|
| 0 | `inject_budget` | 无 | `backend/chat/context_budget.py` |
| 1 | `microcompact` | 无 | `backend/core/legacy/context_microcompact.py` |
| 1.5 | `first_aid` | 无 | `backend/core/legacy/context_first_aid.py` |
| 2 | `sliding_window` | 无 | `context_pipeline.py` 内联 |
| 3 | `llm_compact` | 有 | `backend/chat/compaction.py` |

每层结束后重算 pressure，低于 `threshold_ratio` 即停。Layer 1 / 1.5 保留在 `core/legacy`（v1 原计划「逻辑迁移后删除」未完全落地），`ContextPipeline` 通过**函数内 import** 委托调用——见 `context_pipeline.py:255` 与 `:266`。

### 2.1 每层职责

- **inject_budget**：按优先级截断 system prompt 内各注入块（记忆 / 项目上下文 / 环境快照）。零 LLM 调用。
- **microcompact**：清除白名单工具（`read_file` / `view` / `run_shell` 等）的旧结果到哨兵串 `[旧工具结果已清除]`。零 LLM 调用。
- **first_aid**：overflow（400/413）时的就地机械压缩。零 LLM 调用。
- **sliding_window**：保留最近 N 条，超长截断内容到 800 字符。零 LLM 调用。
- **llm_compact**：LLM 摘要，失败降级到 sliding_window（见 §3.8）。

## 3. v1：统一编排与精度（M1–M8）

### 3.1 M1 · `ContextPipeline` 统一编排

替代此前分散在各服务层的压缩调用，统一入口 `prepare(messages, ...)` / `prepare_async(messages, llm_client=...)`。

核心参数：`context_window` / `threshold_ratio=0.8` / `retain_ratio=0.16`。

### 3.2 M2 · Tool-Pairing 安全截断

`backend/chat/tool_pairing.py`：

- `PairingBalance` —— 跟踪 `tool_calls` 未配对数量（`pending`）。
- `find_balanced_cut(messages, min_keep_from) -> int` —— 从保留边界向前找到 `pending == 0` 的切割点。

接入点：`truncate_history` 截断后 / `sliding_window` 保留窗口起点 / `llm_compact` 保留消息起点。**附带修复**：`db_rows_to_history` 不再跳过带 `tool_calls` 的 assistant 行。

### 3.3 M3 · Token 估算精度

`backend/chat/token_estimator.py`：

- `estimate_tokens(text, *, precise=False)` —— 默认用校准启发式（中文 0.7 tok/字、英文 3.5 字符/tok，误差 ±10%）；`precise=True` 用 tiktoken `cl100k_base`（±2%）。
- `estimate_messages_tokens(messages, precise, include_reasoning)` —— 全系统唯一消息级估算入口。
- **tiktoken 可选**：不在 `requirements.txt` 中；未安装时 graceful fallback 到启发式，不抛错。

### 3.4 M4 · Shadow Price Protocol（已退役）

原设计在 `backend/chat/surface_tracker.py` 实现 O(1) 表面 token 增量跟踪
（压缩时 claim、替换时消费）。该模块从未接入 `run_loop`，且零测试覆盖；
2026-12-06 P0 收口已删除（见 §8）。事件溯源式 surface shadowing 若在 v8
引入，将按 deepseek-harness 的协议重新设计，不复用此实现。

### 3.5 M5 · 动态记忆预算

`backend/chat/memory_budget.py`：

- `compute_memory_budget(context_window, system_prompt_tokens, history_tokens) -> int` —— 剩余空间的 60% × 40%（给输出留空间），下限 500 tokens。
- `allocate_memory_items(budget_tokens, candidates)` —— 按 importance 排序填充直到超预算。

### 3.6 M6 · KV Cache 复用压缩调用

`backend/chat/compaction.py`：摘要 prompt 先重放对话前缀再追加压缩指令，使 provider 复用已编码的 KV，避免重编码整个对话。长对话压缩调用延迟降低 30–50%。

### 3.7 M7 · 未知模型窗口探测

`backend/model_catalog/context.py`：维护一张未知模型窗口映射表（定期从 provider 文档更新），替代硬编码 4096。128K+ 模型不再被浪费。

### 3.8 M8 · 压缩失败降级

`backend/chat/compaction.py`：

- `compact_with_fallback(messages, llm_client, retain_count)` —— 先尝试 LLM 摘要，失败时降级到 `mechanical_compact`（零 LLM 调用，直接丢弃最旧消息）。
- `mechanical_compact(messages, retain_count)` —— 保留最近 `retain_count` 条，最旧消息替换为 `[上下文已机械截断，前序对话已省略]`。

## 4. v2：可取回 / 跨会话 / 溢出恢复（#3418 + #3444）

### 4.1 Spill 系统（大结果溢出）

`backend/chat/spill.py`：

- 触发条件：工具结果超过 `cap_tool_result_for_context` 的 cap（默认 51,200
  字符（50 KiB，2026-12-28 P3 自 102,400 下调）；`SAGE_TOOL_RESULT_CAP_CHARS` 可覆盖；2026-12-06 起为唯一阈值来源）。
- 完整内容写入 `~/.sage/spills/`（会话作用域），模型侧只看到 head + tail 预览 + `spill://<id>` 定位符。
- `backend/tools/read_spill_tool.py` 提供 `read_spill(locator, offset, limit)` 工具供模型按需取回，分页读取。
- 跳过条件：`read_file` / `read_spill` 工具结果不触发（避免 read-spill-read 循环）。

### 4.2 Cache-Reusing Summarization

`backend/chat/compaction.py`：

- `_COMPACTION_SYSTEM_PREFIX` 作为稳定前缀，每条消息截断到 800 字符后重放，再追加 `COMPACTION_INSTRUCTION_ZH`。
- `branch_summarizer.py` 同理改造。

### 4.3 MicroCompact 配置化（已收敛）

原 `backend/chat/prune_config.py`（工具类型 → `PruneConfig` 配置表）与
`backend/application/services/context_compactor.py` 从未进入生产路径，且与
`context_microcompact` 形成两套裁剪策略漂移风险。2026-12-06 P0 收口已删除
两个模块；工具结果裁剪统一由 `context_microcompact`（Layer 1）与
`overflow_recovery`（溢出急救）承担（见 §8）。

### 4.4 Write-Behind Event Persistence（部分落地）

`backend/data/session_event_repo.py`：

- 新增 `flush_pending_events` / `get_pending_event_count` 基础设施。
- `append_with_cursor` 仍**保持立即 INSERT**——v2 计划「工具结果事件走 buffer」的批量路径未启用（等待 SE2 评估后决定是否开启）。

### 4.5 跨会话记忆检索（v2 轮）

- `backend/memory/summary.py` —— 新增 `search_summaries(db, query, project_key=None, limit=5)` 对 `session_summaries.content` 做 LIKE 搜索。
- `backend/tools/session_search_tool.py` —— 新增 `include_summaries: bool = True` 入参，启用时结果前插入摘要级匹配。
- `backend/tools/session_read_tool.py` —— 新增 `session_read` 工具，分页读取指定会话的消息原文。

### 4.6 溢出恢复

`backend/chat/overflow_recovery.py`：

- 触发：`LLMError.type == CONTEXT_OVERFLOW`。
- 策略：`compact_for_overflow(messages)` 激进剪枝（工具结果 head 256 + tail 128 chars，从最旧消息开始逐条 shadow，直到压力降至 0.6 × window；保留最近 10% 原文，比正常压缩的 16% 更少）→ 重试原请求 → 仍失败则降级到 `mechanical_compact()` 再试一次 → 最终失败返回用户可读错误。
- 集成点：`backend/api/routes/chat.py` 外层捕获 `CONTEXT_OVERFLOW`。

### 4.7 Per-model 压缩策略

`backend/model_catalog/context.py` 新增 `MODEL_COMPACT_POLICIES` 表：

| 模型 | `threshold_ratio` | `retain_ratio` |
|---|---|---|
| `gpt-4o-mini`（小窗口） | 0.75 | 0.12 |
| `claude-sonnet-4-*` / `gpt-4o` | 0.82 | 0.18 |
| `_default` | 0.80 | 0.16 |

`ContextPipeline.__init__` 接受 `policy: Optional[CompactPolicy]` 覆盖默认。`chat_service.py` 在创建 pipeline 时查表传入；env / 用户设置仍最高优先。

## 5. v3 · P0（#3454）—— 对标 DSH / ZCode

### 5.1 P0-1 · Token 估算计入 reasoning blocks

`backend/chat/token_estimator.py`：

- 新增 `_extract_reasoning(msg) -> str`：Claude `msg.content` 中 `type ∈ {thinking, reasoning}` 块 + OpenAI `msg.reasoning` 字段。
- `estimate_messages_tokens(messages, include_reasoning=True)` —— reasoning 块独立估算，与 content 分离。

### 5.2 P0-2 · Provider usage 驱动压缩决策

`backend/chat/context_pipeline.py`：

- `_resolve_token_count(estimated, provider_usage) -> (token_count, source)` —— 偏差 > 15% 时采用 provider 值（`prompt_tokens`），否则保持估算。
- `prepare` / `prepare_async` 接受 `provider_usage: Optional[Dict[str, Any]]`。
- `backend/chat/token_meter.py` 对应接受 provider override。

### 5.3 P0-3 · MicroCompact 时间触发

`backend/core/legacy/context_microcompact.py`：

- `MICROCOMPACT_IDLE_THRESHOLD_MINUTES = 60`。
- `_resolve_trigger(*, pressure, last_completed_at_ms, now_ms) -> Optional[str]` —— 时间触发优先于 token pressure。
- `micro_compact(messages, *, last_completed_at_ms=None, now_ms=None, ...)` 新参数。

### 5.4 P0-4 · MicroCompact 媒体保护

`backend/core/legacy/context_microcompact.py`：

- `_has_media_content(content) -> bool` —— 检测 `image` / `video` / `file` 媒体块。
- `_clearable_indexes` 中过滤受保护内容，避免清除。

## 6. v3 · P1（#3457/#3460）—— 对照 ZCode

### 6.1 P1-1 · 错误结果保护

`backend/core/legacy/context_microcompact.py`：

- `_is_error_result(msg) -> bool` —— 检测 `msg.is_error` 字段与 content 前缀（`Error:` / `错误:`）。
- `micro_compact(messages, *, clear_error_results=False)` 默认保留错误结果。

### 6.2 P1-2 · 组语义（per assistant `tool_calls` block）

`backend/core/legacy/context_microcompact.py`：

- `KEEP_RECENT_TOOL_GROUPS = 5` —— 保留最近 5 **组**工具结果（替代「5 条」）。
- `_tool_result_groups(messages) -> List[List[int]]` —— 按 assistant `tool_calls` 块分组。
- 同一 `assistant` 发出的多个并行工具调用算一组，整组同生共死；孤立 `tool` 消息退化为单条一组。
- 测试：`test_parallel_tool_results_in_one_block_are_protected_together` 等 4 用例。

### 6.3 P1-3 · 摘要 < 被替换验证

`backend/chat/compaction.py`：

- `_validate_summary_smaller(summary_text, shadowed_messages)` —— 摘要 token 数必须**严格小于**被替换消息；否则抛 `CompactionError`，走 M8 降级，不阻塞对话。
- 接入：`compact_messages` 与 `compact_messages_with_prefix` 在 LLM 返回摘要后立刻校验。
- 动机：旧实现摘要反而更大时仍返回 `removed_count=0`，调用方无条件持久化导致消息重复。

### 6.4 P1-4 · Cache 断点显式标记

`backend/adapters/out/llm/anthropic_provider.py`：

- `_build_system_prompt(system_parts, *, enable_cache=True) -> Union[str, List[Dict]]` —— 第 1 段（稳定前缀）挂 `cache_control: {"type": "ephemeral"}`，易变段（附件 / 记忆 / 环境快照）不挂。
- `_supports_prompt_cache(model) -> bool` —— Claude 2 / Claude 3 旧模型（`claude-2` / `claude-3-opus` / `claude-3-sonnet` / `claude-3-haiku`）不支持缓存；品牌化别名 `claude-sonnet-4-*` / `claude-3-5-*` 不命中，缓存保持开启。
- `_build_body` 重写：收集**全部** system 消息（旧实现只保留最后一条，会把基础系统提示词整段丢掉 —— latent bug，本次顺带修复）。
- 设置项 `cache_system_prompt` 可显式覆盖模型判定（`True` / `False` / `None` 自动）。

## 7. v4 · H1 / H3 / H4 / M3 —— 对标 DSH / ZCode

### 7.1 H1 · TokenMeter 锚定校准（`RunningEstimator`）

`backend/chat/token_meter.py`：

- `RunningEstimator(alpha=0.2)` —— 跨请求 EMA 校准器。每次 provider 返回实际 `prompt_tokens` 时更新偏差比：
  `ratio = provider_tokens / estimated`；`_correction_ratio = 0.8 * _ratio + 0.2 * ratio`。
- `corrected_estimate(raw)` —— 返回乘以校准比后的估算值。
- 锚定护栏：`estimated <= 0` / `provider_tokens <= 0` 忽略；偏差比超出 `[0.5, 2.0]` 视为异常值忽略（防止 provider 侧抖动把校准带飞）。
- `session_estimator` —— 模块级单例。

`backend/chat/context_pipeline.py` 的 `prepare()`：拿到 `provider_usage["prompt_tokens"]` 后先 `session_estimator.anchor(estimated, provider_tokens)`，再用 `corrected_estimate()` 修正初始估算，再交给 `_resolve_token_count()` 做 provider/估算二选一。

与 §5.2 的关系：`_resolve_token_count` 是**单次**偏差判断（偏差 > 15% 用 provider 值），`RunningEstimator` 是**跨请求**持续校准（EMA 平滑），两者互补。

### 7.2 H3 · 压缩熔断器（`CompactionCircuitBreaker`）

`backend/chat/compaction.py`：

- `CompactionCircuitBreaker` —— `MAX_FAILURES = 3`，`record_failure()` / `record_success()` / `is_open()` / `reset()`。
- `circuit_breaker` —— 模块级单例（per-process）。
- 接入 `compact_messages` 与 `compact_messages_with_prefix`：入口处 `is_open()` 为真则抛 `CompactionError("circuit_breaker_open: ...")`，**不发起 LLM 调用**；LLM 异常 / 空摘要 / P1-3 校验失败均记一次失败；成功则清零。
- 动机：provider 故障时压缩会反复重试并每次都消耗 LLM 预算，熔断后由调用方降级到 §3.8 的 `mechanical_compact`。

### 7.3 H4 · 7 节结构化摘要

摘要 prompt 从 4 节扩到 7 节（`_COMPACTION_SYSTEM_PREFIX` 与 `COMPACTION_INSTRUCTION_ZH` 同步更新）：

| 小节 | 内容 |
|---|---|
| `## 目标` | 用户想达成的总体目标 |
| `## 决策` | 已确定的方案与取舍 |
| `## 涉及文件与代码` | 修改/创建的文件路径、关键函数名、重要代码片段（**新增**） |
| `## 错误与修复` | 遇到的问题及已采用的解决方案（**新增**，避免重复踩坑） |
| `## 关键事实` | 后续必须记住的数据、路径、名称、约束 |
| `## 待办事项` | 尚未完成、需继续跟进的事项 |
| `## 当前状态与下一步` | 当前进度、下一步具体操作（**新增**） |

字数上限 400 → 600（7 节需要更多空间）。§6.3 的 P1-3 校验（摘要必须小于被替换内容）保持不变——7 节摘要若反而更大照样拒绝。

### 7.4 M3 · 压缩后续接定向提示

`continuation_message(digest)` 从单行前缀改为三段式：

```
[上下文已压缩] 此前对话摘要如下。请基于摘要继续工作，不要重复已完成的任务。

{digest}

当前任务请参见上方摘要的「当前状态与下一步」节。
```

前缀显式禁止"重复已完成的任务"，末尾指向 §7.3 的「当前状态与下一步」节——压缩后 LLM 的两个典型失败模式是重复劳动与不知从何继续。

## 8. P0 收口与技术债清零（2026-12-06）

| 项 | 状态 |
|---|---|
| `SpillStore` | ✅ 已接入 `cap_result_for_context`（v7 P0）；2026-12-06 删除未接线的 `should_spill`/8000 阈值，cap 阈值收敛为唯一默认 51,200（50 KiB，2026-12-28 自 102,400 下调；`SAGE_TOOL_RESULT_CAP_CHARS` 可覆盖） |
| Memory budget 传参 | ✅ `legacy_routes.py` 已传参（原文"未传参"已过时） |
| 未知模型窗口 | ✅ 回退由 4096 改为 128K（`SAGE_UNKNOWN_CONTEXT_WINDOW` 可覆盖），避免大窗口模型被过早压缩 |
| EMA 估算校准 | ✅ 按 `provider:model` 隔离（`estimator_for` 注册表），消除小窗口模型对大窗口模型的污染 |
| 压缩遥测出口 | ✅ `/usage/session/{id}` 返回 `compaction_stats`（v34 全字段）；ContextMeter 弹层展示压缩历史与缓存破坏归因 |
| `SurfaceTracker` | 🗑 已删除（零生产引用、零测试；事件溯源 surface shadowing 在 v8 方向重新评估） |
| `ContextCompactor` + `prune_config` | 🗑 已删除（生产零引用；工具结果裁剪统一由 microcompact / overflow_recovery 承担） |

### 8.1 六边形 `ChatService` 路径边界

默认 `API_MODE=legacy`。六边形 `ChatService` 目前只做注入预算（inject_budget），
不具备 5 层压缩、自动压缩、Spill 与压缩遥测。若未来把默认模式切到 hex，需先
补齐能力或显式降级，避免上下文管理回退。

### 8.2 P1 批次：defer-to-real-usage + 最终准入（2026-12-06）

`SageAgent._compact_if_over_budget` 两处增强：

- **P1-9（延后判定）**：没有任何 provider 证据（usage 锚点/上一轮实报）且仅软超限
  （估算 ≤ min(预算 × 1.25, window - max_tokens)）时，本迭代不压缩，先让一轮真实
  请求去证明上下文是否真的放不下；硬超限仍立即压缩。物理窗口封顶避免 1.25× 预算
  在大窗口模型上越过可用输入空间。避免估算误差触发无谓的机械压缩（破坏 prompt cache）。
- **P1-8-lite（最终准入）**：机械层（microcompact/first_aid）后仍超预算 5% 以上时，
  调用 `compact_for_overflow` 做激进工具剪枝 + 最旧消息 shadow；机械层 + 准入的最终
  结果合并为**一条** `compaction_events`（kind=mechanical，trigger=turn_threshold，
  layer_savings 含 `final_admission`）；仍压不下才计入熔断失败。该级会删消息、打破
  迭代边界"保结构"契约，可用 `SAGE_COMPACT_FINAL_ADMISSION=0` 关闭（默认开）。

### 8.3 P1-12：read_file 重复读取去重（2026-12-06）

`ReadFileTool` 在同一 run 内对同 path/offset/limit 且文件未变
（mtime_ns + size + ino）的重复读取返回短 stub（保留原 total_lines/version），
文件被修改时 stat 变化自然失效；仅未截断的普通文件参与，压缩包条目与虚拟引用
路径除外。任意压缩生效后与每个 run 起点，agent 调用 `reset_read_dedup()`
清空状态——避免摘要丢弃原文后模型误以为内容仍在上下文。`SAGE_READ_DEDUP=0`
可关闭（默认开）。

### 8.4 P1-13：记忆分层预算（2026-12-06）

`MemoryManager.get_context_with_hits` 在给出 `memory_budget_tokens` 时按五层
预算渲染（profile 20% / working 35% / summary 15% / episodic 15% / semantic
15%），逐层扣减；超预算保留前缀并追加 `…[记忆已按预算截断]` 标记，某层耗尽
不影响其他层额度；`cap_hit` 提示按实际注入条数统计。分层预算只计**正文**——
分节标题、信任前缀与裁剪提示属固定开销（数量级很小，不占层额度）。无预算
调用保持旧口径（每类 3 条 / 100 字符预览）。纯逻辑在
`backend/chat/memory_layers.py`（`layer_token_budgets` / `fit_text_to_tokens` /
`MemoryLayerBudget`）。

### 8.5 P1-7：前缀字节稳定化 + 技能目录冻结窗口（2026-12-07）

对标 minimax `skill-catalog-window` / ZCode 增量公告。覆盖 legacy
`/api/v1/chat/stream` 装配路径；六边形 `ChatService` 路径不在本批范围
（同 §8.1 边界声明）。

**问题**：Anthropic 系缓存顺序是 tools → system → messages，头部 system
的任何字节变化都会让整段缓存失效。sage 头部 system 里混着三类每轮都在变的
内容——语义检索注入的 `project_materials`（用当前用户消息做匹配）、
`project_constraints`（`active_files` 来自用户消息）、`<available-skills>`
技能清单（注册表变化时重建）。

**三块改动**：

| 改动 | 位置 | 语义 |
|---|---|---|
| 技能清单冻结窗口 | `backend/chat/skill_catalog_window.py` | 窗口 = 会话首轮 → 下一次 LLM 压缩（`CompactionEventKind.SUMMARY`）。窗口内清单**逐字节冻结**；注册表变化以 `<skill-availability-update>` 公告追加到尾部易变区 |
| 窗口结束钩子 | `backend/chat/compaction_events.py` | 挂在 `safe_record_compaction_event`（压缩事件的**统一记录入口**）上：生产路径 `backend/api/chat_session_lifecycle.py` 与 pipeline 路径都经它，挂调用点会漏掉一条 |
| 块迁移 | `backend/api/legacy_routes.py` | `project_materials` / `project_constraints` / 计划模式事实账本从头部迁到 `dynamic_context_parts` → `trailing_system`；头部只留跨轮稳定的项目元数据与阶段里程碑 |
| 公告来源登记 | `backend/chat/context_sources.py` | 公告单列为 `skill_notice` 来源（不进 `TRIM_ORDER` → 不被预算截断；ContextMeter 单列显示） |
| 前缀指纹与归因 | `backend/chat/prefix_stability.py` + `prompt_cache_attribution.py` | 逐会话记录（头部 system + 工具 schema）指纹；变化记为 `prefix_drift`，进入缓存破坏归因（顺序：compaction → ttl_expired → history_rewrite → **prefix_drift** → unknown） |

要点：

- **公告落尾部而非用户消息**：sage 的用户消息落库的是 `data.message` 原文，
  改写请求里的 user content 会让公告不进历史（下一轮即丢），改写落库内容又
  会把公告显示到用户自己的气泡里。尾部易变区每轮重新生成，只要偏差还在就
  每轮都带（模型 stateless，每轮 prompt 需自足）。
- **公告按数据引用**：技能名/描述一律反引号包裹并显式声明"是数据不是指令"，
  描述中的 `<` `>` `&` 反引号转义、控制字符剥离，防止技能作者文本闭合真实
  标签或伪造 `system-reminder`；公告硬上限 1200 字符，超限先裁单个技能名/
  描述（80/160 字符），再逐条削减（递减循环 + 保底骨架，长度对逐段上限不
  单调，故不用二分），条目被削减时表头改为"除下方已标注省略的偏差外，
  未提及的…"并如实标注"其余偏差已省略"。
- **公告不含 `<available-skills>` 字面量**：公告与清单块共用 `SOURCE_MARKERS`
  的标记解析，字面量会让整条公告被当成"技能清单块"按预算优先级截断
  （截到一半还会丢掉闭合标签）。改用独立来源 `skill_notice` 登记。
- **单条作者文本有上限**：技能名 80 字符、描述 160 字符，超出加省略号 ——
  否则一条超长文本就能吃掉整个公告预算，其余偏差全丢。
- **读失败 ≠ 注册表为空**：`live_entries` 返回 `None` 表示注册表不可读。
  窗口内清单本就与注册表无关，故读失败时**沿用既有冻结清单**（头部字节
  不变），只抑制偏差公告；仅当作用域变化且读不到注册表时才丢弃窗口
  （防跨作用域泄漏技能名）。无窗口且读失败 → 本轮不注入清单、不建窗口。
- **作用域隔离**：窗口身份是**专家静态声明的作用域模式集**
  （`frozenset(patterns)`），不是 `resolve_skill_allowlist` 展开后的允许集。
  通配符 `*` 按当前注册表展开 —— 注册表一变化允许集就变，拿允许集当窗口
  身份会把"注册表变了"误判成"换了专家"→ 重冻 → 头部被重写，恰好击穿
  冻结窗口的核心场景。展开后的允许集只作为过滤输入（`live_entries(allowed=…)`）。
  作用域解析失败（读技能端口抛错）→ fail-closed：`peek` 只看**同一声明**
  下的冻结清单，有则沿用（头部字节不变、不生成公告）；无则本轮不注入
  清单也不建空窗口（防跨专家泄漏技能名）。
- **只有 LLM 压缩结束窗口**：`SUMMARY` / `PREPARED` 且 `COMMITTED` 才重冻；
  `MECHANICAL`（floor 回退的机械压缩）不改变 system 形态，不结束窗口。
- **不冻结工具/MCP 声明**：工具集合必须反映真实可用性（断开 MCP 后仍声明其
  工具会让模型调用必然失败）。工具变化只做漂移检测与归因，不冻结。
- **迁移不改变裁剪优先级**：`apply_context_budget` 按 `SOURCE_MARKERS` 的 key
  在头部与尾部一视同仁地截断，`project_materials` / `project_constraints`
  的截断次序不变。
- **指纹取实际下发字节**：指纹在消息装配完成后观测 `messages[0]["content"]`，
  而非装配前的 `system_content` —— 否则观测的不是真正发给模型的前缀。
  历史截断说明是**独立尾部 system 消息**（不进头部），所以长会话触发截断
  时头部仍逐字节稳定；工具 schema 里不可 JSON 序列化的对象用类型名占位
  （`json.dumps(default=str)` 会把 `repr` 里的内存地址写进指纹 → 每轮
  误报漂移）。
- **漂移按时间窗归因**：每次观测带时间戳，归因查询
  `drifted_between(prev.created_at, curr.created_at)`（左开右闭），不用
  "最近一次观测是否漂移"的全局布尔 —— 否则窗口外的历史漂移会被算成本轮
  的候选解释。
- 全部 fail-safe：窗口/指纹/偏差计算的任何异常都不阻断聊天（记 debug 日志）。

**测试**：`backend/tests/unit/chat/test_skill_catalog_window.py`、
`backend/tests/unit/chat/test_prefix_stability.py`、
`backend/tests/unit/test_prompt_cache_attribution.py`、
`backend/tests/unit/chat/test_context_sources.py`（单元）、
`backend/tests/integration/test_skill_catalog_wiring.py`（驱动真实
`/chat/stream`，验证头部逐字节冻结 / 尾部公告 / 块迁移 / 压缩后重冻 /
机械压缩不重冻 / 通配作用域不因注册表变化重冻 / 作用域失败 fail-closed /
前缀指纹不漂移与漂移检出 —— 指纹用例在两轮之间**改动注册表**，确保验证的
是"冻结"而非"注册表恰好没变"；压缩用例走 `safe_record_compaction_event`
这一生产记录入口，覆盖真实的窗口结束路径）。

### 8.6 P1-10：压缩锚点账本 + 幽灵技能防御（2026-12-08）

对标 hermes `_build_anchor_index` + `_collect_ghosted_skill_names` /
`_reinject_*`。两部分共享同一观察：LLM 摘要会把 SHA、PR 编号、错误串
这类"针尖事实"和"历史调用过哪些技能"改写丢失，而这些恰是压缩后继续
工作所必需的 —— 因此改由确定性代码在摘要之外保留。

**1. 锚点账本（`backend/chat/compaction_floor.py`）**

`<compaction-floor>` 的标识符提取从"单预算 + 首见顺序"升级为**类别化
账本**：

| 类别 | 正则要点 | 每类上限 |
|---|---|---|
| 错误 | `XxxError:` / `XxxException:` 后 ≤120 字符 | 6 |
| 编号 | `#123`–`#123456` | 12 |
| 提交 | 7–64 位十六进制段（含 SHA-256）；须同时含数字与 a–f 字母 | 8 |
| 路径 | `a/b/c` 形式路径；末段须含扩展名 | 15 |
| 链接 | `http(s)://` / `spill://` | 8 |

- 类内按 `(-count, -last_seen)` 排序（反复引用者优先，近期出现决胜），
  重复出现渲染 `(x2)`；跨类去重按类别顺序先到先得；
- **链接区间优先**：URL/spill locator 内部的片段按区间包含判断从其他
  类别剔除（单靠后处理顺序不够——路径正则会在 `spill://abc` 的 `abc`
  起点命中，lookbehind 也拦不住）；
- **精度过滤**（`_reject_anchor`）：提交类同时含数字与 a–f 字母（纯数字
  时间戳、`acceded` 这类纯字母单词都不是 SHA）；路径类末段须含 `.`
  （排除 `TCP/IP`、`either/or`、`2026/12/08` 这类斜杠短语）；链接尾部
  句读标点（`.` `,` `;` 等）在收录时剥离；
- 被每类上限或总预算（`identifier_budget_chars`）截断时追加
  `- {类别}:（另有 N 条同类锚点未列出）` —— 与 P1-7 偏差公告同理：
  不让模型把"未列出"误读为"不存在"；
- 小节标题改为 `## 关键锚点（确定性提取，逐字引用）`；LLM 成功摘要
  附录与 `floor_summary_content` 降级正文共用（同经
  `build_compaction_floor`）。

**2. 技能调用账本（`compaction_support.py` + `compaction_floor.py`）**

`extract_skill_invocations(messages)` 从被压缩段的 assistant `tool_calls`
中确定性提取 `skill` 工具调用过的技能名：去重 + 首见顺序，单名 ≤60
字符（空白折叠、超长带省略号），上限 10 条、总预算 240 字符；`arguments`
兼容 JSON 字符串与 dict，解析失败静默跳过。floor 新增小节
`## 本段历史调用过的技能（含未成功尝试；如需继续可用 skill 工具按名称
重新加载）`，位于锚点与最近回复之间 —— 模型压缩后知道"这段历史用过
这些技能"，可按名重新加载；账本被预算截断时追加
`（另有 N 个技能调用未列出）`。

**生产链路形状修复**：自动压缩（`_maybe_auto_compact_session` →
`get_active_segment`）喂入的是持久化 `session_repo.Message` 行，其
`tool_calls` 是 JSON 字符串（`json.dumps`），而内存 dict 形态才是 list。
直接迭代字符串会按字符循环、`isinstance(call, dict)` 恒假。本批新增
`_tool_calls_list` 归一化助手并接入技能账本、文件操作清单（M5，既有
缺陷一并修复）、摘要 transcript（P0-5，同上）与压缩后配对校验四处的
调用点。

**3. 幽灵技能差异化拒绝（`backend/tools/skill_tool.py`）**

`SkillTool.execute()` 的拒绝分支先尝试 `_ghost_note(skill)`：

- 读 `current_tool_context().session_id` + 作用域键
  （`frozenset(str(p) for p in self.skill_patterns)`，与 P1-7 窗口身份
  同源，非 str 模式项先归一化）→ `skill_catalog_windows().peek(...)`；
- 命中（冻结清单含该技能且键一致）→ 返回明确文案「技能 'X' 曾在本会话
  的技能清单中出现，但当前已不可用（已移除或被当前作用域禁止）。不要
  重复调用该技能；…」，与 P1-7 偏差公告语义对齐；
- 未命中 / 无窗口 / 键不一致 / 无工具上下文 → 保持原 `unknown skill`
  文案逐字不变（不泄漏技能存在性；键不一致不提示 = 不向当前专家泄漏
  其他专家的私有技能名）；
- 全路径 fail-safe：任何异常返回 None（并 `logger.debug` 留痕），绝不
  阻断拒绝路径。

**边界**：只对 legacy `/chat/stream` 路径已建的冻结窗口生效（六边形
`ChatService` 不在本批范围，同 §8.1）；不改摘要 prompt；不做 MCP
技能/MCP 工具的 ghost 化（`skill` 工具是唯一受冻结清单约束的调用面）。

**测试**：`backend/tests/unit/chat/test_compaction_floor.py`（词频排序 /
决胜 tie-break / 每类上限 + 省略标注（含紧预算下标注存活）/ 跨类去重 /
链接尾标点剥离 / 提交与路径精度过滤 / 技能账本去重限量 + 截断标注 +
坏参数与长名净化 / 降级正文含账本）、
`backend/tests/unit/chat/test_compaction_support_row_shape.py`（用真实
`Message` 行形状钉住 `tool_calls` JSON 字符串归一化：技能账本 / 文件
操作 / 摘要 transcript / 配对校验 / `SKILL_TOOL_NAME` 双处同步）、
`backend/tests/unit/test_skill_tool.py`（幽灵提示命中 / 作用域拒绝时
仍提示 / 窗口缺失保持泛化文案 / 作用域键不一致不提示 / 无上下文不提示 /
窗口注册表异常吞噬）。

### 8.7 P0 批次：缓存断点、压缩守卫、运行态携带与核算精度（2026-12-08）

第三轮 8 项目对标（hermes-agent / pi / openclaw / opencode / ZCode /
minimax-code / deepseek-harness / claw-code）的 P0 要点落地，八个互不
耦合的机制：

**1. Anthropic 消息级滚动缓存断点（`backend/adapters/out/llm/anthropic_provider.py`）**

此前仅 system 首段挂 `cache_control`，system 之后的对话历史每轮不缓存。
`_mark_message_cache_breakpoints` 从尾部向前给最近 2 条 user 角色消息
（tool 结果在 wire 上也是 user 角色）的最后一个 content block 挂断点；
system 1 + messages 2 ≤ Anthropic 的 4 断点限制。`cache_system_prompt=False`
或旧模型时完全不挂，消息文本与顺序不变。

**2. rapid-refill 守卫拦截（`backend/chat/compaction_guard.py` + `api/chat_session_lifecycle.py`）**

`CompactionGuard` 新增连续快速回填计数（距上次压缩 < 冷却期记一次，间隔
足够长清零）与 `llm_blocked_reason()`：连续 ≥3 次 → `rapid_refill`，冷却期
内 → `cooldown`。自动压缩命中时跳过 prepared/prefix/字符串摘要，直接走
零 LLM 的 `compact_floor_only`（仍收缩上下文，事件层名 `guard_floor`），
消除"压缩→大工具结果填满→再压缩"风暴；绝不"什么都不做"放行超预算请求。

**3. 压缩续接携带运行中工作清单（`backend/chat/running_work.py`）**

`render_running_work(owner)` 从 JobRegistry 读取 pending/running/stopping
作业，渲染 ≤8 条、≤800 字符的 `<running-work>` 块（label 单行化 + 80 字符
截断，超出如实标注未列条数）；任何异常返回空串。注入点统一在
`_persist_compaction`（自动 / 手动 / 预计算 splice 共用出口），并注明
"列表比摘要更新，任务完成时会另行通知"。

**4. 压缩后文件重读提示（`backend/chat/compaction_support.py`）**

`format_file_operations` 在 `<read-files>` 块后追加"文件内容在压缩前已被
摘要，可能已过期；继续编辑前请重新读取核实"（ZCode post-compaction
reminders 的简化子集；read 去重重置既有）。

**5. 视觉 token 维度化计价 + 请求图片预算（`token_estimator.py` / `core/legacy/agent.py`）**

从 data URL 头部（仅解码前 64KB base64）解析 PNG/GIF/JPEG/WebP 宽高，按
`w*h/750` 计价（下限 85、上限 4784；解析失败回退固定 1000）；兼容 OpenAI
`image_url`、`input_image` 与 Anthropic base64 `source` 三种形态。请求组装
新增 10 MiB 图片载荷预算：超限按"最新恒留"丢弃较早图片并插入省略提示，
防御网关 413。

**6. CJK 家族估算（`token_estimator.py`）**

CJK 判定从汉字基本区扩展为 CJK 符号、假名、扩展 A、基本区、谚文、兼容
表意、全角形式、扩展 B+，统一按 0.7 token/字（基本区口径不变，EMA 校准
不受影响）；ASCII 仍 3.5 字符/token。

**7. usage anchor 硬化（`token_meter.py` / `core/legacy/agent.py`）**

锚点记录 `prompt_tokens + completion_tokens + base_count + 全前缀指纹 +
model_key`；匹配改为固定 `base_count` + 整段前缀逐条指纹（不再回溯搜索），
预测下一次 prompt = prompt + completion + delta 估算（跳过 delta 首条
assistant，其 token 已计入 completion）；capture/查询传入 `provider:model`
后模型切换旧锚点天然失效，不匹配时回退全量估算。

**8. compaction floor 修正包（`compaction_floor.py` / `compaction.py` / `credential_redaction.py`）**

- `extract_previous_summary` 先剥文件操作标签、再剥 `<compaction-floor>`，
  旧 floor 不再滚进增量摘要；
- `compact_floor_only` 降级时携带上一份摘要正文（独立 `## 上次摘要` 小节，
  ≤4000 字符），多代摘要失败不再逐层丢历史 prose；
- 新增 `redact_secrets`：`sk-` / `gh*` / `github_pat_` / `AKIA` / `xox` /
  `Bearer` / api_key 赋值 / PEM 私钥 / URL 内嵌密码，应用于摘要 digest
  落库前、floor 与摘要 prompt transcript（凭证不再被逐字持久化重放）。

**测试**：`test_anthropic_provider_cache.py`（消息断点 / tool_result 标记 /
4 断点上限 / 关闭开关）、`test_compaction_guard_blocking.py`（冷却/连续
快速回填/清零/reset）、`test_running_work_note.py`（渲染/过滤/上限/异常/
落盘注入）、`test_compaction_v5.py`（重读提示）、`test_token_estimator_visual.py`
（PNG/GIF/JPEG 头解析与计价/回退）、`test_token_estimator_cjk.py`、
`test_usage_anchor.py`（前缀指纹/completion/模型键）、
`test_credential_redaction.py` 与 `test_compaction_floor.py`（剥离/携带旧
摘要/脱敏）、`test_agent_media_budget.py`（图片载荷预算）、
`integration/test_chat_auto_compaction.py`（守卫拦截端到端）。

### 8.8 P1-A 批次：压缩保真与鲁棒性（2026-12-09）

第三轮对标的 P1 保真/鲁棒性五项：

**1. 摘要质量审计 + 一次纠错重试（`backend/chat/summary_audit.py`）**

7 节（增量 4 节）完整性 + 同名小节重复 + 关键标识符（编号/提交/路径/链接，
≤10 条，来自 `compaction_floor.anchor_tokens_for_audit`）逐字覆盖。不达标时
列明问题让模型重写一次；新稿违规数严格更少才采用，异常/空稿/无改善保留
原稿——审计永不阻断压缩（fail-open）。接入字符串路径、chat 前缀路径与
prepared 后台 pass。

**2. 压缩产物 final admission（`compaction_admission.py` + lifecycle）**

每级产物须 `estimate ≤ 压缩阈值` 且小于压缩前估算；prefix → 字符串 → floor
任一不达标即降级，floor 仍不达标退回机械截断（mode=`mechanical`，事件层名
`mechanical_fallback`）；预计算 splice 同样过准入。准入线=阈值本身，不引入
新预算口径；估算异常按通过处理。

**3. 摘要采样细化（`sample_messages_for_summary`）**

中间段 50% 预算优先保留老 user 行（其余均匀采样）；超长单行按"头 60% + 尾
40%"裁剪装入（最小 80 字符），尾部诊断信息（traceback/exit code/结论）不再
因整体超预算被整条丢弃。

**4. 压缩熔断冷却阶梯（`compaction_breaker.py`）**

固定 300s → 阶梯 60s→300s→900s（反复熔断才逐档升级）；显式 `cooldown_seconds`
参数保持旧语义；新增 `classify_failure`（timeout/rate_limit/terminal/other）
写入熔断日志，供后续策略使用。

**5. prepared compaction 门控**

仅会话最近消息距现在 ≤ `SAGE_PREPARED_CACHE_TTL_SECONDS`（默认 300s）才启动
后台预计算（近似 provider 前缀缓存仍温热）；换入要求保留 tail ≤ 准入预算
40%；连续失败 2 次停用（指数退避 60→120→240→300s 封顶），一次成功压缩
（`_persist_compaction` 单出口）重置失败预算。

**测试**：`test_summary_audit` / `test_compaction_sampling` /
`test_compaction_breaker_ladder` / `test_prepared_gating` /
`test_compaction_admission`；扩展 `test_compaction_v5`/`test_compaction_m6`
（审计可能追加纠错调用，断言改为首次调用）；集成 `test_chat_auto_compaction`
（阈值调至与种子规模匹配的 435，使摘要产物可通过准入）。

### 8.9 P1-B 批次：溢出治理与工具结果经济学（2026-12-09）

**1. 溢出急救阶梯（`backend/core/legacy/context_first_aid.py`）**

`FIRST_AID_KEEP_RECENT_LADDER = (6, 2, 1)`：run_loop 命中 CONTEXT_OVERFLOW
时依次以保留 6/2/1 条做机械截断，三次仍溢出再进入溢出恢复（激进剪枝 +
shadow）；`first_aid_keep_recent(attempt)` 越界取末档。条数/顺序/role/
tool_call_id 恒不变，结构安全。

**2. 相同 payload 重发拒绝（`overflow_recovery.py` + agent）**

`request_digest(messages, tools)` 对请求做规范化 JSON sha256（仅用于比较，
不落库不写日志）。溢出后急救/恢复若未改变 payload（digest 相同），直接以原
CONTEXT_OVERFLOW 错误终止，不再盲目重试同一字节（opencode/openclaw 的
payload-too-large / provider-prompt-state 语义）。

**3. 工具结果 run 预算窗口派生（`tool_result_cap.py`）**

`resolve_tool_result_run_budget_chars(window)`：env 覆盖优先（0 = 零预算旧
语义）> `min(512_000, window * 0.5 * 3.5)` > 512_000（窗口未知）；run 级
累计工具结果占用与窗口规模匹配（128k 窗口 → 224k chars），截断前仍先写
Spill 可回读。

**测试**：`test_context_first_aid`（阶梯 6/2/1 与末档只保护最后一条）、
`test_overflow_recovery_v2`（digest 稳定性/敏感性）、`test_agent_run_loop`
（三档急救共 5 次调用；相同 payload 仅 1 次）、`test_tool_result_cap`
（窗口派生 / 封顶 / env 覆盖）。

### 8.10 P2-A 批次：缓存温热经济学与媒体急救（2026-12-10）

**1. 暖缓存门控 tail_demotion（`backend/chat/context_pipeline.py`）**

`prepare` / `prepare_async` 新增可选 `cache_warm` 参数；暖缓存且压力
< 85% 窗口时跳过 Layer 1.6 tail_demotion（小回收不值得改写前缀、打断
prompt cache 命中）；冷缓存 / 高压力 / 窗口未知保持旧行为。agent 以
"上次成功响应时刻 < `SAGE_PROMPT_CACHE_TTL_SECONDS`（默认 300s，
`resolve_cache_ttl_seconds`）"近似温热（`_cache_likely_warm`），每次成功
响应后更新时刻。

**2. 溢出媒体优先剥离（`overflow_recovery.py` + agent）**

`contains_media(messages)` + 既有但此前从未接线的 `strip_media_for_retry`：
CONTEXT_OVERFLOW 时先剥离图片/视频块（保留全部文本，每轮最多一次），
digest 变化才重试；失败再走 6/2/1 急救阶梯与溢出恢复。

**测试**：`test_context_pipeline_cache_warm`（门控 / 压力门槛 / 窗口未知 /
TTL env）、`test_overflow_recovery_v2`（contains_media）、
`test_agent_run_loop`（媒体优先剥离端到端、cache 温热度判定）。

### 8.11 P2-B 批次：缓存证据化与摘要输入裁剪阶梯（2026-12-10）

**1. 证据化缓存时钟（`backend/chat/cache_clock.py`）**

记录每次响应 usage 的缓存命中（`cached_tokens` / `cache_read` /
`cache_read_input_tokens` / `prompt_tokens_details.cached_tokens`）。窗口置信度：

- `proven`：观测到命中且 TTL 内 → 暖；
- `cold`：曾命中、最近一次为 0（TTL 内检测到 break）→ 冷；
- `assumed`：从未观测到命中但 TTL 内 → 沿用 P2-A 的假设判暖；
- `unknown`：无任何观测 → 冷。

agent 每次成功响应后 `observe(usage)`，`_cache_likely_warm` 改读时钟窗口
（替代 P2-A 的纯时间戳判定）。

**2. 摘要输入裁剪阶梯（`backend/chat/summary_input_trim.py`）**

`prefix_summary_candidates(messages, limit)`：H0（原消息）→ Htrim（旧 70%
消息的工具结果替换为占位、保留最近 30%）→ Hall（全部工具结果占位），仅
返回 ≤ 摘要输入上限的候选；全部超限才退回字符串采样路径。只影响摘要
请求的输入视图——条数 / 配对 / removed_count 与落盘均基于原始消息。

**测试**：`test_cache_clock`、`test_summary_input_trim`、
`test_auto_compaction_prefix`（Htrim / Hall / 全超限回退）、
`test_agent_run_loop`（证据化温热度）。

### 8.12 大窗口压缩阈值修正：512K/1M 触发线与输出预留（2026-12-10）

**背景**：压缩触发线的固定预留（`min(max_tokens, 21k)` 输出 + 13k 缓冲）在
128K/200K 窗口合理，但在 512K/1M 窗口只占 3%~7%，触发线被推到窗口的
90%~97%；`max_tokens > 34K`（大窗口常见 64K/128K）时预留不足，阈值线 +
max_tokens 会超出物理窗口；压缩后保留区被 `MAX_KEEP_RECENT_TOKENS=20K`
硬截断。

**1. 混合触发线（`backend/chat/context_budget_model.py`）**

```
output_reserve = max_tokens ≤ 34k ? min(max_tokens, 21k)
                                  : min(max_tokens, window − 13k)
raw_line       = window − output_reserve − 13k
trigger_line   = min(raw_line, window × 0.90)          # MAX_COMPACT_TRIGGER_RATIO
compact_threshold = trigger_line − tools_tokens
```

- 90% 上限可用 `SAGE_COMPACT_TRIGGER_RATIO`（0<x≤1）覆盖；
- 同时作用于 `derive_run_budget`（机械线）与 `derive_compact_threshold`
  （摘要线），两线同源；显式 `SAGE_RUN_CTX_BUDGET_TOKENS` 不施加比例上限；
- 大输出按实际值预留后，任意合规配置满足 `阈值 + max_tokens ≤ 窗口`
  （消除 200K+128K、512K+300K 等溢出盲区）；
- 128K 窗口触发线不变；200K 窗口在默认 `max_tokens=4096` 时最多提前约
  3.4K（应用 90% 上限）；512K/1M 从 96.7%/98.4% 提前到 90%。
- 已保存 `compact_threshold_tokens=6000` 的历史用户仍按显式阈值运行（无法
  区分主动设置）：需将其置 0（`config_tool` / 设置接口）恢复自动，否则
  大窗口会以 6K 线频繁触发摘要压缩。

**2. 保留区随阈值温和放大**

`retain_cap = max(20k, threshold // 20)`：128K/200K 仍为 20K；512K ≈ 23.6K；
1M ≈ 47.2K；`SAGE_COMPACT_KEEP_RECENT_TOKENS` 仍可显式覆盖。

**3. 显式阈值 `0 = 自动`（`backend/chat/compaction_threshold.py`）**

阈值解析从 `compaction.py` 拆出为独立模块（架构棘轮）。env
`SAGE_COMPACT_THRESHOLD` / settings `compact_threshold_tokens` 的值 `<=0`
视为"自动（按窗口派生）"——修复旧行为把 0 当阈值、达标后每轮必压的隐患；
设置页该项默认值与最小值改为 0，描述注明"0 = 自动"。显式阈值超过窗口
90% 时告警一次（不阻断）。

**测试**：`test_context_budget_model.py`（512K/1M 上限、比例 env、>34K 输出
预留、保留区缩放；128K/200K 黄金值不变）、`test_compaction.py`（env/settings
0=自动、超窗告警）、`test_context_first_aid.py`（大 max_tokens 按实际预留）。
### 8.13 P2-C 批次：Surface 账本第一步（观测版）（2026-12-10）

**1. 压缩 replace 元数据（`backend/chat/surface_ops.py` + `session_repo`）**

`replace_prefix_with_continuation` 在同事务内为续接 `message.appended`
事件计算 `surface_op = {op: "replace", start_seq, end_seq, shadowed_seqs,
shadowed_token_count}`：事务内读取该会话 append 事件，经 `fold_surface`
（append 追加 / replace 按 **surface 位置** 拼接，不假设 seq 数值单调）
得到当前 surface；`deleted_ids` 须全部在内且在 surface 上连续才写入，
否则省略（best-effort，异常仅告警）。现有 `event_projection` 暂不消费该
字段，行为完全不变。

**2. 折叠对拍**

`surface_ops` 单测覆盖 append / 连续两次 replace / 端点缺失 / 覆盖不一致 /
连续与非连续 deleted_ids / JSON 字符串形态；对拍测试验证 seq 空间 fold 与
独立 id 空间模型一致，且续接位于被遮蔽前缀位置（与 messages 表
`created_at = first_kept - 1ms` 的 DB 排序契约一致）。**已知分歧（本批不
改）**：`events_to_history` 按事件追加顺序输出（续接在保留尾之后），投影
切换留待 v8 后续步骤。集成测试断言自动压缩后续接事件的 surface_op 覆盖
集合 == `compaction.performed.deleted_ids`。

**测试**：`test_surface_ops` / `test_surface_fold_parity` / 扩展
`integration/test_chat_auto_compaction`。
### 8.14 P2-D 批次：通用公告底座 + 项目指令冻结 / 压缩前记忆落盘（2026-12-11）

**1. 公告渲染底座（`backend/chat/announcement_render.py`）**

自 `skill_catalog_window` 抽出的共用纯函数：`strip_controls`（可选保留
换行）、`first_line`、`escape_author_text`（全角化 `<` `>` `&` 与反引号）、
`clip`、`neutralize_literals`（标签字面量中性化）。技能窗口改为同名导入，
输出逐字节不变（原 41 个单测全绿）。

**2. 项目指令冻结窗口（`backend/chat/instruction_window.py`）**

- 语义与 P1-7 技能窗口同构：窗口 = 会话首轮 → 下一次 LLM 压缩；窗口内
  头部指令块（`project_context_cascade` 渲染）**逐字节冻结**；文件变化以
  尾部 `<project-instructions-update>` 公告陈述并把新内容并入尾部易变区
  （单文件 700 字符、最多 6 个文件、公告硬上限 2400，超限先丢正文再
  退化为路径骨架）。
- 作用域键 = 归一化 workspace 路径：切换工作区以活体重冻（防跨工作区
  沿用旧指令）；无会话键 / 超长键不缓存；有界 LRU 512。
- **与 minimax/ZCode 的形态差异**：sage 的尾部 system 是每轮临时装配、
  不进历史，纯 delta 公告在下一轮会丢失 —— 因此采用"头部冻结基线 +
  尾部每轮重算完整偏差"，而非只追加增量。
- 接线：`legacy_routes` M6 块（fail-open：冻结异常退回活体渲染）；窗口
  结束钩子在 `compaction_events.safe_record_compaction_event`
  （COMMITTED + SUMMARY/PREPARED；MECHANICAL 不结束）；来源标记
  `instructions_notice` 登记 `SOURCE_MARKERS`/`SOURCE_ORDER`，不参与预算
  截断，ContextMeter 显示"项目指令更新"。

**3. 压缩前记忆落盘（`backend/chat/compaction_memory_flush.py`）**

`_persist_compaction` 提交成功后，把压缩摘要的结构化小节（决策 / 涉及
文件与代码 / 关键事实 / 待办事项）拆成 episodic 记忆写入
（`memory_type="episodic"`、`importance=7`、`tags=["compaction_flush"]`、
title「压缩摘要 · 小节」）。约束：单条 ≤600 字符、每次 ≤4 条、跨节去重、
`redact_secrets` 凭证脱敏、记忆安全扫描严格档拦截、`autoMemory=False`
与临时聊天（`memory_mode=off`）跳过、冲突消解 NOOP 防重复写入；全部
fail-open。记忆位于压缩替换范围之外且每轮压缩后重新注入（legacy 尾部 /
hex 检索），是压缩后细节存活的持久层。

**4. 范围决定：工具目录按需披露（本批不做）**

调研实测：primary 工具声明约 26.4k tokens（80 个，恰在 minimax 自动
延迟阈值 27.5k 之下）；完整按需披露需"窗口 + 目录 + tool_search +
权限同源过滤 + 缓存稳定性"整套机制，而工具声明变化本就破坏前缀缓存
（P1-7 明确不冻结工具）。离线快照与更大 schema 集中在
`office_create`（~6.5k tokens）/ `office_update`（~1.6k），属工具设计
工作流，另立跟进项。

**5. 配套拆分**

`_build_compaction_llm_callable` → `backend/chat/compaction_llm.py`，
`_safe_log_field` → `backend/utils/log_safe.py`（`chat_session_lifecycle`
回到 751 行，800 行棘轮内；外部再导出与测试 patch 目标不变）。

**测试**：`test_instruction_window`（冻结/作用域/LRU/偏差/公告降级）、
`test_compaction_memory_flush`（解析/门控/扫描/去重/异常）、
`integration/test_instruction_window_wiring`（真实 `/chat/stream` 头部
冻结、尾部公告、压缩重冻、机械压缩不重冻、作用域切换）、扩展
`integration/test_chat_auto_compaction`（落盘与 memory_mode=off 跳过）。
### 8.15 v8：事件投影消费 surface_op（2026-12-12）

P2-C（§8.13）已为压缩续接事件写入 `surface_op` 并记录"事件投影仍按追加
顺序（续接在保留尾之后），与 messages 表 `created_at = first_kept - 1ms`
的排序契约分歧，投影切换留待 v8"。本批完成切换。

**1. surface 排序辅助（`surface_ops.ordered_appended_events`）**

- 快路径：事件流无任何 `op="replace"` 的 `surface_op` → 原样返回
  `message.appended`（追加序），`used_fold=False`；老会话 / 无压缩会话
  行为完全不变。
- 慢路径：`fold_surface` 折叠后按 surface 顺序取回事件对象；要求
  appended 事件 seq 为正且唯一，否则 `ValueError`（调用方回退）。

**2. 投影分层（`event_projection.events_to_history`）**

- 排除集合（`compaction.performed.deleted_ids` + `message.deleted.id`）
  保持不变；
- 排序：`surface_fold=True`（默认）时先跑**完整性守卫**——会话内任一条
  非空删除的压缩，其 `continuation_id` 对应事件必须存在且携带合法
  `replace` op，`shadowed_seqs` 映射回的 id 集合必须等于 `deleted_ids`。
  任一不满足（旧会话无 op、`build_replace_op` 当时返回 None、事件缺失、
  `drop_excluded` 删除端点、100k 事件上限截断）→ **整个会话回退追加序**
  （all-or-nothing，与改造前逐字节一致），只记 warning。
- 渲染：在所选顺序上过滤排除/已压缩行，找最后一条活跃
  `topic_separator` 切片，再沿用角色白名单 / tool_calls / 空内容 /
  连续 user 去重规则。

**3. 接线与开关**

`build_request_messages_from_events(..., surface_fold=...)` 透传；
legacy `/chat/stream` 读 `SAGE_EVENT_PROJECTION_SURFACE_FOLD`（默认 `"1"`，
`"0"/"false"/"off"/"no"` 回退旧追加序）。

**4. 语义决定**

- 与 DB 契约一致：续接摘要位于被遮蔽前缀位置（压缩后请求的历史字节
  一次性变化，之后跨轮稳定；`prefix_stability` 只观测头部 system+tools，
  不覆盖此变化）。
- token 预算截断（`truncate_history` 从最旧丢起）切换后可能先丢摘要 ——
  与 DB 路径既有行为一致；本批不钉住摘要（那会重新引入分歧）。
- 老会话（P2-C 之前）的压缩没有 op，守卫使其保持追加序，不做懒生成/回填。

**测试**：`test_event_projection_surface`（单次/两次压缩 surface 投影、
旧会话/混合日志/缺续接/shadowed 不一致/删端点/重复 seq 回退矩阵、开关
关闭快照）；改写 `test_event_projection` 压缩用例为生产时间戳
（续接 = `first_kept - 1ms`，期望续接在前）；扩展
`integration/test_chat_auto_compaction`（真实压缩后事件/表投影逐条一致、
两次压缩请求装配 parity、第二次 op `start_seq > end_seq`）；perf
投影预算 8 例通过。
### 8.16 P2-E：选择性图片卸载 / cache warmer 观测（2026-12-12）

**1. 选择性图片卸载（`backend/chat/image_demotion.py` + 管线层 1.4）**

- 前提：sage 的历史消息不持久化图片（messages/事件只存文本），本层
  作用于**当前请求内的多图 + 临时截图反馈**；未来图片持久化后自动覆盖。
- `demote_stale_images`：保留最新 ``keep_recent`` 张媒体 part，其余替换
  为文本占位；幂等、保结构（不增删消息 / 不改 role / tool_calls /
  tool_call_id）；纯图片消息保留占位文本（非空 content）。
- 管线门控（`ContextPipeline._should_run_image_demotion`）：窗口未知或
  开关关闭不执行；冷缓存压力 ≥ 0.70（`SAGE_IMAGE_DEMOTION_THRESHOLD`）
  执行；暖缓存压力 ≥ max(触发线, 0.85) 才执行（改写图片 part 会打断
  缓存前缀）。env：`SAGE_IMAGE_DEMOTION`（默认 1）/
  `SAGE_IMAGE_DEMOTION_KEEP_RECENT`（默认 2）。
- **实现顺序**：层放在 microcompact **之前** —— microcompact 的
  before/after 是纯文本口径（图片 data URL 只按字符串计），媒体密集
  消息在它之后会被误判为低压力而提前返回。

**2. 两处媒体结构隐患修复**

- `context_first_aid._compact_entry`：非 str content（多模态 part 列表）
  直通 —— 旧实现 ``str(list)`` 会把图片块变成 Python repr 并写回。
- `overflow_recovery.strip_media_for_retry`：纯媒体消息剥离后补文本占位，
  避免空 ``content: []`` 被 provider 拒绝。

**3. cache warmer 观测（`backend/chat/cache_warm_observation.py`）**

- 纯读侧统计、写路径零改动（不新增字段/不触碰 record/observe）。对同一
  会话相邻两条主链路 usage：``prev_hit > 0 && curr_hit == 0 &&
  gap > TTL``；排除模型切换、``(prev, curr]`` 内 compaction、prompt 缩水
  <80%、prompt <1024、非正间隔。
- 指标：`ttl_expired_count`、`near_expiry_count`（`gap ≤ TTL +
  min(TTL,120)s`）、`missed_tokens`（`max(0, min(prev.prompt,
  curr.prompt) - curr_hit)`）、`missed_tokens_near_expiry`。
- `UsageTracker.cache_warm_observation(session_id)` 注入
  `session_summary`（`/usage/session` 自动带出）；DB 异常 fail-open 返回
  零值骨架；仅最近 500 条主链路请求、走 `idx_usage_events_session`。
- 前端：`ContextMeter` 压缩统计块内，仅 `ttl_expired_count > 0` 时显示
  「缓存过期机会 N 次（近到期 M 次，约 X tokens 可省）」。

**测试**：`test_image_demotion`（11）、
`test_context_pipeline_image_demotion`（9：压力/暖缓存门控、env、
preserve_structure、幂等）、first_aid list-content 用例、溢出空占位
用例、`test_cache_warm_observation`（18：口径矩阵 + DB 接线 + summary
注入 + fail-open）；宽口径 `-k context|image|media|usage|warm` 1190
passed；py38 扫描 0 违规；架构基线 `usage_tracker` → 1215。
### 8.17 v8 补丁：surface 折叠消费 message.deleted（2026-12-12）

**根因**：重新生成与回答版本切换会物理删除旧回答行并写
`message.deleted`；`fold_surface` 原先只处理 `message.appended`，死节点
仍占据 surface。下一轮压缩的 `build_replace_op` 要求前缀 id 在 surface
上连续 → 被死节点隔开 → 返回 None → 续接事件无 replace op → 投影完整性
守卫失败 → 整个会话回退追加序，事件投影 `[x2, c]` 与 DB `[c, x2]` 分歧。
普通"重新生成 + 后续压缩"同样中招；现有测试只覆盖 activate 后的简单
时序，掩盖了该分歧。

**修复**：

1. `surface_ops.fold_surface` 消费 `message.deleted`：维护 `id -> seq`
   映射（append 与 replace 续接节点都登记）；删除事件把对应 seq 从
   surface 剔除（已被 replace 遮蔽的节点 → no-op）。`compaction.performed.
   deleted_ids` **不**参与剔除（它们由紧随其后的 replace 遮蔽，提前删除
   会让 replace 端点缺失）。
2. `session_repo.replace_prefix_with_continuation` 的 surface 查询从
   `type = 'message.appended'` 改为
   `type IN ('message.appended', 'message.deleted')`，压缩时 `build_
   replace_op` 能看到归档删除，跨死节点的前缀恢复连续。

**不做的事**：`answer_version_repo.activate` 无需写 restore op / 改
created_at（fold 剔除死节点后 surface 顺序与 DB 天然一致）；不做旧数据
回填（旧会话若因剔除导致 op 端点缺失 → 回退追加序，安全降级）。

**测试**：`test_surface_ops` 新增删除矩阵（剔除/已遮蔽 no-op/续接节点
可删/跨死节点 build op/无删除零变化）；新增 `test_rewind_surface_parity`
（重新生成 + 后续压缩、版本切换 + 后续压缩、A→B→A 多次切换，三类场景
均断言续接事件带有效 replace op 且 `events_to_history == db_rows_to_
history`）；宽口径 `-k surface|projection|answer_version|compaction|
history` 552 passed；py38 扫描 0 违规；架构棘轮全绿。
### 8.18 P2-F：媒体/预算口径一致性（2026-12-12）

**1. 媒体 part 计价助手（`token_estimator.estimate_media_part_tokens`）**

- 图片 part（OpenAI `image_url` / Anthropic `image` / Responses
  `input_image`）：按 data URL 图片头解析宽高，`w*h/750` 带上下限
  （85–4784）；解析失败回退 `MEDIA_PART_TOKENS`（1000）；视频固定 1000；
  非媒体 part 返回 0。
- `_media_tokens` 改为逐 part 委托该助手（行为逐字节不变，单一事实源）；
  `context_breakdown` 与管线门控共用。

**2. 上下文明细媒体计价对齐（`context_breakdown`）**

`_content_tokens` 的媒体 part 改调统一助手（原固定 1000/块且未识别
`input_image`），`measure_request_reserve` 同步受益；ContextMeter 的
媒体占比/预留估算与 `estimate_messages_tokens` 同口径。

**3. 管线层门控统一维度化估算（`context_pipeline._prepare_layers`）**

- 维护权威 `current_tokens`：每层执行后重算
  `after = estimate_messages_tokens(messages)`，与 `current_tokens` 比较
  记录 `layer_savings`，并以 `after` 做 `_should_stop` 门控；
  各层自身返回值不再参与压力判断；`report.final_tokens` 统一为权威值。
- **修复**：microcompact/first_aid 的层返回值是纯文本口径（list content
  被 `str()` 按小字符串计），媒体密集会话（图片占大头）此前会在
  microcompact 后被误判低压力而提前返回，跳过 first_aid/sliding_window
  等后续层。
- 文本会话数值逐字节不变（文本估算本就委托同一 `token_estimator`）。

**测试**：`test_token_estimator_visual` 新增媒体助手矩阵（维度解析/
回退/Anthropic 形/input_image/非媒体与视频）；`test_context_breakdown`
新增维度化明细与 input_image 用例；新增
`test_context_pipeline_media_gating`（媒体密集不被误判、文本黄金值、
preserve_structure、sliding 照常）；管线回归 149 passed；宽口径
`-k pipeline|breakdown|token_estimator|media|overflow` 799 passed；
py38 扫描 0 违规；`context_pipeline` 799 行（800 内）。
### 8.19 P2-G：缓存成本保真 / 端点感知归因 / 技能名称永不丢（2026-12-12）

**1. cache-write token 提取 / 落库 / 写溢价计价**

- `llm_client.extract_cache_write_tokens(usage)`：多 provider 归一化写入
  缓存 token —— OpenAI 扩展 `prompt_tokens_details.cache_write_tokens`、
  Anthropic 原生 `cache_creation_input_tokens`、网关顶层
  `cache_write_tokens`、Anthropic 分档 `cache_creation.ephemeral_5m/1h
  _input_tokens`（求和）；解析失败返回 0（fail-open）。三处
  `usage_tracker.record()` 调用点（同步 / doubao 流式 / 主流程流式）携带
  `cache_creation_tokens`。
- `estimate_cost_usd(..., cache_creation_tokens=)`：写 token 从全价输入中
  拆出，按输入价 ×1.25（5m ephemeral 保守口径）计；读命中与写入互斥，先后
  从 prompt 剩余区间扣减，不重复计费。
- `UsageTracker.record()` 兼容分支修正：`cached_tokens`（读命中别名）回退
  `cache_read` 不再因 `creation>0` 而跳过——多断点请求可读命中与写缓存
  并存，此前会把 `cache_read_tokens` 落 0、压低 `cache_hit_rate`。

**2. 端点感知的缓存归因 / 时钟（route_changed）**

- `CacheClock.observe(..., route_key=)`：路由键 `provider|base_url|model`
  变化即视为不同缓存域，清空旧域证据（proven/cold 不能跨路由沿用）；
  `SageAgent` 每次响应携带路由键。
- `UsageTracker.prompt_cache_attribution`：相邻两次请求的 model / endpoint
  不同 → 返回 `kind="route_changed"`（附前后路由），不再把新路由的未知
  误归因为 TTL 过期/压缩；`cache_warm_observation` 跨 endpoint 的样本对
  不参与 TTL 机会统计。
- 前端 `CacheAttribution` 增加 `route_changed` 与前后路由字段，ContextMeter
  展示"缓存上下文已重置：端点或模型切换"。

**3. 技能目录名称永不丢（超预算 name-only 降级）**

- `skill_catalog_window.render_catalog_block`：完整描述行仍受 20 条 / 2000
  字符约束；超出条数或字符预算的技能降级为 `- /name`（name-only），模型仍
  可按名调用、描述可经 skill 工具按需查看；仅名称行也放不下时才追加
  "其余技能已省略"。冻结窗口契约不变（窗口内逐字节稳定）。
- 旧行为（超预算整条省略）会把技能从发现面里完全抹掉，模型因而误以为
  技能不存在；name-only 保证可发现性。

**测试**：新增 `test_usage_cache_write`（提取矩阵 / 写溢价计价 / 记录链路 /
读命中与写缓存并存回归）；`test_usage_routes` 增加 route_changed 端点/模型
两用例；`test_cache_clock` 路由键重置矩阵；`test_cache_warm_observation`
跨 endpoint 跳过；`test_skill_catalog_window` name-only 降级与名称溢出两条
路径；ContextMeter 新增 route_changed 展示用例。后端定向 164 passed；
ruff / py38 扫描 0 违规；架构棘轮按协议更新（agent 4812 / llm_client 1863）。

### 8.20 P2-H：Office 工具 schema 瘦身（上下文成本）（2026-12-12）

工具 schema 随每个请求固定注入。实测 `standard` harness 全量 102 工具
**30,047 tokens**，其中 office 系 11 工具占 **10,636**、`office_create` 单工具
**6,491**（全量 21%）。瘦身后：

| 指标 | 瘦身前 | 瘦身后 |
|---|---|---|
| `office_create` | 6,491 | **3,745**（−42%） |
| └ `content.format_spec` | 2,526 | 558（含 20 个顶层键类型声明） |
| └ `content.sheets`（含高级格式） | 983 | 495 |
| `office_update` | 1,574 | **970**（−38%） |
| 两个 office 工具合计 | 8,065 | **4,715**（−3,350/请求） |

**做法**：

- **重复结构折叠为清单式描述**：format_spec 的 headings h1–h5 五个同样样式
  对象（669 tokens）折叠为 `headings:{h1..h5 各同 heading:{…}}` 单条清单；
  完整键清单从 `backend/office/models/_word_gen.py` 的 Pydantic 模型逐字段
  核对（补齐旧 schema 漏掉的 `first_line_indent_chars`、`width_cm/height_cm/
  line_numbering` 等）——office 层模型 `extra="forbid"`，键名必须精确可见。
  format_spec 仍保留 20 个**顶层键的类型声明**（`{"type": "object"/"boolean"}`），
  使 `test_office_create_schema_contract` 的"schema 属性集合 = 模型字段集合"
  防漂移契约继续成立；深层形状放在清单式描述里。
- **Excel 长尾高级字段折叠**：`conditional_formats` / `data_validations` /
  `print_setup`（659 tokens）改为自由对象 + 清单式描述；`word` 的
  `refresh_toc`/`verify`、`excel` 的 `sheets` 核心描述同步收紧。
- **office_update 去重**：三种 doc_type 的操作清单原先在工具描述与 `ops`
  参数描述里**各贴一遍**（约 590 tokens）；只保留在 `ops` 描述中，工具描述
  指向 `parameters.ops`。
- **预算守卫**：新增 `test_tool_schema_budget`（office_create ≤ 3,800 /
  office_update ≤ 1,200 tokens；format_spec/content 关键键清单仍可见），
  防止结构回涨。

**测试**：`backend/tests/unit/office/` + office 集成（create 流程 / word
format_spec）+ `test_tool_bundles_parity` + `test_office_create_schema_contract`
共 **1,526 passed, 2 skipped**；ruff / py38 扫描 0 违规；架构棘轮全绿
（工具文件行数净减）。

### 8.21 P2-I：token 估算热路径提速（CJK 计数正则化）（2026-12-13）

`estimate_tokens` 是全系统唯一估算入口，每请求对消息列表、工具 schema、
上下文明细多次调用。其 CJK 计数原为纯 Python 逐字符循环（每字符对 8 个
码点区间做 `any()`），102 工具 schema 序列化（76KB 文本）单次估算 **74.4ms**；
`legacy_routes`（tools 预算）+ `context_breakdown`（tools 桶）等每请求至少
两次，纯估算开销可达 100–300ms/请求。

**改动**：由既有 `_CJK_RANGES` 程序化构建编译正则字符类 `_CJK_CHAR_RE`
（区间单一事实源），`_calibrated_heuristic` 改为 `len(findall(...))` 计数；
`_is_cjk_char` 改为该正则 `fullmatch`。估算公式（0.7 tok/CJK 字、3.5 字符/tok、
`max(1, int(...))`）逐字不变。

**结果**：76KB 文本估算 **74.4ms → 7.6ms**（约 10×，正则计数本体 2.7ms / 27×）；
值等价性全量验证：BMP 全部 65,536 码点逐一比对 0 不一致，补充平面抽样与混合
文本逐值相同。估算相关套件 **102 passed**；ruff / py38 扫描 0 违规；架构棘轮
全绿。无任何估算口径/调用行为变化。

### 8.22 跨轮工具轨迹回放：工具步骤投影（2026-12-25）

**问题**：跨轮请求历史重建（`db_rows_to_history` / `events_to_history`）把带
`tool_calls` 的 assistant 步骤行整行跳过，一次 run 的工具轨迹只存在于本轮
内存循环。正常收尾靠最终文本兜底；中途失败（`tool_budget_exceeded` / 中断 /
取消）则下轮完全失忆（实证会话 `ba560f66`：100 次 bash 调用在"继续"后不可见，
新轮 hist 仅 911 tokens）。对标 `/home/fz/project/agent` 全部 8 个参考实现
（DSH / opencode / ZCode / hermes / pi / minimax / claw-code / openclaw）均
全量持久化并跨轮回放工具轨迹。

**关键事实**：工具结果早已持久化 —— producer 在 OBSERVING 回填 result 进
`accumulated_tool_calls`，STEP_DONE 落盘为 assistant 行的 `tool_calls` JSON
（`[{id, name, args, result}]`），`session_events.message.appended` 同 payload
双写。无需新增持久化/新事件类型。

**改动**：
- 新增 `backend/chat/tool_trace_replay.py`：步骤行 → OpenAI 兼容
  `assistant(tool_calls)` + `role="tool"` 消息序列；未配对调用（无 result）
  丢弃；无配对时退化为纯文本（content 非空）或跳过；永不抛错。单结果字符
  上限默认 2000（头 75% + 尾 25% + 截断标记，`SAGE_REPLAY_TOOL_RESULT_CHARS`
  可调，≤0 不截断）。
- `db_rows_to_history` / `events_to_history` 成对接入（parity 契约）；
  `SAGE_REPLAY_TOOL_STEPS=0` 回退旧行为（整行跳过）。
- 安全网复用：`truncate_history` → `find_balanced_cut` 配对平衡切点；
  `estimate_messages_tokens` 已计入 tool_calls JSON 与 tool 行 content；
  `context_breakdown` 既有 `history_tool` 分类。

**实证**（只读重放会话 `ba560f66` 事件日志）：旧投影 8 条/≈1.6k tokens →
回放 432 条/≈155.9k tokens（assistant 211 + tool 217 + user 4），配对平衡
无悬挂/孤儿；预算 111.6k / 50k / 10k / 3k 截断后均保持配对平衡。

**测试**：`test_tool_trace_replay.py`（15 例，新增）；`test_history_context.py`、
`test_event_projection.py` 契约更新 + 配对 parity 新用例（三文件 49 例）；
`backend/tests/unit/chat/` 等 932 例 + 相关 integration 16 例全绿。

**配对安全**：回放侧丢弃未配对调用；合成 id 带步序号、跨行重复 call id
（部分 provider 每响应复用 `call_0`）在投影侧全局去重（`~N` 后缀）——
`find_balanced_cut` 按 id 集合配对，重复 id 会破坏截断平衡，去重后回归。

### 8.23 跨轮工具轨迹按龄降级（2026-12-25）

P1-2 后续项（§8.22 回放的上下文经济学）。

**轮龄**：age = 该步骤行之后的 user 消息条数（age 0 = 最近一轮的 run）。

**改动**：
- `tool_trace_replay`：`replay_cap_for_age(base_cap, age)` —— age 0 用基础
  上限；age 1 折半；age ≥ 2 取 1/5（下限 100 字且不超过基础上限）；基础上限
  ≤0（不截断）时各龄均不截断。`compute_step_ages` 纯函数（两投影同序同
  数据 → parity）。`replay_tool_step(aged=)` 降级截断用独立标记
  `…[早期工具结果已降级：原长 N 字符]…`（当轮仍为 `工具结果已截断`）。
- `db_rows_to_history` / `events_to_history` 改为 过滤遍 → 轮龄计算 → 输出遍。
- 开关 `SAGE_REPLAY_TOOL_AGING`（默认开；0 关闭 → 所有龄都用基础上限、
  标记也不走降级措辞）。
- 对齐参考实现：ZCode microcompact 清旧工具结果 / DSH tool-result pruner /
  openclaw cache-TTL 的"旧结果降级"思路。

**实证**（会话 `ba560f66` 只读重放）：aging 关 155,462 tokens → 默认开
146,564 tokens（31 条老结果降级），配对平衡；轮次更多的会话收益随龄增大。

**测试**：+7 例（档位 / aged 标记 / 开关回滚 / 两轮端到端 / 多轮 parity）——
投影三文件 56 例、unit/chat 等回归 941 例全绿。

## 9. 测试

| 套件 | 用例数 | 文件 |
|---|---|---|
| `test_context_microcompact` | 27 | `backend/tests/unit/test_context_microcompact.py` |
| `test_anthropic_provider_cache` | 24 | `backend/tests/unit/test_anthropic_provider_cache.py` |
| `test_compaction_p1_validation` | 8 | `backend/tests/unit/chat/test_compaction_p1_validation.py` |
| `test_compaction_m6` | 6 | `backend/tests/unit/chat/test_compaction_m6.py` |
| `test_compaction_v4`（H3/H4/M3） | 37 | `backend/tests/unit/chat/test_compaction_v4.py` |
| `test_compaction_v5`（M1–M6） | 37 | `backend/tests/unit/chat/test_compaction_v5.py` |
| `test_token_meter_v4`（H1） | 17 | `backend/tests/unit/chat/test_token_meter_v4.py` |
| context pipeline 整体 | ~370 | 含 `test_context_pipeline.py` / `test_compaction_segment.py` / provider 测试等 |

所有 P1 套件在 py38 环境下本地验证通过（59/59）；win7 strict py38 兼容检查器 0 violations。

v4 轮新增套件（`test_compaction_v4` + `test_token_meter_v4` = 54 例）在 `sage-backend` 环境本地全绿；`backend/tests/unit/chat/` 整目录 282 例全绿。

模块级单例（熔断器 / 估算校准器）跨用例会积累状态，因此在 `backend/tests/conftest.py` 加了 autouse fixture `_reset_compaction_singletons`，每个用例前后各重置一次。

## 10. 关键文件

| 文件 | 用途 |
|---|---|
| `backend/chat/context_pipeline.py` | 5 层管线编排 |
| `backend/chat/compaction.py` | LLM 摘要 + KV cache 复用 + 失败降级 + P1-3 摘要验证 + 熔断器 + 7 节摘要 + v5 M1/M2 增量摘要 |
| `backend/chat/compaction_support.py` | M4 `HealthProbe` + M5 `FileOperations` + 消息字段读取辅助 |
| `backend/chat/compaction_guard.py` | M3 Rapid Refill 防护（`CompactionGuard` + 冷却期/循环计数） |
| `backend/chat/compaction_events.py` | 压缩事件记录（`CompactionEvent` / `CompactionEventKind`） |
| `backend/chat/prepared_compaction.py` | 压缩预计算（`PreparedCompaction` / `PreparedSummary`） |
| `backend/chat/tail_demotion.py` | Layer 1.6 尾部工具结果降级（`demote_stale_tail_tools`） |
| `backend/chat/native_compaction.py` | 原生 provider 压缩衔接 |
| `backend/chat/tool_result_cap.py` | P0-2 工具结果截断 + Spill 联动（`cap_tool_result_for_context`） |
| `backend/chat/token_estimator.py` | 统一 token 估算（reasoning 块 / tiktoken 可选） |
| `backend/chat/token_meter.py` | TokenMeter 锚定校准（`RunningEstimator` EMA，按 `provider:model` 隔离） |
| `backend/chat/tool_pairing.py` | tool_call ↔ tool 配对安全截断 |
| `backend/chat/tool_trace_replay.py` | 跨轮工具轨迹回放（步骤行 → OpenAI 兼容 assistant/tool 消息序列） |
| `backend/chat/memory_budget.py` | 动态记忆预算 |
| `backend/chat/spill.py` | Spill 存取（spill 触发阈值由 `tool_result_cap` 统一控制） |
| `backend/chat/overflow_recovery.py` | 溢出恢复（激进剪枝 + 重试） |
| `backend/core/legacy/context_microcompact.py` | Layer 1：旧工具结果微压缩（含组语义 / 媒体保护 / 错误保护 / 时间触发） |
| `backend/core/legacy/context_first_aid.py` | Layer 1.5：overflow 就地机械压缩 |
| `backend/adapters/out/llm/anthropic_provider.py` | Anthropic cache_control 断点 |
| `backend/tools/read_spill_tool.py` | `read_spill` 工具 |
| `backend/tools/session_read_tool.py` | `session_read` 工具 |
| `backend/tools/session_search_tool.py` | `session_search` 工具（含 `include_summaries`） |
| `backend/memory/summary.py` | 跨会话摘要级检索 |
| `backend/model_catalog/context.py` | Per-model compact policy + 未知模型窗口映射 |

## 11. 与项目级规则的关系

- **双分支策略**：v3 两个 PR 已双分支合并（main #3454/#3457/#3460、win7 #3455/#3458/#3461）。v4 轮同样双分支交付（cherry-pick 同步到 `release/win7`）。v5 轮双分支交付（main PR #3474、win7 PR #3476）。
- **Python 3.8 兼容**：`anthropic_provider.py` 全程用 `typing.List/Dict/Union`（无 PEP 604 `X | Y`）；所有改动模块已声明 `from __future__ import annotations`。
- **tiktoken 可选**：不在 `requirements.txt`，未安装时 graceful fallback 到启发式。双分支一致（win7 不引入新依赖）。
- **模块级单例**：v4 的熔断器与估算校准器都是 per-process 单例，跨用例会串味 —— 测试层用 `backend/tests/conftest.py` 的 autouse fixture 兜底重置。

## 12. v5 · 增量摘要 / 防通胀 / 防循环 / 健康验证 / 文件操作追踪（#3474 / #3476）

v5 轮对标 pi、opencode、claw-codes、ZCode 四个参考实现，补齐 v1–v4 未覆盖的五项差距：摘要无增量更新、无防循环机制、摘要通胀、文件操作上下文丢失、压缩后无健康验证。目标降低 40–60% 摘要 token 成本。

### 12.1 M1 · 增量摘要更新

压缩不再每次全量重述，而是把上一轮摘要作为 `<previous-summary>` 传入 `build_compaction_prompt(messages, previous_summary=...)`，由 LLM 增量更新。

- `compact_messages` / `compact_messages_with_prefix` 新增 `previous_summary: Optional[str]` 参数
- prefix 变体使用 `COMPACTION_INSTRUCTION_INCREMENTAL_ZH`，保持 KV cache 前缀不变
- 旧摘要仅作 fallback，provider 不兼容时退回全量重述

### 12.2 M2 · 扁平化摘要合并防通胀

多次压缩若直接嵌套旧摘要，会出现"摘要的摘要"递归膨胀。

- `extract_previous_summary(messages)` 检测并提取已有的 `[上下文已压缩]` 摘要
- 命中时 highlights 直接平铺，不嵌套
- `removed_count` 语义保持不变（DB 落盘层依赖它做前缀定位）

### 12.3 M3 · Rapid Refill 防护

压缩后模型快速消耗 token 会触发"压缩 → 生成 → 再压缩"死循环。

- `CompactionGuard`（`backend/chat/compaction_guard.py`）记录压缩时间戳与次数
- 冷却期 30 秒内不再触发 LLM 摘要层；前面的 microcompact / first_aid / sliding_window 照跑
- 滑动窗口 300 秒内连续压缩超过 3 次 → `is_looping()` 返回真，记录 warning 并建议开新 session
- 接线点：`backend/chat/context_pipeline.py`、`backend/core/legacy/agent.py`、`backend/api/chat_session_lifecycle.py`

### 12.4 M4 · 压缩后健康验证

- `HealthProbe`（`healthy: bool` / `reason: str`）由 `post_compaction_validate(messages)` 产出
- 检查项：消息列表非空、首条为 system/assistant、tool_call 与 tool 消息配对完整
- 不健康时 `compact_messages*` 抛 `CompactionError`，绝不返回半成品
- 切割点改走 `find_balanced_cut`（tool 配对平衡），健康验证作为兜底

### 12.5 M5 · 文件操作元数据追踪

- `extract_file_operations(messages) -> FileOperations` 从 tool_calls 提取 `read_file` / `write_file` / `edit_file` 的路径参数；`apply_patch` 走 `patches[].file_path`
- `format_file_operations` 渲染 `<read-files>` / `<modified-files>` 块附加到摘要末尾
- `strip_file_operations` 在提取旧摘要时剥离该块，避免嵌套

### 12.6 拆分重构：compaction.py 瘦身

M1–M6 合入后 `compaction.py` 超过 800 行架构棘轮上限，拆出两个支撑模块：

| 模块 | 行数 | 职责 |
|---|---|---|
| `backend/chat/compaction_support.py` | 327 | 消息字段读取 + M4 `HealthProbe` + M5 `FileOperations` |
| `backend/chat/compaction_guard.py` | 118 | M3 `CompactionGuard` + 3 常量 |
| `backend/chat/compaction.py` | 737 | 主模块（瘦身前 1141） |

3 处调用方（`agent.py` / `chat_session_lifecycle.py` / `context_pipeline.py`）与测试文件已重定向到新模块。架构棘轮 baseline 两分支独立实值（main: `agent.py` 4455、win7: 4455）。

---

## 13 · v7 P0 · 结构性缺口修复（2026-12-04）

> 对标 hermes-agent / deepseek-harness / ZCode / pi / opencode / openclaw / claw-code / minimax-code 调研后的 P0 批次。
> worktree: `feat/context-mgmt-v7-p0`，基线 main `692c25965`（win7 侧基线 `92486093d`）。

### 13.1 P0-3 · Token 估算补全（媒体块 + 工具 schema）

- `token_estimator.py` 新增 `MEDIA_PART_TOKENS = 1000`；`estimate_messages_tokens` 对含 `image` / `image_url` / `input_image` / `video` 类型块的消息自动加算
- 新增 `estimate_tools_tokens(tools)`：按 OpenAI function-calling schema 估算工具定义开销（name + description + parameters JSON 结构）
- `context_first_aid.py` 的 `run_ctx_budget_tokens` 增加 `overhead_tokens` 参数，调用方传入工具 schema 估算值
- 扣除契约：返回 0 仅表示显式关闭（env=0）；schema 开销 ≥ 预算时 floor 到 1（保持"始终超限→始终压缩"，避免工具多的 agent 静默失去预防性压缩）

### 13.2 P0-1 · 摘要输入上界（分层采样）

- `compaction.py` 新增 `DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS = 160_000`（~45k tokens CJK 混合）
- `sample_messages_for_summary(messages, max_chars)` 三层采样：近 50% / 早 10% / 中 25%，空位插入 `[... 已省略 N 条历史消息 ...]` 标记
- `build_compaction_prompt` 接受 `max_transcript_chars` 参数，`compact_messages` 内部传入上界
- 环境变量 `SAGE_MAX_SUMMARY_TRANSCRIPT_CHARS` 可覆盖默认值

### 13.3 P0-2 · 工具结果截断 + Spill 联动

- 新建 `backend/chat/tool_result_cap.py`：纯函数 `cap_tool_result_for_context(content, max_chars, tool_name, spill_store, session_id)`
- 默认上限 `DEFAULT_TOOL_RESULT_CAP_CHARS = 51_200`（50 KiB，2026-12-28 P3 自 102,400 下调），head 70% / tail 30% 分割
- Spill 联动：截断时将完整内容写入 `SpillStore`（若可用），返回预览 + 引用标记
- `SKIP_SPILL_TOOLS = frozenset({"read_spill"})` 防止递归
- `agent.py` 委托截断逻辑到新模块，闭包改为调用函数并扣减 `remaining_budget`
- `tail_demotion.py` 的 `DEFAULT_RECOVERY_HINT` 更新为指向 `read_spill` / `session_search`

### 13.4 P0-4a · Provider usage 后验 + 溢出特征串扩充

- `overflow_recovery.py` 新增 `usage_prompt_tokens(usage)`：从 provider usage 字典提取实际输入 token 数
  - OpenAI 系：`prompt_tokens`
  - Anthropic：`input_tokens + cache_read_input_tokens`
  - DeepSeek：`prompt_tokens`（已含 `prompt_cache_hit_tokens`）
- `llm_client.py` 的 `_CONTEXT_OVERFLOW_MARKERS` 扩充 7 条：`request too large` / `request_too_large` / `payload too large` / `payload_too_large` / `request entity too large` / `input is too large` / `content too large`

### 13.5 P0-5 · 溢出恢复扩展（媒体剥离）

- `overflow_recovery.py` 新增 `strip_media_for_retry(messages)`：移除消息列表中的 `image` / `image_url` / `input_image` / `video` 块
- 用于溢出恢复重试前降低请求体积（单张图片 ~1000 token）

### 13.6 P0-5 · v6 模块测试补齐

| 测试文件 | 测试数 | 覆盖模块 |
|---|---|---|
| `test_prepared_compaction.py` | 6 | `message_identity` / `PreparedSummary` / `PreparedCompaction` 初始态 / 常量 |
| `test_tail_demotion.py` | 10 | `_count_rounds_from_tail` / `_extract_tool_name` / `DemotionConfig` / `demote_stale_tail_tools` |
| `test_compaction_events.py` | 5 | `CompactionEventKind` / `CompactionTrigger` / `CompactionOutcome` / `CompactionEvent` / `_empty_stats` |

v7 新增套件（P0-1 ~ P0-5 自身用例）：

| 测试文件 | 测试数 | 覆盖模块 |
|---|---|---|
| `test_compaction_summary_budget.py` | 7 | `sample_messages_for_summary` 三层采样 / `build_compaction_prompt` 上界 |
| `test_token_estimation_v7.py` | 8 | `MEDIA_PART_TOKENS` / `estimate_tools_tokens` / `run_ctx_budget_tokens(overhead_tokens)` 扣除与 floor（0 仅表显式关闭） |
| `test_tool_result_cap.py` | 7 | `cap_tool_result_for_context` head/tail 分割 / Spill 联动 / `SKIP_SPILL_TOOLS` |
| `test_overflow_recovery_v3.py` | 9 | `usage_prompt_tokens`（OpenAI / Anthropic / DeepSeek） / `strip_media_for_retry` |

### 13.7 架构棘轮更新

| 文件 | 旧 baseline | 新 baseline | 增量 |
|---|---|---|---|
| `backend/core/legacy/agent.py` | 4456 | 4490 | +34 |
| `backend/core/legacy/llm_client.py` | 1809 | 1817 | +8 |
| `backend/chat/compaction.py` | — | 934 | 新增条目（超 800 行阈值） |
