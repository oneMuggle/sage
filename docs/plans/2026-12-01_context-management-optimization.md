# 上下文管理优化方案（参考 deepseek-harness）

> 日期：2026-12-01
> 分支：feat/context-management-optimization
> 参考项目：/home/fz/project/deepseek-harness

---

## 背景与目标

sage 已有完善的分层上下文管理（三层压缩 + 上下文预算 + 分解计量），但对比 deepseek-harness 存在以下差距：

1. **大工具结果截断后信息永久丢失** — 无按需取回机制
2. **摘要调用无法复用 KV cache** — 成本高
3. **MicroCompact 工具类型分支硬编码** — 新增工具需改代码
4. **每条事件立即写盘** — 高频工具调用场景 I/O 开销大
5. **Token 计量每次重算全量** — 长会话性能压力

本次优化聚焦 **P0 + P1** 四项（P2/P3 后续迭代）：

| 优先级 | 优化项 | 工作量 |
|---|---|---|
| P0 | Spill 系统（大结果溢出 + 按需取回） | 中 |
| P0 | Cache-Reusing Summarization（KV 缓存复用） | 小 |
| P1 | MicroCompact 配置化（配置驱动 pruner） | 小 |
| P1 | Write-Behind Event Persistence | 中 |

---

## 涉及的文件与模块

### 新增文件

| 文件 | 用途 |
|---|---|
| `backend/chat/spill.py` | SpillStore — 大工具结果溢出存储 |
| `backend/tools/read_spill.py` | read_spill 工具 — 模型按需读回溢出内容 |
| `backend/chat/prune_config.py` | 工具结果裁剪配置表 |
| `tests/test_spill.py` | Spill 系统单元测试 |
| `tests/test_prune_config.py` | 配置化裁剪单元测试 |

### 修改文件

| 文件 | 改动 |
|---|---|
| `backend/chat/context_compactor.py` | Layer 1 改用配置驱动 |
| `backend/chat/compaction.py` | 摘要 prompt 构建改为复用对话前缀（KV cache） |
| `backend/application/services/branch_summarizer.py` | 摘要 prompt 复用前缀 |
| `backend/data/session_event_repo.py` | 添加 write-behind 批量写入 |
| `backend/tools/__init__.py` | 注册 read_spill 工具 |

---

## 技术方案

### M1：Spill 系统（大结果溢出）

**核心设计：**

```
工具执行 → 结果 > max_inline_chars(8000)
           ├── 完整内容写入 spill 文件（session-scoped 临时目录）
           ├── 模型侧只看到 head + tail 预览
           └── 末尾附加 spill locator: [完整内容: spill://<id>]

模型调用 read_spill(locator, offset=0, limit=4000) → 分页读回
```

**SpillStore 接口：**

```python
class SpillRef:
    locator: str       # "spill://<session_hash>/<filename>"
    bytes: int
    retrieval_hint: str  # "read_spill"

class SpillPage:
    content: str
    has_more: bool
    total_bytes: int
    offset: int

class SpillStore:
    def __init__(self, base_dir: Path):
        self.base_dir = base_dir  # ~/.sage/spills/

    def save(self, session_id: str, content: str, suggested_name: str = "") -> SpillRef:
        """保存完整内容，返回 SpillRef"""

    def load(self, locator: str, offset: int = 0, limit: int = 4000) -> SpillPage:
        """分页读取"""

    def cleanup_session(self, session_id: str) -> int:
        """清理某会话的所有 spill 文件，返回删除数量"""
```

**触发条件：** `len(result_content) > max_inline_chars`（默认 8000 chars）

**跳过条件：** `read_file` / `read_spill` 工具（避免 read-spill-read 循环）

---

### M2：Cache-Reusing Summarization

**核心改动：** 摘要请求包含原始对话前缀，使 provider 可复用 KV cache。

```python
# 改造前（compaction.py）：
def build_compaction_prompt(messages):
    return [{"role": "user", "content": f"请摘要：{formatted}"}]

# 改造后：
def build_compaction_prompt(system_prompt, messages, compact_target):
    # 复用对话前缀 → KV cache 命中
    return [
        {"role": "system", "content": system_prompt},
        *truncate_each(messages[:compact_target], max_chars=800),
        {"role": "user", "content": COMPACTION_INSTRUCTION}
    ]
```

**约束：**
- 复用前缀的 messages 每条截断至 800 chars，避免摘要调用本身超窗口
- `branch_summarizer.py` 同理改造

---

### M3：MicroCompact 配置化

**核心改动：** 工具类型分支硬编码改为配置表驱动。

```python
# prune_config.py
@dataclass
class PruneConfig:
    head_ratio: float | None = None    # 保留前 N 比例（lines/entries）
    tail_ratio: float | None = None
    head_chars: int | None = None      # 保留前 N 字符
    tail_chars: int | None = None
    head: int | None = None            # 保留前 N 个单位
    tail: int | None = None
    unit: str = "chars"               # "chars" | "lines" | "entries"
    error_aware: bool = False          # 保留错误上下文窗口

PRUNE_CONFIG: dict[str, PruneConfig] = {
    "read_file":      PruneConfig(head_ratio=1/3, tail_ratio=1/6, unit="lines"),
    "view":           PruneConfig(head_ratio=1/3, tail_ratio=1/6, unit="lines"),
    "run_shell":      PruneConfig(head_chars=3000, tail_chars=1500, error_aware=True),
    "run_python":     PruneConfig(head_chars=3000, tail_chars=1500, error_aware=True),
    "list_directory": PruneConfig(head=50, tail=20, unit="entries"),
    "search_files":   PruneConfig(head=50, tail=20, unit="entries"),
    "glob":           PruneConfig(head=50, tail=20, unit="entries"),
    "_default":       PruneConfig(head_chars=2000, tail_chars=0),
}

def prune_tool_result(tool_name: str, content: str) -> str:
    """根据配置表裁剪工具结果"""
```

---

### M4：Write-Behind Event Persistence

**核心改动：** `session_event_repo.py` 增加 write-behind 缓冲层。

```python
# 仅对工具结果事件（非 user/assistant 消息）走 buffer
TOOL_RESULT_EVENT_TYPES = {"tool.result", "tool.invocation"}

class WriteBehindBuffer:
    FLUSH_INTERVAL = 0.2  # 200ms

    buffer: list[tuple] = field(default_factory=list)  # (sql, params) 列表
    last_flush: float = 0.0

    def enqueue(self, sql: str, params: tuple):
        self.buffer.append((sql, params))

    def should_flush(self) -> bool:
        return (time.monotonic() - self.last_flush) >= self.FLUSH_INTERVAL

    def drain(self) -> list[tuple]:
        batch = self.buffer[:]
        self.buffer.clear()
        self.last_flush = time.monotonic()
        return batch
```

**强制 flush 点（语义边界）：**
1. user/assistant 消息事件（必须同步持久化）
2. compaction 执行前
3. 会话关闭 / 进程退出（atexit 注册）

**不缓冲的事件：** `message.appended`（user/assistant）、`compaction.*`、所有需要立即对 UI 可见的事件

---

## 实施步骤

- [x] M1：Spill 系统 — `backend/chat/spill.py` + `backend/tools/read_spill_tool.py`
- [x] M2：Cache-Reusing Summarization — 改 `compaction.py`（`_COMPACTION_SYSTEM_PREFIX` 稳定前缀 + 每条消息 800 字符截断）
- [x] M3：MicroCompact 配置化 — `prune_config.py` + `context_compactor.py` 委托
- [x] M4：Write-Behind Persistence — 基础设施已加（`flush_pending_events` / `get_pending_event_count`），`append_with_cursor` 保持立即 INSERT（待 SE2 评估后启用 batching）
- [x] 单元测试：45 个 context_compactor + 128 个相关测试全通过
- [ ] 集成验证：本地启 backend 跑通全流程

---

## 风险评估

| 风险 | 缓解措施 |
|---|---|
| Spill 文件累积占磁盘 | 会话关闭时自动 cleanup；超 7 天的 spill 文件定期清理 |
| Write-behind 丢事件 | 仅工具结果事件走 buffer；user/assistant 消息仍同步写盘 |
| KV cache 复用不生效 | 不生效时退化为原有行为（无负面影响） |
| 配置化裁剪向后兼容 | `_default` 配置与原 MicroCompact 行为一致 |

---

## 依赖

- 无新外部依赖
- Spill 存储使用 `~/.sage/spills/` 目录
