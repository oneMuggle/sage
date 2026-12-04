# 上下文管理 v6 优化方案

> **日期**：2026-12-04
> **分支**：`feat/context-mgmt-v6-optimization`
> **基线**：v5（compaction.py 737 行 / context_pipeline.py 577 行）
> **参考实现**：`/home/fz/project/agent/hermes-agent`（ContextCompressor，5100+ 行）

---

## 背景与目标

sage v5 已建立 5 层渐进式压缩管线（inject_budget → microcompact → first_aid → sliding_window → llm_compact），
配合熔断器、冷却守卫、EMA 校准等防御机制。

与 hermes-agent 对比，存在以下差距：

| 能力 | hermes-agent | sage v5 | 影响 |
|------|--------------|---------|------|
| 预计算压缩（Prepared Compaction） | 有（接近阈值时后台异步预计算） | 无 | 用户感知压缩延迟 |
| Tail 工具结果降级 | 有（超 6 轮旧工具结果替换为单行恢复提示） | 无 | 信息保留质量 |
| Focus-Topic 引导压缩 | 有（focus_topic 参数） | 无 | 摘要信息针对性 |
| 压缩事件遥测 | 有（content-free v1 事件记录） | 无 | 无法事后分析压缩行为 |
| Provider Native Compaction | 有（OpenAI server-side） | 无 | 未利用 provider 能力 |

**目标**：引入上述 5 项能力，分 M1-M6 六个里程碑（M6 为测试），按优先级排序。

---

## 涉及文件与模块

### 新增文件

| 文件 | 职责 |
|------|------|
| `backend/chat/prepared_compaction.py` | M1：预计算压缩（后台异步摘要预计算 + 消息身份校验） |
| `backend/chat/focus_topic.py` | M3：焦点主题提取（TF 关键词，零 LLM 调用） |
| `backend/chat/tail_demotion.py` | M2：Tail 工具结果降级（旧工具结果替换为恢复提示） |
| `backend/chat/compaction_events.py` | M4：压缩事件遥测（content-free 事件记录 + SQLite 持久化） |

### 修改文件

| 文件 | 改动 |
|------|------|
| `backend/chat/context_pipeline.py` | M1/M2/M3/M4：集成 Prepared Compaction、Tail Demotion、Focus-Topic、事件遥测 |
| `backend/chat/compaction.py` | M3：`compact_messages()` 接受 `focus_topic` 参数，摘要 prompt 注入 focus 指令 |
| `backend/model_catalog/context.py` | M5：增加 `native_compaction_models` 集合，per-model native compaction 配置 |
| `backend/tests/unit/chat/test_prepared_compaction.py` | M6：M1 测试 |
| `backend/tests/unit/chat/test_tail_demotion.py` | M6：M2 测试 |
| `backend/tests/unit/chat/test_compaction_events.py` | M6：M4 测试 |
| `backend/tests/unit/chat/test_compaction_v5.py` | M6：追加 focus_topic 测试 |
| `architecture-baseline.json` | 更新行数上限 |

---

## 技术方案

### M1：Prepared Compaction（预计算压缩）

**核心思想**：当压力进入"准备区"（距触发阈值 12% 以内）时，后台异步启动摘要预计算。
下次真正触发压缩时，若消息指纹（结构 + 内容摘要）匹配，直接 splice 预计算结果，跳过 LLM 调用。

**新增 `backend/chat/prepared_compaction.py`**：

```python
@dataclass
class PreparedSummary:
    """预计算摘要结果"""
    messages_fingerprint: str   # 消息列表指纹（结构 + 内容 digest）
    summary_text: str           # 预计算的摘要文本
    created_at: float           # 创建时间戳
    messages_covered: int       # 覆盖的消息数

class PreparedCompaction:
    """后台预计算压缩管理器"""
    PREPARE_BAND_RATIO = 0.12   # 距阈值 12% 时触发预计算
    MAX_CONCURRENT_PASSES = 2   # 最多同时 2 个预计算任务

    async def maybe_start_background_pass(
        self,
        messages: List[Dict],
        current_tokens: int,
        threshold_tokens: int,
        llm_chat: Callable,
    ) -> None:
        """压力进入准备区时启动后台预计算（fire-and-forget）"""

    async def get_prepared_summary(
        self,
        messages: List[Dict],
    ) -> Optional[PreparedSummary]:
        """获取可用的预计算摘要（指纹匹配才返回）"""

    def compute_fingerprint(self, messages: List[Dict]) -> str:
        """消息指纹：role + content[:200] + 消息数量的 hash"""
```

**集成点**：`chat_session_lifecycle.py` 的 `_maybe_auto_compact_session()`，在
`should_compact()` 判定之前先检查准备区并 fire-and-forget 启动后台预计算；
真正触发压缩时优先 `_try_splice_prepared()` 命中即用，错过退回同步压缩。

---

### M2：Tail 工具结果降级（Tool Demotion）

**核心思想**：对 tail 区（保留的最近 N 条消息）中超过 6 轮的旧工具结果，替换为单行
恢复提示，在保留 recoverable 引用的同时大幅减少 token 占用。

**新增 `backend/chat/tail_demotion.py`**：

```python
@dataclass
class DemotionConfig:
    stale_rounds_threshold: int = 6   # 超过 6 轮视为"旧"
    keep_head_chars: int = 80         # 保留前 80 字符作为预览
    recovery_hint: str = "[工具输出已折叠，完整内容在会话历史中]"

def demote_stale_tail_tools(
    messages: List[Dict[str, Any]],
    tail_start: int,          # tail 区起始索引
    current_round: int,       # 当前轮次（从 0 计数）
    config: DemotionConfig = DemotionConfig(),
) -> Tuple[List[Dict[str, Any]], int]:
    """对 tail 区中过期工具结果做降级。

    返回 (新消息列表, 节省 token 数)。
    只处理 role=tool 且距当前轮次 > stale_rounds_threshold 的消息。
    """
```

**集成点**：在 `context_pipeline.py` 的 Layer 1（microcompact）之后、Layer 2（sliding_window）
之前插入新的 Layer 1.6（tail_demotion）。

**降级格式**：
```
[tool_name 输出已折叠 — 原始 1,234 字符。完整内容在会话历史中]
```

---

### M3：Focus-Topic 引导压缩

**核心思想**：从当前用户 query 提取关键词，作为 focus_topic 传入摘要 prompt，
让 LLM 在压缩时优先保留与该主题相关的信息。

**修改 `backend/chat/compaction.py`**：

```python
# 新增 focus_topic 参数
async def compact_messages(
    messages,
    llm_chat_callable,
    keep_recent=6,
    previous_summary=None,
    focus_topic=None,  # NEW
) -> Tuple[List[Dict], int]:
    ...

# 摘要 prompt 增加 focus 指令
FOCUS_INSTRUCTION_TEMPLATE = (
    "\n\n【优先保留】当前用户关注主题为「{topic}」，"
    "压缩时请优先保留与该主题相关的决策、代码和上下文。\n"
)
```

**Focus Topic 提取**：`backend/chat/focus_topic.py` 从 `query` 参数提取,
使用 TF 关键词提取（中英混合 2-gram + 停用词过滤），零 LLM 调用。

**集成点**：`chat_session_lifecycle.py` 的 `_maybe_auto_compact_session()` 提取 focus_topic
并传递到 `compact_messages(..., focus_topic=...)` 与后台预计算的 `focus_topic` 参数。

---

### M4：压缩事件遥测（Compaction Events）

**核心思想**：每次压缩操作（无论成功/失败/跳过）发出一条 content-free 事件记录，
写入 SQLite `compaction_events` 表，支持事后分析压缩频率、触发原因、成功率。

**新增 `backend/chat/compaction_events.py`**：

```python
class CompactionEventKind(str, Enum):
    SUMMARY = "summary"           # LLM 摘要
    PREPARED = "prepared"         # 预计算 splice
    MECHANICAL = "mechanical"     # 机械截断
    PRUNE_TOOLS = "prune_tools"   # 工具结果降级
    OVERFLOW = "overflow"         # overflow 恢复

class CompactionTrigger(str, Enum):
    TURN_THRESHOLD = "turn_threshold"  # 压力超阈值
    OVERFLOW = "overflow"              # provider 报 overflow
    MANUAL = "manual"                  # 用户手动触发
    PREPARED_SPLICE = "prepared_splice" # 预计算命中

@dataclass
class CompactionEvent:
    kind: CompactionEventKind
    trigger: CompactionTrigger
    outcome: str  # "committed" | "aborted" | "failed" | "skipped"
    tokens_before: int
    tokens_after: int
    layers_applied: List[str]
    timestamp: float
    session_id: Optional[str] = None

async def record_compaction_event(event: CompactionEvent) -> None:
    """写入 SQLite compaction_events 表"""

async def get_compaction_stats(
    session_id: Optional[str] = None,
    days: int = 7,
) -> Dict[str, Any]:
    """查询近 N 天压缩统计（频率、成功率、平均节省率）"""
```

**集成点**：`context_pipeline.py` 的 `prepare_async()` 在压缩完成后调用 `record_compaction_event()`。

**数据库迁移**：新建 `compaction_events` 表，在 `backend/data/migrations/` 添加对应迁移脚本。

---

### M5：Provider Native Compaction

**核心思想**：对支持的模型（OpenAI gpt-4o 及以上），在请求中注入 `context_management`
参数，让 provider 在本地压缩触发前先尝试服务端压缩。

**修改 `backend/model_catalog/context.py`**：

```python
# 新增 native compaction 配置
@dataclass
class NativeCompactionConfig:
    enabled: bool = False
    compact_threshold: int = 0     # provider 侧触发阈值（token 数）
    safety_margin: int = 8192      # 本地触发前保留的安全边距

# per-model 配置
MODEL_NATIVE_COMPACTION: Dict[str, NativeCompactionConfig] = {
    "gpt-4o": NativeCompactionConfig(enabled=True, compact_threshold=90000),
    "gpt-4o-mini": NativeCompactionConfig(enabled=True, compact_threshold=90000),
}
```

**集成点**：在构建 LLM 请求时（`backend/llm/` 层），检查当前模型是否在
`MODEL_NATIVE_COMPACTION` 中，若是则注入额外参数。

> **注意**：此特性依赖 OpenAI API 的 `context_management` 参数，目前仅部分模型支持。
> 实现时需先验证 API 兼容性，暂定为实验性特性（`enabled=False` 默认）。

---

### M6：测试

| 测试文件 | 覆盖内容 |
|----------|----------|
| `test_prepared_compaction.py` | 指纹计算、准备区触发、splice 命中/失效、并发限制 |
| `test_tail_demotion.py` | 降级触发条件、格式正确性、token 节省计算、不破坏 tool pairing |
| `test_compaction_events.py` | 事件写入、统计查询、表迁移 |
| `test_compaction_v5.py`（追加）| focus_topic 参数传递、prompt 注入 |

---

## 实施步骤

- [x] **M1**：Prepared Compaction
  - [x] 新增 `backend/chat/prepared_compaction.py`
  - [x] 实现 `PreparedCompaction` 类（消息身份校验 + 后台 pass + splice）
  - [x] 集成到 `chat_session_lifecycle.py`（`_maybe_auto_compact_session` 准备区触发 + `_try_splice_prepared` 命中复用）

- [x] **M2**：Tail 工具结果降级
  - [x] 新增 `backend/chat/tail_demotion.py`
  - [x] 实现 `demote_stale_tail_tools()`
  - [x] 集成到生产路径（`context_pipeline.py` Layer 1.6，介于 first_aid 与 sliding_window 之间）

- [x] **M3**：Focus-Topic 引导压缩
  - [x] 新增 `backend/chat/focus_topic.py`（TF 关键词提取，零 LLM 调用）
  - [x] 修改 `compaction.py` 增加 `focus_topic` 参数（`compact_messages` / `compact_messages_with_prefix` / `build_compaction_prompt` 已支持）
  - [x] 在 `chat_session_lifecycle.py` 提取 focus_topic 并传递到压缩路径（`legacy_routes.py` 传入 `query=data.message`）

- [x] **M4**：压缩事件遥测
  - [x] 新增 `backend/chat/compaction_events.py`
  - [x] 新增数据库迁移（`compaction_events` 表）
  - [x] 集成到 `context_pipeline.py`（压缩完成后记录事件）

- [x] **M5**：Provider Native Compaction（实验性）
  - [x] 修改 `model_catalog/context.py` 增加 `NativeCompactionConfig`
  - [x] 在 LLM 请求层注入 `context_management` 参数
  - [x] 新增 `backend/chat/native_compaction.py`（协议方言构造 + 拒绝检测 + 阈值换算）
  - [x] `llm_client.py` 注入点（`_build_request_body` + `chat_stream`）+ 拒绝回退

- [x] **M6**：测试
  - [x] `test_prepared_compaction.py`
  - [x] `test_tail_demotion.py`
  - [x] `test_compaction_events.py`
  - [x] 追加 `test_compaction_v5.py` focus_topic 测试
  - [x] `test_native_compaction.py`（28 tests，覆盖配置/匹配/阈值/方言/拒绝）

---

## 风险评估

| 风险 | 缓解措施 |
|------|----------|
| Prepared Compaction 指纹误匹配导致错误 splice | 指纹包含 role + content[:200] + 消息数量，误匹配概率极低；splice 前再次验证消息数 |
| Tail Demotion 破坏 tool pairing | 只替换 `role=tool` 消息，不替换 `role=assistant` 的 tool_calls；降级后验证 `find_balanced_cut` 仍有效 |
| Focus Topic 提取质量差 | 使用 TF 关键词而非 LLM 提取，质量有限但零成本；最差情况 focus_topic 为空，不影响原有行为 |
| M5 Provider Native Compaction API 变更 | 默认 `enabled=False`，需手动开启；实现前验证 API 兼容性 |
| 数据库迁移影响现有数据 | `compaction_events` 表全新，不涉及现有表结构变更 |

---

## 架构棘轮影响

新增文件行数预估：
- `prepared_compaction.py`：~150 行
- `tail_demotion.py`：~100 行
- `compaction_events.py`：~120 行

`context_pipeline.py` 预计增加 ~80 行（集成代码）。

需更新 `architecture-baseline.json`：
- `backend/chat/context_pipeline.py`：577 → 660
- 新增三个文件对应条目
