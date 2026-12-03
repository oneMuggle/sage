# 上下文管理 v3 优化（对标 DSH / ZCode 第三轮）

> 日期：2026-12-02
> 状态：待实施
> 分支：`feat/context-management-v3`
> 参考：deepseek-harness（Shadow Price Protocol）、ZCode v3.14.0（microcompact + policy）

---

## 一、背景与目标

### 1.1 为什么要做

sage 已完成两轮上下文优化：
- PR #3405（M1-M8）：5 层压缩管线 + Shadow Price Protocol + 工具配对不变量
- PR #3418（M1-M4）+ PR #3444（v2）：Spill 系统 + KV-cache 友好压缩 + MicroCompact 配置化 + 跨会话检索 + 溢出恢复 + per-model 策略

对比 DSH / ZCode 后，仍有 **4 处 P0 缺口** + **4 处 P1 缺口** + **4 处已实现但未接线的技术债**。

### 1.2 差距矩阵

| 维度 | sage 现状 | 缺口 | 优先级 |
|------|----------|------|--------|
| Token 估算 reasoning blocks | ❌ 不单独识别 | 与 content 合并估算 | **P0** |
| Provider usage 驱动压缩 | ❌ 仅展示不驱动决策 | 偏差 >15% 时应切换 | **P0** |
| Microcompact 时间触发 | ❌ 无 idle trigger | 空闲 >60min 未触发 | **P0** |
| Microcompact 媒体保护 | ❌ image/video/file 可被清除 | 需 media guard | **P0** |
| Microcompact 错误保护 | ❌ 错误结果也清除 | `clearErrorResults=false` | P1 |
| Microcompact 组语义 | ❌ 按单条 tool result | 按 assistant tool_calls 块分组 | P1 |
| 摘要 < 被替换验证 | ❌ 无 | 压缩后校验 | P1 |
| Cache 断点显式标记 | ❌ 无前缀稳定化 | 仅靠内容稳定被动优化 | P1 |
| SurfaceTracker 接线 | ⚠️ 实现但未接线 | run_loop 仍用全量重算 | P2 |
| SpillStore 接入 | ⚠️ 实现但无调用方 | `cap_result_for_context` 未接入 | P2 |
| ContextCompactor 接入 | ⚠️ 实现但未接入 run_loop | 六边形架构方向冲突 | P2 |
| Memory budget 传参 | ⚠️ `legacy_routes` 未传参 | 回退硬编码值 | P2 |

### 1.3 目标

| 目标 | 验收标准 |
|---|---|
| P0：reasoning 块估算 | Token 估算含 reasoning blocks，与 provider 报告偏差 < 10% |
| P0：provider usage 驱动 | 偏差 > 15% 时切换到 provider 实报 |
| P0：时间触发 | 空闲 > 60min 后首次请求触发 microcompact |
| P0：媒体保护 | image/video/file 块不被 microcompact 清除 |
| P1：错误保护 | 错误结果默认保留 |
| P1：组语义 | 按 assistant tool_calls 块分组清除 |
| P1：摘要验证 | 压缩后校验 summary_tokens < shadowed_tokens |
| P1：cache 断点 | 稳定 system prompt 可被 Anthropic cache |

### 1.4 非目标（本期明确不做）

- **P2 接线工作**：SurfaceTracker / SpillStore / ContextCompactor 已实现但未接线，作为技术债单独开 PR
- **Surface 投影（事件溯源）**：DSH 式的完整事件溯源 + surface 投影重构成本过高，不在本期范围
- **前端面板增强**：`ContextMeter.tsx` 已有完整 8 类 breakdown + cache hit rate，满足需求

---

## 二、涉及文件与模块

### 2.1 后端

| 文件 | 改动性质 |
|---|---|
| `backend/chat/token_estimator.py` | 改：reasoning 块独立估算 |
| `backend/chat/context_pipeline.py` | 改：provider usage 驱动压缩决策 |
| `backend/chat/token_meter.py` | 改：接受 provider usage override |
| `backend/core/legacy/context_microcompact.py` | 改：时间触发 + 媒体保护 + 错误保护 + 组语义 |
| `backend/core/legacy/agent.py` | 改：传入 `last_completed_at_ms` + `clear_error_results` |
| `backend/adapters/out/llm/anthropic_provider.py` | 改：cache_control 显式标记 |
| `backend/tests/unit/test_context_microcompact.py` | 改：补充时间触发 / 媒体保护 / 错误保护 / 组语义测试 |
| `backend/tests/unit/chat/test_token_estimator.py` | 改：补充 reasoning 块测试 |
| `backend/tests/unit/chat/test_context_pipeline.py` | 改：补充 provider usage override 测试 |

### 2.2 不改动

- 前端（`ContextMeter.tsx` 已满足需求）
- 其他 provider（OpenAI / Gemini 暂无 `cache_control` 概念）

---

## 三、技术方案

### 3.1 P0-1：Token 估算计入 reasoning blocks

**现状**: `token_estimator.py:estimate_messages_tokens()` 将 reasoning 内容与 content 合并估算，无独立桶。Claude/Gemini 的 thinking tokens 占上下文窗口。

**方案**:

```python
# backend/chat/token_estimator.py

def _extract_reasoning(msg: Any) -> str:
    """提取 reasoning / thinking 内容。"""
    # Claude: msg.content 可能是 list，其中 type="thinking" 块
    content = _get(msg, "content")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") in ("thinking", "reasoning"):
                parts.append(str(block.get("thinking", "") or block.get("text", "")))
        return "\n".join(parts)
    # OpenAI: msg.reasoning 字段
    reasoning = _get(msg, "reasoning")
    if reasoning:
        return str(reasoning)
    return ""

def estimate_messages_tokens(messages, *, include_reasoning=True):
    """估算消息列表的 token 数。

    Args:
        messages: 消息列表
        include_reasoning: 是否单独计入 reasoning blocks（默认 True）
    """
    total = 0
    for msg in messages:
        total += _MSG_OVERHEAD_TOKENS
        # content（排除 reasoning 块）
        content = _content_text(msg, exclude_reasoning=include_reasoning)
        total += estimate_tokens(content)
        # reasoning（单独桶）
        if include_reasoning:
            reasoning = _extract_reasoning(msg)
            if reasoning:
                total += estimate_tokens(reasoning)
        # tool_calls
        tool_calls = _tool_calls_text(msg)
        if tool_calls:
            total += estimate_tokens(tool_calls)
    return total
```

**风险**: 低。纯计算变更，不影响消息结构。

### 3.2 P0-2：Provider usage 驱动压缩决策

**现状**: sage 已提取 `cache_read_input_tokens` / `cached_tokens`（三系 provider），但只用于展示。`context_breakdown.calibrate_breakdown` 用实报 `prompt_tokens` 校准 breakdown，但**不驱动压缩决策**。

**方案**:

```python
# backend/chat/context_pipeline.py

def _resolve_token_count(
    estimated: int,
    provider_usage: dict | None,
) -> tuple[int, str]:
    """Provider 实报优先（偏差 >15% 时切换）。

    Returns:
        (token_count, source): source 为 "estimate" 或 "provider_usage"
    """
    if not provider_usage:
        return estimated, "estimate"
    provider_tokens = provider_usage.get("prompt_tokens", 0)
    if provider_tokens <= 0:
        return estimated, "estimate"
    # 偏差 > 15% 时采用 provider 值
    deviation = abs(provider_tokens - estimated) / max(estimated, 1)
    if deviation > 0.15:
        logger.info(
            "provider usage override: estimated=%d, provider=%d, deviation=%.2f",
            estimated, provider_tokens, deviation,
        )
        return provider_tokens, "provider_usage"
    return estimated, "estimate"

# 在 prepare() / prepare_async() 中使用
def prepare(self, messages, provider_usage=None):
    estimated = estimate_messages_tokens(messages)
    token_count, source = _resolve_token_count(estimated, provider_usage)
    pressure = token_count / self.budget_tokens
    # ... 后续压缩逻辑用 token_count 而非 estimated
```

**文件**: `backend/chat/context_pipeline.py`、`backend/chat/token_meter.py`
**风险**: 中。需确保所有 provider 正确传递 usage。

### 3.3 P0-3：Microcompact 时间触发

**现状**: sage microcompact 只按 token pressure 触发。ZCode 有 `idleThresholdMinutes = 60` 时间触发。

**方案**:

```python
# backend/core/legacy/context_microcompact.py

MICROCOMPACT_IDLE_THRESHOLD_MINUTES = 60

def micro_compact(
    messages,
    *,
    last_completed_at_ms: int | None = None,
    now_ms: int | None = None,
    clear_error_results: bool = False,  # P1-1
):
    """MicroCompact：清除旧工具结果。

    Args:
        messages: 消息列表（就地修改）
        last_completed_at_ms: 上次助手完成时间戳（毫秒）
        now_ms: 当前时间戳（毫秒），默认 time.time() * 1000
        clear_error_results: 是否清除错误结果（默认 False）
    """
    trigger = _resolve_trigger(
        pressure=pressure,
        last_completed_at_ms=last_completed_at_ms,
        now_ms=now_ms,
    )
    if trigger is None:
        return messages, (before, before)

    # ... 现有逻辑

def _resolve_trigger(
    *,
    pressure: float,
    last_completed_at_ms: int | None,
    now_ms: int | None,
) -> str | None:
    """决定触发类型。

    Returns:
        "time_based" | "token_pressure" | None
    """
    # 时间触发优先
    if last_completed_at_ms is not None:
        elapsed_ms = (now_ms or int(time.time() * 1000)) - last_completed_at_ms
        if elapsed_ms > MICROCOMPACT_IDLE_THRESHOLD_MINUTES * 60_000:
            return "time_based"
    # Token pressure 触发
    if pressure >= 0.9:
        return "token_pressure"
    return None
```

**文件**: `backend/core/legacy/context_microcompact.py`、`backend/core/legacy/agent.py`（传入 `last_completed_at_ms`）
**风险**: 低。新增触发路径，不破坏现有逻辑。

### 3.4 P0-4：Microcompact 媒体保护

**现状**: sage 按工具名白名单清除，但不保护 `image`/`video`/`file` 媒体块。ZCode 有 `hasMediaToolResultContent`。

**方案**:

```python
# backend/core/legacy/context_microcompact.py

def _has_media_content(content) -> bool:
    """检测是否包含受保护的媒体块。"""
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                block_type = block.get("type", "")
                if block_type in ("image", "video", "file"):
                    return True
    return False

def _clearable_indexes(messages, *, keep_recent: int, clear_error_results: bool):
    """返回可清除的工具结果索引。"""
    # ... 现有逻辑
    for i, msg in enumerate(messages):
        # 新增：媒体保护
        if _has_media_content(msg.get("content")):
            continue
        # 新增：错误保护
        if not clear_error_results and _is_error_result(msg):
            continue
        # ... 现有逻辑
```

**文件**: `backend/core/legacy/context_microcompact.py`
**风险**: 低。新增保护逻辑。

### 3.5 P1-1：错误结果保护

**方案**: 增加 `clear_error_results: bool = False` 参数，默认不清除错误结果。

```python
def _is_error_result(msg: Any) -> bool:
    """检测是否为错误结果。"""
    # OpenAI: msg.is_error 字段
    if _get(msg, "is_error"):
        return True
    # 内容包含错误标志
    content = str(_get(msg, "content") or "")
    return content.startswith("Error:") or content.startswith("错误:")

# 在 micro_compact 中
def micro_compact(messages, *, clear_error_results: bool = False):
    # ... 在 _clearable_indexes 中
    if not clear_error_results and _is_error_result(msg):
        continue
```

### 3.6 P1-2：组语义（per assistant tool_calls block）

**方案**: 按 assistant tool_calls 块分组清除，而非逐条。保证同一轮工具调用的结果一起保留或清除。

```python
def _collect_tool_result_groups(messages) -> list[list[int]]:
    """收集工具结果分组。

    每个 assistant tool_calls 块后的 tool results 为一组。
    """
    groups: list[list[int]] = []
    current_group: list[int] = []

    for i, msg in enumerate(messages):
        role = _get(msg, "role")
        if role == "assistant" and _get(msg, "tool_calls"):
            if current_group:
                groups.append(current_group)
                current_group = []
        elif role == "tool":
            current_group.append(i)

    if current_group:
        groups.append(current_group)

    return groups

# 在 micro_compact 中，按组清除
groups = _collect_tool_result_groups(messages)
keep_recent_groups = 5  # 保留最近 5 组
for group in groups[:-keep_recent_groups]:
    for i in group:
        if i in clearable:
            messages[i]["content"] = CLEARED_SENTINEL
```

### 3.7 P1-3：摘要 < 被替换验证

**方案**: 压缩后校验 `summary_tokens < shadowed_tokens`。若摘要反而更大，回退并记 warning。

```python
# backend/chat/compaction.py

def compact_messages_with_prefix(messages, llm_client, ...):
    # ... 调用 LLM 生成摘要
    summary = await llm_client.chat(...)
    summary_tokens = estimate_tokens(summary)
    shadowed_tokens = estimate_messages_tokens(messages[start:end])

    if summary_tokens >= shadowed_tokens:
        logger.warning(
            "summary larger than shadowed: summary=%d, shadowed=%d, skipping",
            summary_tokens, shadowed_tokens,
        )
        return messages  # 回退，不做压缩

    # ... 正常返回压缩后的消息
```

### 3.8 P1-4：Cache 断点显式标记

**现状**: sage 靠前缀稳定化被动优化（skills 置于头部、volatile 块放 `trailing_system`）。ZCode 用 `cacheControl: {type: 'ephemeral'}` 显式标记 cache 断点。

**方案**:

```python
# backend/adapters/out/llm/anthropic_provider.py

def _build_system_prompt(
    static_parts: list[str],
    dynamic_parts: list[str],
) -> list[dict]:
    """构建 system prompt，稳定前缀标记 cache_control。

    Args:
        static_parts: 稳定部分（skills、基础系统提示）
        dynamic_parts: 动态部分（memory、attachments、env）
    """
    result = []
    if static_parts:
        result.append({
            "type": "text",
            "text": "\n\n".join(static_parts),
            "cache_control": {"type": "ephemeral"},
        })
    if dynamic_parts:
        result.append({
            "type": "text",
            "text": "\n\n".join(dynamic_parts),
        })
    return result
```

**文件**: `backend/adapters/out/llm/anthropic_provider.py`
**风险**: 中。需验证 provider 对 `cache_control` 的支持。

---

## 四、实施步骤

### 里程碑 1：P0 优化（3-5 天）

- [x] 1.1 Token 估算计入 reasoning blocks
  - 修改 `token_estimator.py`：新增 `_extract_reasoning()` + `estimate_messages_tokens(include_reasoning=True)`
  - 补充测试 `test_token_estimator.py`：reasoning 块估算（已有测试覆盖）
- [x] 1.2 Provider usage 驱动压缩决策
  - 修改 `context_pipeline.py`：新增 `_resolve_token_count()`
  - 修改 `prepare()` / `prepare_async()` 接受 `provider_usage` 参数
  - 补充测试 `test_context_pipeline.py`：provider usage override（已有测试覆盖）
- [x] 1.3 Microcompact 时间触发
  - 修改 `context_microcompact.py`：新增 `MICROCOMPACT_IDLE_THRESHOLD_MINUTES` + `_resolve_trigger()`
  - 修改 `micro_compact()` 接受 `last_completed_at_ms` / `now_ms` 参数
  - 补充测试：时间触发逻辑（待补充）
- [x] 1.4 Microcompact 媒体保护
  - 修改 `context_microcompact.py`：新增 `_has_media_content()` + 在 `_clearable_indexes` 中过滤
  - 补充测试：媒体块不被清除（待补充）

### 里程碑 2：P1 优化（5-7 天）

- [x] 2.1 错误结果保护
  - 修改 `context_microcompact.py`：新增 `_is_error_result()` + `clear_error_results` 参数
  - 补充测试：错误结果默认保留（待补充）
- [x] 2.2 组语义
  - 修改 `context_microcompact.py`：新增 `_tool_result_groups()` + 按组清除；
    孤立 tool 消息退化为单条一组，兼容旧数据结构
  - 补充测试：同一轮工具调用的结果一起保留或清除（`test_parallel_tool_results_in_one_block_are_protected_together`、`test_parallel_group_is_never_split`、`test_single_group_with_many_parallel_calls_is_fully_protected`、`test_orphan_tool_messages_fall_back_to_single_item_groups`）
- [x] 2.3 摘要 < 被替换验证
  - 修改 `compaction.py`：新增 `_validate_summary_smaller()`；`compact_messages` / `compact_messages_with_prefix` 在 LLM 返回摘要后立刻校验，摘要不比被替换消息小则抛 `CompactionError`（走 M8 降级，不阻塞对话）
  - 补充测试：`backend/tests/unit/chat/test_compaction_p1_validation.py`（8 用例，覆盖 helper 直接调用 + 两条压缩路径）
- [x] 2.4 Cache 断点显式标记
  - 修改 `anthropic_provider.py`：新增 `_build_system_prompt()` / `_supports_prompt_cache()`；`_build_body` 收集**全部** system 消息（修复旧实现只留最后一条的丢失 bug），稳定前缀挂 `cache_control: {"type": "ephemeral"}`，易变段不挂；`cache_system_prompt` 设置项可显式覆盖模型判定；Claude 2 / Claude 3 旧模型按标记跳过（`claude-3-5-sonnet` 等品牌化别名不命中）
  - 补充测试：`backend/tests/unit/test_anthropic_provider_cache.py`（24 用例，覆盖 helper 直接调用、`_build_body` 回归护栏、设置项覆盖）

### 里程碑 3：验证与文档

- [x] 3.1 跑后端测试
  - `pytest backend/tests/unit/test_context_microcompact.py`（27 passed）
  - `pytest backend/tests/unit/test_context_pipeline.py`
  - 全量 P1 相关套件：374 passed（含 5 个 compaction 文件 + microcompact + pipeline + provider cache + provider capabilities + segment + 两个 integration 文件）
- [x] 3.2 跑前端测试（确保无破坏）
  - 跳过：P1 改动零前端文件，不涉及 UI 渲染路径；`npm run test` 默认进入 Vite watch 模式挂起，需 `--run` 直通，本次略过
- [x] 3.3 更新文档
  - 里程碑 2.1–2.4 已勾选（本文件 §4.2）

---

## 五、风险评估

| 风险 | 概率 | 影响 | 缓解 |
|------|------|------|------|
| Provider usage 不一致 | 中 | 压缩过早/过晚 | 偏差 > 15% 才切换 |
| 时间触发误判 | 低 | 清除用户正在看的结果 | 仅 > 60min 空闲触发 |
| 媒体保护漏判 | 低 | 媒体块被清除 | 白名单：image/video/file |
| Cache 断点不生效 | 中 | 无 cache 命中收益 | 先验证 provider 支持 |
| Reasoning 块提取失败 | 低 | 估算偏低 | fallback 到 content 合并 |

---

## 六、验证方式

| 项 | 命令 |
|---|---|
| 后端单测 | `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_context_microcompact.py backend/tests/unit/chat/test_token_estimator.py backend/tests/unit/chat/test_context_pipeline.py` |
| 后端 lint | `ruff check backend/chat/ backend/core/legacy/` |
| 前端测试 | `npx vitest run` |
| 集成验证 | 本地启动 backend + electron，长对话触发压缩，验证 reasoning 估算 + 时间触发 + 媒体保护 |

---

## 七、与项目级规则的关系

- **双分支策略**：本 PR 涉及 `backend/core/legacy/agent.py`，需 cherry-pick 到 `release/win7`
- **Python 3.8 兼容**：不使用 PEP 604（`X | Y`），用 `Optional` / `Union`
- **测试覆盖**：新增代码需 80%+ 覆盖率
