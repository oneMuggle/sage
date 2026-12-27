# 上下文管理优化 v6 → P2（确定性预处理 / 降级 / 预算收敛 / 遥测）

> 承接 [185 上下文管理优化（v1–v5）](./185-context-management-optimization.md)。本章归档 v6、v7 P0 与后续 P0–P2 三轮迭代（对应已删除的计划文档），覆盖 2026-12-03 至 2026-12-06 合并的全部上下文管理改动。

## 1. 总览

上下文管理由三条通路组成：

| 通路 | 入口 | 职责 |
| --- | --- | --- |
| 持久化会话主路径 | `backend/api/legacy_routes.py` `/chat/stream` producer | 历史装配、自动压缩（会话级 LLM 摘要）、记忆注入 |
| run_loop 迭代内路径 | `backend/core/legacy/agent.py` | 内存消息列表的机械压缩、溢出急救、usage 锚定 |
| hex 路径 | `backend/application/services/chat_service.py` | 独立 system + 记忆装配（本系列主要改进前两条） |

统一原则：

1. **廉价无损优先**：确定性清理（microcompact / stale-read / 去重）先于 LLM 摘要。
2. **压缩失败 fail-open**：自动压缩任何失败都降级到确定性底座并落盘，绝不阻塞对话；手动压缩保持严格报错。
3. **前缀稳定**：易变内容走尾部 `trailing_system`，头部 system 与会话历史保持逐字节稳定以命中 prompt cache。
4. **预算单一事实源**：所有 token 预算经 `backend/chat/context_budget_model.py` 的 `ContextBudget` 解析。
5. **遥测 content-free**：压缩事件只记数值与层名，不记消息正文。

## 2. v6（2026-12-03/04）

- **Prepared compaction**（`backend/chat/prepared_compaction.py`）：压力进入阈值下 12% 时后台预计算摘要；指纹（durable id / 内容摘要）匹配才 splice，否则退回同步压缩。
- **Tail demotion**（`backend/chat/tail_demotion.py`）：对 tail 中超过 6 轮的旧工具结果折叠为单行恢复提示（v7 后语义修正为"距最新 assistant 的轮数"）。
- **Focus topic**（`backend/chat/focus_topic.py`）：从用户 query 提取主题，压缩指令优先保留相关决策/代码。
- **Compaction events**（`backend/chat/compaction_events.py` + v28 迁移）：压缩遥测表（kind/trigger/outcome/tokens/layers，content-free）。
- **Native compaction 骨架**（`backend/chat/native_compaction.py`）：支持 OpenAI Responses `context_management` 与 Anthropic `clear_tool_uses` 方言；`MODEL_NATIVE_COMPACTION` 保持空表（未启用）。

## 3. v7 P0（2026-12-04）

- **摘要输入有界化**：`sample_messages_for_summary` 分层采样（最近 50% / 早期 10% / 中间 25%），总字符受 `max_transcript_chars`（默认 160k，env `SAGE_MAX_SUMMARY_TRANSCRIPT_CHARS`）约束。
- **工具结果封顶 + Spill 模块**：`backend/chat/tool_result_cap.py`（head 70% + tail 30%）与 `backend/chat/spill.py`（`spill://` locator + 分页读回）；v7 引入模块，P0 才真正接线。
- **token 估算与 usage marker**：`token_estimator` 统一口径；provider usage 偏差 >15% 时切换实报。
- **media 剥离重试**：provider 拒绝图片时剥离媒体块重试。
- **预算开销修正**：`run_ctx_budget_tokens` 扣除工具 schema 开销；`0 = 仅显式关闭`、正预算 floor 1（防"工具多的 agent 静默失去压缩"）。

## 4. P0：接线与缺陷修复（2026-12-05）

- **UsageAnchor**（`backend/chat/token_meter.py`）：末条消息指纹 + provider `prompt_tokens` + 尾部估算；run_loop 每次成功响应捕获，压缩门控使用完整请求口径（锚点模式预算加回 `BUFFER_TOKENS` + 工具 schema）。
- **Spill 生产接线**：`cap_result_for_context` 截断前先写 Spill（修复 v7 模块 `SpillStore.save(tool_name=...)` 签名错误导致的静默失败）；完整原文可 `read_spill` 回读。
- **熔断器冷却半开**（`backend/chat/compaction_breaker.py`）：连续 3 次失败后冷却 300s 放行一次探测，修复进程内永久熔断。
- **Tail demotion 轮次修复**：年龄 = 距最新 assistant 的轮数，避免近期工具结果被误降级。
- **摘要输入纳入工具往返**：transcript 含 assistant `tool_calls`（参数 300 字符）与工具结果（400 字符）；prefix 摘要保留 `tool_call_id` 配对。

## 5. P1：保真与鲁棒性（2026-12-05）

- **确定性压缩底座**（`backend/chat/compaction_floor.py`）：model-free 提取最近用户原话（逐字）、关键标识符（spill/URL/路径/PR/SHA/错误行）、最近回复；成功摘要作为附录（P1-3 校验通过才附加），LLM 失败时直接作为降级摘要正文。
- **压缩三级 fail-open**（`chat_session_lifecycle`）：前缀复用 → 字符串摘要 → 确定性底座；前缀复用要求请求自带 `llm_config` 且输入 ≤ `SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS`（默认 60k）。
- **Token 切点 + 锚点**（`backend/chat/compaction_plan.py`）：`keep_recent` 条数地板 + token 保留预算（`min(阈值/5, 20k)` 且 ≤ 阈值 1/3）+ 最近 user/assistant 锚点；prepared 预计算与真实压缩共用同一规划。
- **预算口径收敛**（`backend/chat/context_budget_model.py`）：`ContextBudget` 单一路径解析六套预算（run 高水位 / 历史 / 压缩阈值 / 保留 / 注入 / 记忆）；`context_first_aid` / `history_context` / `compaction` / `compaction_plan` / `context_budget` / `memory_budget` 全部薄委托，签名与 env 语义保持不变。

## 6. P2：成本与协作（2026-12-05/06）

- **Stale-read 淘汰**（`context_microcompact.py`）：`read_file(path)` 后同路径被写覆盖 → 旧结果替换为 `[旧工具结果已过期]`；不受最近组/最小节省阈值限制，媒体/错误仍保护。
- **重复结果去重（显式开关）**：`dedupe_duplicates` / env `SAGE_MICROCOMPACT_DEDUPE`（1/true/on/yes）；相同内容旧副本折叠、保留最新；默认关闭，保持既有最近组保护语义。
- **动态记忆预算接线**：`memory_items_for_budget` + `MemoryManager` 直接解读预算（修正"预算+16k 当窗口"的 36% 放大）；legacy producer 注入前按 `ContextBudget.resolve_memory_budget(window, system, history)` 计算，失败回退默认。
- **子代理 handoff**（`backend/orchestration/handoff_context.py`）：规划层级父任务对话的确定性摘要（≤2000 字符、显式"仅供参考"）注入子代理 prompt。
- **Prompt cache 破坏归因**（`backend/chat/prompt_cache_attribution.py`）：比较最近两次主链路 usage（cache_read/cached 跌破上次 50% 视为破坏），原因 `compaction → ttl_expired → history_rewrite → unknown`；`session_summary.cache_attribution` 下发。
- **压缩 telemetry v34**：`compaction_events` 增加 `duration_ms` / `failure_class` / `layer_savings`；`get_compaction_stats` 增加 `avg_duration_ms` / `failure_classes`。

## 7. 配置与环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `SAGE_COMPACT_THRESHOLD` | 历史预算 | 压缩阈值显式覆盖 |
| `SAGE_COMPACT_KEEP_RECENT_TOKENS` | 阈值/5（2k–20k） | 保留区 token 预算 |
| `SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS` | 60000 | 前缀复用摘要输入上限 |
| `SAGE_MICROCOMPACT_DEDUPE` | 关闭 | 重复工具结果去重开关 |
| `SAGE_RUN_CTX_BUDGET_TOKENS` | 窗口派生（100k 回退） | run 级高水位；`0` 仅显式关闭 |
| `SAGE_HISTORY_TOKEN_BUDGET` | 窗口−reserve | 历史截断预算 |
| `SAGE_PROMPT_CACHE_TTL_SECONDS` | 300 | cache 破坏归因的 TTL 判定 |
| `SAGE_MAX_SUMMARY_TRANSCRIPT_CHARS` | 160000 | 摘要 transcript 字符上限 |

## 8. 关键文件

- 预算：`backend/chat/context_budget_model.py`、`context_breakdown.py`
- 压缩管线：`compaction.py`、`compaction_plan.py`、`compaction_floor.py`、`compaction_support.py`、`prepared_compaction.py`、`compaction_breaker.py`、`compaction_guard.py`
- 机械清理：`backend/core/legacy/context_microcompact.py`、`context_first_aid.py`、`backend/chat/tail_demotion.py`、`overflow_recovery.py`、`tool_pairing.py`
- 工具结果：`tool_result_cap.py`、`spill.py`、`tools/read_spill_tool.py`
- 遥测：`compaction_events.py`、`prompt_cache_attribution.py`、`data/migrations/v28_compaction_events.py`、`v34_compaction_telemetry.py`
- 协作：`orchestration/handoff_context.py`、`orchestration/subagent_runner.py`
- 入口：`backend/api/legacy_routes.py`、`chat_session_lifecycle.py`、`backend/core/legacy/agent.py`

## 9. 行为变化与已知限制

- 自动压缩失败从"保持未压缩"改为"写入确定性底座"（fail-open）；手动压缩仍严格报错。
- 去重默认关闭：如需开启，设置 `SAGE_MICROCOMPACT_DEDUPE=1`。
- 全局"surface shadowing"式压缩（replay/rewind 一致性）仍是长期方向，未在 v6–P2 实施。
- 跨回合历史仍不重放工具往返；压缩摘要通过工具上下文渲染缓解信息丢失。
