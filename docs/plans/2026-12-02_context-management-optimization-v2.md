# 上下文管理优化 v2（参考 deepseek-harness）

> 日期：2026-12-02
> 分支：`feat/context-management-optimization-v2`
> 参考：`deepseek-harness` compaction seam / session projections / recallable compaction

## 背景与目标

sage 的上下文管理在 v1 轮（M1–M8 + Spill + MicroCompact）中已建立 5 层渐进压缩管道。
对比 `deepseek-harness` 架构，发现三个可填补的差距：

1. **跨会话记忆检索**：sage 的三层记忆无法让模型主动搜索历史会话
2. **溢出恢复**：provider 返回 context_length_exceeded 时缺少自动压缩+重试路径
3. **Per-model 压缩策略**：压缩参数全局统一，无法按模型窗口精细调优

## 涉及的文件与模块

### 新增文件

| 文件 | 用途 |
|------|------|
| `backend/chat/tools/__init__.py` | 工具包入口 |
| `backend/chat/tools/session_search.py` | 跨会话检索工具（session_search / session_read） |
| `backend/memory/session_summary.py` | 会话摘要索引生成器 |
| `backend/chat/overflow_recovery.py` | 溢出恢复模块 |

### 修改文件

| 文件 | 改动内容 |
|------|----------|
| `backend/chat/context_pipeline.py` | 集成 overflow_recovery 路径；接受 per-model policy |
| `backend/chat/compaction.py` | 新增 `compact_for_overflow()` 激进压缩函数 |
| `backend/model_catalog/context.py` | 新增 `MODEL_COMPACT_POLICIES` 表 |
| `backend/tools/tool_registry.py` | 注册 session_search / session_read 工具 |
| `backend/chat/context_budget.py` | `apply_context_budget` 接受 policy 覆盖 |

## 现状校准（2026-12-02）

对照代码发现：
- `backend/memory/summary.py` (443 行) 与 `session_summaries` 表**已存在**，由 `MemoryConsolidation.compress_working_memory` 写入，由 `MemoryManager.get_context` 读取当前 session 的 latest_ready。但**无跨会话查询**。
- `backend/tools/session_search_tool.py` (101 行) **已实现并已注册**进 `memory` bundle，基于 `MessageSearchIndex` FTS5 做**原始消息**全文检索（返回 120 字符摘要 excerpt）。
- `MessageRepository.get_by_session(session_id, limit, offset)` 提供会话消息分页读取能力。
- **缺失**：① 跨 `session_summaries` 表的搜索（结构化摘要级检索）；② `session_read` 工具（让 LLM 能深入读取某会话的消息原文）。

## 技术方案

### 方案一：跨会话记忆检索（P0）

**现有能力（已实现，不重复造）：**
- `session_search` 工具 — 跨会话原始消息 FTS 检索（`backend/tools/session_search_tool.py`）
- `session_summaries` 表 + `SessionSummaryStore` — 由 consolidation 自动生成结构化摘要

**本轮增量：**
1. 在 `backend/memory/summary.py` 新增 `search_summaries(db, query, project_key=None, limit=5)` — 对 `session_summaries.content` 做 LIKE 搜索，返回 `{session_id, content, created_at_ms, relevance_rank}`。
2. 扩展现有 `SessionSearchTool`：新增 `include_summaries: bool = True` 入参，当启用时在结果前插入摘要匹配项（`type: "summary"`），便于 LLM 区分摘要级与消息级匹配。
3. 新增 `backend/tools/session_read_tool.py`（`session_read` 工具）：分页读取指定会话的消息原文，`MessageRepository.get_by_session(session_id, limit, offset)` 底层，结果带 `role/content/created_at`。

### 方案二：溢出恢复（P1）

**触发条件**：`LLMError.type == LLMErrorType.CONTEXT_OVERFLOW`

**策略**：
1. 立即执行 `overflow_recovery.compact_for_overflow(messages)`：
   - 对历史消息做激进剪枝：工具结果 head 256 + tail 128 chars
   - 从最旧消息开始逐条 shadow，直到压力降至 0.6 * window
   - 保留最近 `retain_ratio=0.10` 的原文（比正常压缩的 0.16 更少）
2. 用压缩后的消息重试原始请求
3. 重试仍 overflow → 降级为 `mechanical_compact()`（drop-oldest）再试一次
4. 最终失败 → 返回用户可读错误

**集成点**：`backend/api/routes/chat.py` 的 LLM 调用外层捕获 `CONTEXT_OVERFLOW`

### 方案三：Per-model 压缩策略（P1）

在 `backend/model_catalog/context.py` 新增策略表：
```python
MODEL_COMPACT_POLICIES: Dict[str, CompactPolicy] = {
    # 小窗口模型：更早压缩，保留更少
    "gpt-4o-mini":       CompactPolicy(threshold_ratio=0.75, retain_ratio=0.12),
    # 大窗口模型：宽松一些
    "claude-sonnet-4-20250514": CompactPolicy(threshold_ratio=0.82, retain_ratio=0.18),
    "gpt-4o":            CompactPolicy(threshold_ratio=0.82, retain_ratio=0.18),
    # 默认（不在表中的模型）
    "_default":           CompactPolicy(threshold_ratio=0.80, retain_ratio=0.16),
}
```

`ContextPipeline.__init__` 接受 `policy: Optional[CompactPolicy]`，覆盖默认的 `threshold_ratio` / `retain_ratio`。调用方（`chat_service.py`）在创建 pipeline 时查表传入。

## 实施步骤

- [x] 步骤 1：新增 `backend/chat/overflow_recovery.py`（P1，独立无依赖）
- [x] 步骤 2：修改 `backend/chat/context_pipeline.py` 集成 overflow recovery
- [x] 步骤 3：新增 `MODEL_COMPACT_POLICIES` 到 `backend/model_catalog/context.py`
- [x] 步骤 4：修改 `ContextPipeline` 接受 per-model policy
- [x] 步骤 5：`backend/memory/summary.py` 与 `session_summaries` 表已存在（2026-08 批次三），无需新增
- [x] 步骤 6a：在 `backend/memory/summary.py` 新增 `search_summaries(db, query, limit)` — 跨会话摘要级检索
- [x] 步骤 6b：扩展 `SessionSearchTool` 的 `include_summaries` 入参
- [x] 步骤 6c：新增 `backend/tools/session_read_tool.py`（`session_read` 工具）
- [x] 步骤 7：`session_search` 已在 `memory` bundle 注册；新增 `session_read` 到同一 bundle
- [x] 步骤 8：补充单元测试（`search_summaries` / `session_read` / `SessionSearchTool.include_summaries` / overflow_recovery / policy）— 53 测试全部通过
- [x] 步骤 9：集成测试（端到端验证压缩+恢复链路）— 62 测试全部通过

## 风险评估

| 风险 | 缓解 |
|------|------|
| session_search 工具增加 context 占用 | 限制 limit≤3，每条摘要 ≤400 字符 |
| overflow recovery 重试增加延迟 | 最多 2 次重试，总超时 30s |
| per-model policy 与用户手动配置冲突 | env/settings 覆盖仍最高优先，policy 是最低优先 |
| session_summary 质量依赖 LLM | 降级到关键词提取（无 LLM 时） |

## 依赖

- 无新增外部依赖
- 复用现有 `episodic memory` FTS 检索、`compaction` 摘要、`tool_pairing` 安全切割
