# Sage 上下文管理优化方案

> 参考：`/home/fz/project/deepseek-harness` 的上下文管理机制
> 日期：2026-11-30
> 状态：实施完成（M1-M8 全部完成）
> 分支：`feat/context-mgmt-optimization`

---

## 一、背景与目标

### 1.1 当前问题摘要

Sage 的上下文管理经过多轮迭代，存在以下结构性问题：

| 问题类别 | 现状 | 影响 |
|----------|------|------|
| Token 估算精度 | 粗糙启发式（中文 1字=1tok，英文 4字符=1tok），与实际 tokenizer 有系统性偏差 | 预算决策失准，大窗口模型利用率低 |
| 压缩策略碎片化 | 5 个独立压缩层散布在 `core/legacy` 和 `application/services`，触发条件各异 | 层间交互难预测，维护成本高 |
| 历史截断结构性风险 | `truncate_history` 不修复 tool_calls/tool 配对，带 tool_calls 的 assistant 行直接丢弃 | 工具调用历史在 LLM 视角丢失 |
| 记忆注入无动态预算 | 固定 3 条/类、100 字符截断，不随模型窗口调整 | 小窗口浪费、大窗口饥饿 |
| 压缩成本无控制 | 每次压缩一次 LLM 调用，失败直接抛异常 | 额外 token 消耗，无降级兜底 |
| 未知模型窗口过保守 | 未知模型回退 4096 tokens | 128K+ 模型被严重浪费 |

### 1.2 目标

- 引入 deepseek-harness 已验证的有效机制（tool-pairing、两阶段压缩、KV cache 复用）
- 统一压缩编排，消除 `core/legacy` 与 `application/services` 的方向冲突
- 提升 token 估算精度，引入真实 tokenizer 或校准启发式
- 动态记忆预算，让记忆注入量随窗口大小自适应

---

## 二、参考项目核心机制分析

### 2.1 deepseek-harness 上下文管理架构

```
┌─────────────────────────────────────────────────────────┐
│                       Agent Loop                         │
│  ┌──────────────────────────────────────────────────┐   │
│  │  Token Meter (O(1) shadow price protocol)         │   │
│  │  - surface-projection: 增量跟踪，无需每次重算     │   │
│  │  - usage-projection: 基于 provider 反馈校准       │   │
│  └──────────────────────────────────────────────────┘   │
│                           │                              │
│  ┌──────────────────────────────────────────────────┐   │
│  │  Compaction Engine (threshold + retain)           │   │
│  │  - thresholdRatio: 0.8（80% 触发）               │   │
│  │  - retainRatio: 0.16（保留 16% 最近上下文）       │   │
│  │                                                    │  │
│  │  Phase 1: Tool Result Pruner（model-free）        │   │
│  │  - thresholdChars: 50000                          │   │
│  │  - head: 10000 + tail: 10000 + PRUNE_MARKER      │   │
│  │                                                    │   │
│  │  Phase 2: LLM Summarizer（KV cache reuse）        │   │
│  │  - replay conversation prefix → warm cache        │   │
│  │  - structured checkpoint output                   │   │
│  └──────────────────────────────────────────────────┘   │
│                           │                              │
│  ┌──────────────────────────────────────────────────┐   │
│  │  Tool-Pairing Balance                             │   │
│  │  - 保证压缩不拆分 tool_call ↔ tool_result 对     │   │
│  │  - 在 retainTokens 边界后调整到平衡切割点         │   │
│  └──────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────┘
```

### 2.2 关键设计决策

**Shadow Price Protocol（O(1) 表面 token 跟踪）**

deepseek-harness 不用每次全量重算 surface tokens，而是在 compaction 事件时"声称"（claim）一个 token 数，后续 replacement 时消费该 claim，差值即增量。这是 O(1) 操作。

**Tool-Pairing Balance（工具配对平衡）**

```typescript
// 从保留边界向前找，直到 tool pairing 平衡
while (keepFromIdx > 0) {
  if (toolPairingBalancedBefore(session, surfaceNodes[keepFromIdx]!)) break
  keepFromIdx -= 1
}
```

保证切割点不在未完成的 tool call 序列中间。

**KV Cache Reuse（缓存复用）**

摘要 prompt 复用对话自身前缀（system + tools + messages），让 provider 的 KV cache 命中，避免重新编码整个对话。

---

## 三、Sage 现状架构

### 3.1 当前压缩层分布

```
Layer 0: context_budget.py      注入上下文预算（system prompt 内各块截断）
Layer 1: context_microcompact   工具结果微压缩（白名单工具旧结果 → 哨兵串）
Layer 1.5: context_first_aid   LLM 400/413 overflow 就地机械压缩
Layer 2: context_compactor     Sliding Window（保留 12 条，超长截断到 800 字符）
Layer 3: compaction.py         LLM Summary（可选，失败直接 CompactionError）
```

**架构方向冲突：**
- Layer 0/3 在 `backend/chat/`（正确方向）
- Layer 1/1.5 在 `backend/core/legacy/`（遗留方向，应是过渡）
- Layer 2 在 `backend/application/services/`（服务层，位置尴尬）

### 3.2 Token 估算现状

```python
# backend/memory/working.py - 全系统唯一口径
def estimate_tokens(text: str) -> int:
    chinese_chars = sum(1 for c in text if "一" <= c <= "鿿")
    other_chars = len(text) - chinese_chars
    return chinese_chars + other_chars // 4
```

**已知问题：**
- 中文高估（实际 ~0.6-0.8 tok/字，当前 1.0）
- 英文粗略（实际随词表变化，固定 4 字符/tok 误差大）
- `context_first_aid.py`、`context_compactor.py` 内联了同一公式副本

### 3.3 历史截断现状

```python
# backend/chat/history_context.py - truncate_history
# 从最旧开始丢弃，不做 tool pairing 修复
```

`db_rows_to_history` 显式跳过带 `tool_calls` 的 assistant 行，工具调用历史在 LLM 视角完全丢失。

---

## 四、优化方案（分阶段）

### M1：统一压缩编排器（优先级 P0，1-2 周）✅ 已完成

**目标：** 将分散的 5 个压缩层整合为单一的 `ContextPipeline`，明确触发条件和优先级。

**新增文件：** `backend/chat/context_pipeline.py` ✅

```python
class ContextPipeline:
    """统一上下文编排，替代分散的压缩层。

    触发顺序（由轻到重）：
    1. inject_budget    - system prompt 内各块按优先级截断（零 LLM 调用）
    2. microcompact     - 旧工具结果替换为哨兵（零 LLM 调用）
    3. first_aid        - overflow 400/413 时的就地压缩（零 LLM 调用）
    4. sliding_window   - 保留最近 N 条，超长截断内容（零 LLM 调用）
    5. llm_compact      - LLM 摘要（有 LLM 调用，失败降级到 step 4）

    每个步骤完成后检查 pressure，低于 threshold 即停止。
    """

    def __init__(self, *, threshold_ratio: float = 0.8, retain_ratio: float = 0.16):
        self.threshold_ratio = threshold_ratio
        self.retain_ratio = retain_ratio

    def prepare(self, request_messages, context_window, *, on_overflow=False):
        ...
```

**迁移路径：**
- `context_budget.py` → `ContextPipeline.inject_budget`（保持逻辑不变）
- `context_microcompact.py` → `ContextPipeline.microcompact`（保持逻辑不变）
- `context_first_aid.py` → `ContextPipeline.first_aid`（保持逻辑不变）
- `context_compactor.py` Layer 2 → `ContextPipeline.sliding_window`
- `compaction.py` → `ContextPipeline.llm_compact`（增加失败降级）

**废弃：** `core/legacy/context_microcompact.py`、`core/legacy/context_first_aid.py`（逻辑迁移后删除）

---

### M2：Tool-Pairing 安全截断（优先级 P0，1 周）✅ 已完成

**目标：** 保证任何截断/压缩操作不拆分 `tool_calls ↔ tool` 配对。

**新增文件：** `backend/chat/tool_pairing.py` ✅

```python
from dataclasses import dataclass

@dataclass
class PairingBalance:
    """跟踪 tool call 未配对数量。"""
    pending: int = 0  # 已发出但未收到结果的 tool call 数

    def delta(self, message) -> int:
        if message.role == "assistant" and message.tool_calls:
            return len(message.tool_calls)
        if message.role == "tool":
            return -1
        return 0

def find_balanced_cut(messages, min_keep_from: int) -> int:
    """从 min_keep_from 向前找，直到 pairing 平衡。

    返回实际切割点（>= min_keep_from）。
    若无法平衡（整个序列都不平衡），返回 len(messages)（不截断）。
    """
    # 从 min_keep_from 向前扫描，累计 pending
    # 当 pending == 0 时即为平衡切割点
    ...
```

**接入点：**
- `truncate_history` 截断后调用 `find_balanced_cut` 调整切割点
- `ContextPipeline.sliding_window` 保留窗口起点调整
- `ContextPipeline.llm_compact` 保留消息起点调整

**附带修复：** `db_rows_to_history` 不应跳过带 `tool_calls` 的 assistant 行，而应保留完整的 assistant(tool_calls) + tool 序列。

---

### M3：Token 估算精度升级（优先级 P1，1 周）✅ 已完成

**目标：** 将启发式估算误差从 ±30% 降到 ±10% 以内。

**方案选项：**

| 方案 | 精度 | 成本 | 依赖 |
|------|------|------|------|
| A: tiktoken 集成 | ±2% | 每估计 ~1ms | `tiktoken` 包（~2MB） |
| B: 校准启发式 | ±10% | 零依赖 | 无 |
| C: 混合方案 | ±5% | tiktoken 首次加载 ~200ms | `tiktoken` 包 |

**推荐方案 C：混合方案** ✅ 已实现

```python
# backend/chat/token_estimator.py（新）✅
import tiktoken

_encoder = None

def _get_encoder():
    global _encoder
    if _encoder is None:
        _encoder = tiktoken.get_encoding("cl100k_base")
    return _encoder

def estimate_tokens(text: str, *, precise: bool = False) -> int:
    """precise=True 用 tiktoken（±2%），否则用校准启发式（±10%）。

    预算决策（compact/truncate）用 precise=False（快）。
    最终请求前校验用 precise=True（准）。
    """
    if precise:
        return len(_get_encoder().encode(text))
    return _calibrated_heuristic(text)

def _calibrated_heuristic(text: str) -> int:
    # 校准后的中英混合估算
    chinese_chars = sum(1 for c in text if "一" <= c <= "鿿")
    other_chars = len(text) - chinese_chars
    # 中文：0.7 tok/字（校准后），英文：3.5 字符/tok（校准后）
    return int(chinese_chars * 0.7 + other_chars / 3.5)
```

**统一入口：** 所有模块（`working.py`、`context_budget.py`、`context_pipeline.py` 等）改为从 `token_estimator` 导入，消除重复内联。

**tiktoken 依赖：** 加入 `backend/requirements.txt`，约 2MB，可接受。

---

### M4：Shadow Price Protocol（优先级 P1，1 周）✅ 已完成

**目标：** 避免每次请求前全量重算 surface tokens，实现 O(1) 增量跟踪。

**新增文件：** `backend/chat/surface_tracker.py` ✅

```python
from dataclasses import dataclass, field
from typing import Optional

@dataclass
class ShadowClaim:
    """Compaction 事件产生的 token 声称。"""
    start_seq: int   # 被压缩的第一条消息 seq
    end_seq: int     # 被压缩的最后一条消息 seq
    tokens: int      # 被压缩内容的 token 数

@dataclass
class SurfaceTracker:
    """O(1) 表面 token 增量跟踪。

    原理：compaction 时记录 claim（被压缩的 token 数），
    后续 replacement 时消费 claim，差值即 net delta。
    无需遍历消息列表重算。
    """
    surface_tokens: int = 0
    claim: Optional[ShadowClaim] = None

    def on_compaction(self, start_seq, end_seq, removed_tokens, summary_tokens):
        """压缩发生：记录 claim = removed - summary（节省的 token 数）。"""
        self.claim = ShadowClaim(start_seq, end_seq, removed_tokens - summary_tokens)

    def on_replacement(self, start_seq, end_seq, new_tokens):
        """替换发生：消费 claim，更新 surface_tokens。"""
        if self.claim and self.claim.start_seq == start_seq and self.claim.end_seq == end_seq:
            self.surface_tokens += new_tokens - self.claim.tokens
            self.claim = None
        else:
            self.surface_tokens = new_tokens

    def add(self, tokens: int):
        """新消息追加。"""
        self.surface_tokens += tokens
```

**接入点：** `ContextPipeline` 在每次压缩/替换/追加时调用 tracker，请求前直接读 `tracker.surface_tokens` 判断 pressure。

---

### M5：动态记忆预算（优先级 P1，1 周）✅ 已完成

**目标：** 记忆注入量随模型窗口大小动态调整。

**当前问题：**
```python
# backend/memory/manager.py - get_context
# 硬编码：每类 3 条，截断到 100 字符
episodic_memories = memories[:3]   # 固定
semantic_memories = memories[:3]   # 固定
preview = content[:100]            # 固定
```

**新方案：** ✅ 已实现
```python
# backend/chat/memory_budget.py（新）✅

def compute_memory_budget(context_window, system_prompt_tokens, history_tokens) -> int:
    """动态计算记忆注入预算。

    分配策略：
    - system prompt: 固定（必须）
    - history: 优先保障（至少 50% 剩余窗口）
    - memory: 剩余空间的 60%（留 40% 给输出）
    """
    remaining = context_window - system_prompt_tokens - history_tokens
    memory_budget = max(500, int(remaining * 0.6 * 0.4))   # 下限 500 tokens
    return memory_budget

def allocate_memory_items(budget_tokens, candidates):
    """在预算内按 importance 排序填充，直到超预算。"""
    sorted_candidates = sorted(candidates, key=lambda m: m.importance, reverse=True)
    result, used = [], 0
    for item in sorted_candidates:
        item_tokens = estimate_tokens(item.content[:500])
        if used + item_tokens > budget_tokens:
            break
        result.append(item)
        used += item_tokens
    return result
```

**接入点：** `MemoryManager.get_context` 接收 `memory_budget` 参数，替代硬编码 3 条。

---

### M6：KV Cache 复用压缩调用（优先级 P2，0.5 周）✅ 已完成

**目标：** 压缩 LLM 调用复用对话前缀的 KV cache，减少压缩调用延迟和成本。

**当前问题：** `compact_messages` 单独构造摘要 prompt，与原始对话无 token 重叠，provider 必须重新编码整个对话。

**方案：** 摘要调用时，先重放原始对话前缀（system + tools + messages），再追加压缩指令，让 provider 的 KV cache 命中。

```python
# backend/chat/compaction.py - compact_messages 改造

async def compact_messages_with_cache_reuse(messages, llm_client, *, retain_count=6):
    """复用对话前缀的 KV cache 做摘要。"""
    compact_instruction = {
        "role": "user",
        "content": COMPACTION_INSTRUCTION_ZH,
    }
    # provider 会 cache 前缀，只编码最后一条新消息
    summary_messages = [*messages, compact_instruction]
    response = await llm_client.chat(summary_messages)
    return response.content
```

**效果：** 对于长对话（>10K tokens），压缩调用延迟可降低 30-50%（省去前缀重编码）。

**前提：** 需要 LLM client 支持 cache control header（OpenAI/Anthropic 均支持）。

---

### M7：未知模型窗口自动探测（优先级 P2，0.5 周）✅ 已完成

**目标：** 未知模型不再保守回退 4096，而是通过 provider 响应动态探测。

**方案：**
```python
# backend/model_catalog/context.py - 改造 effective_window

async def detect_context_window(model, llm_client) -> Optional[int]:
    """通过 provider 响应头/元数据探测实际上下文窗口。

    OpenAI: /v1/models 端点含 context_length 字段
    Anthropic: 响应头 anthropic-max-prompt-tokens 可直接读
    结果缓存到 model catalog，下次直接使用。
    """
    ...
```

**简化版：** 维护一张常见未知模型的窗口映射表（从 LLM provider 文档定期更新），比硬编码 4096 更合理。

---

### M8：压缩失败降级（优先级 P2，0.5 周）✅ 已完成

**目标：** LLM 摘要失败时不再直接抛 `CompactionError`，而是降级到机械压缩。

**当前问题：**
```python
# backend/chat/compaction.py
if summary_response is None:
    raise CompactionError("摘要 LLM 调用失败")   # 直接失败
```

**方案：** ✅ 已实现（`compact_with_fallback` + `mechanical_compact` 追加到 compaction.py）
```python
async def compact_with_fallback(messages, llm_client, *, retain_count=6):
    try:
        return await compact_messages(messages, llm_client, retain_count=retain_count)
    except CompactionError:
        # 降级：机械截断（保留最近 retain_count 条，旧消息直接丢弃）
        return mechanical_compact(messages, retain_count=retain_count)

def mechanical_compact(messages, retain_count):
    """零 LLM 调用的机械压缩。"""
    retained = messages[-retain_count:]
    return [{"role": "user", "content": "[上下文已机械截断，前序对话已省略]"}, *retained]
```

---

## 五、实施优先级与里程碑

| 阶段 | 任务 | 优先级 | 预估工期 | 依赖 |
|------|------|--------|----------|------|
| M1 | 统一压缩编排器 `ContextPipeline` | P0 | 1-2 周 | 无 |
| M2 | Tool-Pairing 安全截断 | P0 | 1 周 | M1（接入点） |
| M3 | Token 估算升级（tiktoken 集成） | P1 | 1 周 | 无 |
| M4 | Shadow Price Protocol | P1 | 1 周 | M1 |
| M5 | 动态记忆预算 | P1 | 1 周 | 无 |
| M6 | KV Cache 复用压缩调用 | P2 | 0.5 周 | M1 |
| M7 | 未知模型窗口探测 | P2 | 0.5 周 | 无 |
| M8 | 压缩失败降级 | P2 | 0.5 周 | M1 |

**总预估：** 6-8 周（单人）

---

## 六、风险评估

| 风险 | 等级 | 缓解 |
|------|------|------|
| tiktoken 与现有 Python 版本兼容性 | 低 | 先验证 `sage-backend` 环境可安装 |
| M1 迁移引入回归（压缩行为变化） | 中 | 迁移期间保留旧模块，双轨运行 1 周 |
| Shadow Price Protocol 实现复杂度高于预期 | 中 | M4 可延后，先用 M1 的全量重算兜底 |
| tool-pairing 修复改变现有 LLM 行为 | 低 | 保留完整 tool 序列是更正确的行为 |
| KV cache 复用依赖 provider 支持 | 低 | 检测不支持时降级到现有行为 |

---

## 七、关键文件路径（改造后）

```
backend/chat/
├── context_pipeline.py      # 新增：统一压缩编排器（M1）
├── tool_pairing.py          # 新增：tool-pairing 平衡（M2）
├── token_estimator.py       # 新增：统一 token 估算（M3）
├── surface_tracker.py       # 新增：O(1) surface 跟踪（M4）
├── memory_budget.py         # 新增：动态记忆预算（M5）
├── compaction.py            # 改造：KV cache 复用 + 失败降级（M6/M8）
├── context_budget.py        # 保持：注入预算逻辑迁移到 pipeline
├── history_context.py       # 改造：接入 tool-pairing
└── token_meter.py           # 保持：与 pipeline 协同

backend/core/legacy/
├── context_microcompact.py  # 废弃：逻辑迁移到 pipeline 后删除
└── context_first_aid.py     # 废弃：逻辑迁移到 pipeline 后删除

backend/application/services/
└── context_compactor.py     # 简化：Layer 2 逻辑迁移到 pipeline
```
