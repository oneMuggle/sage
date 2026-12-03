# 上下文管理 v5 优化方案

> **日期**: 2026-12-03  
> **分支**: `feat/context-mgmt-v5-optimization`  
> **参考项目**: claw-codes、deepseek-harness、pi、opencode、ZCode、minimax-code

## 背景与目标

sage 当前 5 层渐进压缩管线（v4）已实现 KV cache 复用、per-model 策略、overflow recovery，
但与六个参考项目对比，仍存在以下差距：

1. **摘要无增量更新**：每次压缩全量重新生成，多次压缩后信息衰减严重（pi、opencode 已支持）
2. **无防循环机制**：压缩后模型快速消耗 token 可导致"压缩→生成→再压缩"死循环（ZCode 已解决）
3. **摘要通胀**：多次压缩时"摘要的摘要"可能递归膨胀（claw-codes 已解决）
4. **文件操作上下文丢失**：压缩后不知道之前操作过哪些文件（pi 已实现）
5. **压缩后无健康验证**：压缩可能使会话进入不一致状态（claw-codes 已实现）

**目标**：补齐以上差距，降低 40-60% 摘要 token 成本，消除压缩循环风险。

## 实施步骤

### M1: 增量摘要更新（参考 pi `UPDATE_SUMMARIZATION_PROMPT`）

**文件**: `backend/chat/compaction.py`

- [x] 新增 `build_incremental_prompt(previous_summary, messages)` 函数
      → 实现为 `build_compaction_prompt(messages, previous_summary=...)` 的分支，
      旧摘要以 `<previous-summary>` 标签内联
- [x] `compact_messages` 和 `compact_messages_with_prefix` 增加 `previous_summary: Optional[str]` 参数
- [x] 有 previous_summary 时，将旧摘要作为 `<previous-summary>` 传入，LLM 增量更新
      → prefix 变体改用 `COMPACTION_INSTRUCTION_INCREMENTAL_ZH`（保持 KV cache 前缀不变）

### M2: 扁平化摘要合并防通胀（参考 claw-codes）

**文件**: `backend/chat/compaction.py`

- [x] `continuation_message` 增加多次压缩检测（检查是否已有 `[上下文已压缩]` 前缀）
      → 新增 `extract_previous_summary(messages)`
- [x] 检测到已有压缩摘要时，提取 highlights 直接平铺，不嵌套
      → 旧摘要走 `previous_summary` 增量合并路径；`removed_count` 语义保持不变
      （DB 落盘层依赖它做前缀定位）

### M3: Rapid Refill 防护（参考 ZCode `rapid refill protection`）

**文件**: `backend/chat/compaction.py`、`backend/chat/context_pipeline.py`

- [x] `ContextPipeline` 增加 `_last_compact_at: float` 字段记录上次压缩时间
      → 抽成可复用的 `CompactionGuard`（`backend/chat/compaction.py`）
- [x] `prepare_async` 增加冷却期检查（30 秒内不重复触发 LLM 压缩）
      → 只跳 LLM 摘要层，前面的 microcompact / first_aid / sliding_window 照跑
- [x] 增加连续压缩计数器，超过 3 次记录 warning 并建议开新 session
      → `CompactionGuard.is_looping()`（滑动窗口 300s）
      → 同时接入 `backend/core/legacy/agent.py` 与 `backend/api/chat_session_lifecycle.py`

### M4: 压缩后健康验证（参考 claw-codes `run_session_health_probe`）

**文件**: `backend/chat/compaction.py`

- [x] 新增 `HealthProbe` 数据类（字段：`healthy: bool`、`reason: str`）
- [x] 新增 `post_compaction_validate(messages) -> HealthProbe` 函数
- [x] 检查：消息列表非空、首条 system/assistant 存在、tool_call 配对完整
      → 不健康时 `compact_messages*` 抛 `CompactionError`，绝不返回半成品
      → 切割点改走 `find_balanced_cut`（tool 配对平衡），健康验证兜底

### M5: 文件操作元数据追踪（参考 pi `FileOperations`）

**文件**: `backend/chat/compaction.py`

- [x] 新增 `extract_file_operations(messages) -> FileOperations` 函数
- [x] 从 tool_calls 中提取 `read_file`/`write_file`/`edit_file` 的路径参数
      → `apply_patch` 走 `patches[].file_path`
- [x] 将 `<read-files>` 和 `<modified-files>` 标签附加到摘要末尾
      → 下一轮提取旧摘要时剥离该标签块，避免嵌套

### M6: 测试

**文件**: `backend/tests/unit/chat/test_compaction_v5.py`

- [x] M1 测试：增量摘要 prompt 构造、previous_summary 传递
- [x] M2 测试：扁平化合并、检测已有压缩前缀
- [x] M3 测试：冷却期跳过、连续压缩计数器
- [x] M4 测试：健康验证各检查点
- [x] M5 测试：文件路径提取、标签附加

**验证结果**: 新增 37 条用例全绿；`backend/tests/unit/chat/` + `test_context_pipeline.py` +
`test_chat_auto_compaction.py` 共 294 条全绿；`ruff check` 通过。

### 拆分重构：compaction.py 瘦身至架构棘轮 800 行以内

M1–M6 合入后 `compaction.py` 超 800 行架构棘轮上限，拆出两个支撑模块：

- `backend/chat/compaction_support.py`（327 行）— 消息字段读取 + M4 HealthProbe + M5 FileOperations
- `backend/chat/compaction_guard.py`（118 行）— M3 CompactionGuard + 3 常量

主模块 `compaction.py` 瘦身至 737 行。3 处调用方（`agent.py`、`chat_session_lifecycle.py`、
`context_pipeline.py`）+ 测试文件已重定向到新模块。

## 风险评估

| 风险 | 影响 | 缓解 |
|------|------|------|
| 增量摘要 prompt 格式变化导致旧 provider 不兼容 | 中 | 保留原 `build_compaction_prompt` 作为 fallback |
| 冷却期过长导致真正需要压缩时被跳过 | 低 | 冷却期只跳过 LLM 压缩层，不影响 microcompact |
| 文件路径提取正则误匹配 | 低 | 精确匹配 tool_calls 参数，非内容正则 |

## 参考设计一览

| 项目 | 核心亮点 | 本方案采纳点 |
|------|----------|--------------|
| **ZCode** | Microcompact 双触发 + Rapid Refill 防护 | M3 |
| **pi** | 增量摘要 + 文件操作追踪 | M1、M5 |
| **claw-codes** | 压缩后健康探针 + 扁平化合并防通胀 | M2、M4 |
| **minimax-code** | Usage-Anchored + 三级降级阶梯 | 已部分实现，本轮不新增 |
| **deepseek-harness** | Surface Position Span + Shadow Price | 长期演进，本轮不实施 |
| **opencode** | Context Epoch 快照 | 长期演进，本轮不实施 |
