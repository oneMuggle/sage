# 记忆管理与自进化优化方案

**日期**：2026-12-02  
**分支**：`feat/memory-evolution-optimization`  
**状态**：进行中

---

## 背景与目标

当前进化系统（7 个定时任务）完全依赖 cron 调度，存在三个瓶颈：

1. **响应延迟高**：用户在一轮对话中写入 20+ 条记忆后，需等到凌晨才触发整合/反思
2. **上下文注入粗糙**：episodic 召回内容直接进 system prompt，长记忆挤占 token 预算
3. **扩展成本高**：新增进化策略需直接修改 `evolution.py`，无注册协议

本次优化引入三个改进（按优先级）：

| 优先级 | 改进 | 文件 |
|--------|------|------|
| P0 | 事件驱动触发器 | `backend/scheduler/evolution_trigger.py`（新增） |
| P1 | 上下文召回裁剪器 | `backend/memory/recall_pruner.py`（新增） |
| P1 | 渐进式反思 + 插件注册表 | `backend/scheduler/evolution.py`（改造） |

---

## 涉及的文件与模块

**新增**：
- `backend/scheduler/evolution_trigger.py` — 事件驱动触发器
- `backend/memory/recall_pruner.py` — 召回内容裁剪器
- `backend/scheduler/evolution_registry.py` — 进化任务注册表（机制层，与任务类解耦）

**改造**：
- `backend/scheduler/evolution.py` — `MemoryReflectionTask` 改滑动窗口；注册表抽出
- `backend/services/_evolution_register.py` — 接入注册表
- `backend/memory/lifecycle.py` — `on_turn_complete` 末尾接入触发器
- `backend/memory/manager.py` — 召回结果接入裁剪器
- `backend/main.py` — lifespan 注入 `scheduler_service` 到触发器

**测试**：
- `backend/tests/unit/test_evolution_trigger.py`
- `backend/tests/unit/test_recall_pruner.py`
- `backend/tests/unit/test_evolution_registry.py`
- `backend/tests/integration/test_evolution_trigger_wiring.py`

---

## 技术方案

### M1：事件驱动触发器（P0）

**问题**：定时任务最低粒度是 1 天，高活跃用户的记忆质量无法及时提升。

**方案**：`EvolutionTrigger` 监听 memory 写入事件，累积计数达阈值时异步触发增量任务。

```python
# backend/scheduler/evolution_trigger.py

class EvolutionTrigger:
    """事件驱动触发器，补充 APScheduler 定时调度。

    触发规则（可配置）：
    - memory_written 累计 >= WRITE_THRESHOLD → 触发增量 consolidation
    - 冲突解决返回 ADD（非 UPDATE）→ 触发即时 reflection（topic 粒度）
    - 同一 scope+project 写入 >= BURST_THRESHOLD 条（60s 内）→ 触发 dedupe

    触发方式：
    - 不直接执行任务，而是向 scheduler_service 提交一次性 run-now 请求
    - 防抖：同类型触发在 COOLDOWN_S 内不重复提交
    """

    WRITE_THRESHOLD = 20         # 累计写入触发整合的阈值
    BURST_THRESHOLD = 8          # 短时间爆发触发去重的阈值
    BURST_WINDOW_S = 60          # 爆发检测时间窗口
    COOLDOWN_S = 300             # 同类型触发的最小间隔（秒）

    def __init__(self, scheduler_service=None):
        self._scheduler = scheduler_service
        self._counters: dict = {}   # scope_key -> count
        self._burst_windows: dict = {}  # scope_key -> [timestamps]
        self._last_triggered: dict = {}  # trigger_type -> timestamp

    async def on_memory_written(self, memory_id: str, scope: str, project_key: str):
        """由 lifecycle.on_turn_complete 调用，每次记忆写入时触发。"""
        ...

    async def on_conflict_add(self, memory_id: str, scope: str, project_key: str):
        """由 conflict.py 冲突解决返回 ADD 时调用。"""
        ...

    def _should_trigger(self, trigger_type: str) -> bool:
        """防抖：同类型触发在 COOLDOWN_S 内不重复提交。"""
        ...

    async def _request_run(self, task_name: str, trigger_type: str):
        """向 scheduler_service 提交一次性 run-now 请求。"""
        ...
```

**接入点**：`lifecycle.py` 的 `on_turn_complete` 末尾调用 `trigger.on_memory_written()`。

---

### M2：上下文召回裁剪器（P1）

**问题**：`episodic.search()` 返回的完整 content 直接注入 system prompt，单条长记忆可能吃掉 500+ token。

**方案**：`prune_for_context()` 在注入前对内容做 head/middle/tail 确定性裁剪。

```python
# backend/memory/recall_pruner.py

def prune_for_context(content: str, budget_chars: int) -> str:
    """大段记忆内容注入前的确定性裁剪。

    策略（借鉴 deepseek-harness 的 tool-result pruner）：
    - 保留开头 40%（上下文/背景）
    - 保留结尾 30%（结论/限定语）
    - 中间 30% 预算用关键句提取（按句号分割，选信息密度最高的句子）
    - 不足 budget 时原样返回

    Unicode 感知：按字符数计（非字节），多语言公平。
    """
    if len(content) <= budget_chars:
        return content
    head_budget = budget_chars * 40 // 100
    tail_budget = budget_chars * 30 // 100
    middle_budget = budget_chars - head_budget - tail_budget
    head = content[:head_budget]
    tail = content[-tail_budget:] if tail_budget > 0 else ""
    middle_source = content[head_budget:-tail_budget] if tail_budget > 0 else content[head_budget:]
    middle = _extract_key_sentences(middle_source, middle_budget)
    trimmed = len(content) - len(head) - len(middle) - len(tail)
    return f"{head}\n[…已裁剪 {trimmed} 字符…]\n{middle}\n…\n{tail}"


def _extract_key_sentences(text: str, budget: int) -> str:
    """从文本中提取信息密度最高的句子，不超过 budget 字符。

    信息密度 = 含专有名词/数字/否定词的句子优先。
    """
    ...
```

**接入点**：`manager.py` 的 `recall()` / `search()` 方法在返回结果前调用裁剪器；`user_profile.py` 的 snapshot 注入改用裁剪器替代硬截断。

---

### M3：渐进式反思 + 插件注册表（P1）

**问题 1**：`MemoryReflectionTask` 每周一次全量跑，期间新增记忆无法及时反思。  
**问题 2**：新增进化策略需直接修改 `evolution.py`，扩展成本高。

**方案 3a**：`MemoryReflectionTask` 改为滑动窗口 + 优先级选择。

```python
# 改造 _collect_candidates：
# - 新增 priority 排序：access_count 高的优先
# - 每次最多处理 MAX_PER_RUN=50 条
# - 窗口内未反思过的记忆优先（reflected=False 标记）
```

**方案 3b**：抽取 `EvolutionTaskRegistry`，支持动态注册。

```python
# backend/scheduler/evolution.py 新增

class EvolutionTaskRegistry:
    """进化任务注册表，支持插件式扩展。

    用法：
        registry = EvolutionTaskRegistry()
        registry.register("daily_summary", DailySummaryTask, schedule=...)
        registry.register("custom_task", CustomTask, schedule=...)

    create_evolution_tasks() 改为委托给全局 registry 实例。
    """

    def __init__(self):
        self._entries: dict = {}

    def register(self, name: str, task_class, schedule: tuple, **kwargs):
        self._entries[name] = (task_class, schedule, kwargs)

    def create_all(self, config: dict, hooks=None) -> dict:
        return {
            name: cls(**kwargs, hooks=hooks)
            for name, (cls, _, kwargs) in self._entries.items()
            if config.get(name, {}).get("enabled", True)
        }

# 全局单例
_default_registry = EvolutionTaskRegistry()

def get_registry() -> EvolutionTaskRegistry:
    return _default_registry
```

`_evolution_register.py` 改为读 registry 而非硬编码 `_DEFAULT_SCHEDULE`。

---

## 实施步骤

- [x] M1: 新建 `evolution_trigger.py`，实现 `EvolutionTrigger`
- [x] M1: `lifecycle.py` 接入触发器（`on_turn_complete` 末尾）
- [x] M2: 新建 `recall_pruner.py`，实现 `prune_for_context()`
- [x] M2: `manager.py` 召回接口接入裁剪器
- [x] M3a: 改造 `MemoryReflectionTask._collect_candidates` 支持优先级排序
- [x] M3b: 新增 `EvolutionTaskRegistry`，重构 `create_evolution_tasks()`
- [x] M3b: `_evolution_register.py` 接入注册表
- [x] 单元测试覆盖三个模块
- [x] 集成验证（`backend/tests/integration/test_evolution_trigger_wiring.py` 覆盖
      「记忆写入 → 触发器 → scheduler 提交」全链路；未做真机后端手测，
      原因见「与原方案的偏差」第 4 条）

---

## 实施记录（2026-12-02）

### 与原方案的偏差

| 原方案 | 实际实现 | 原因 |
|--------|----------|------|
| M3a 增加 `reflected=False` 标记 | 未实现该标记，改用 `access_count` + `created_at` 排序 | `memories_episodic` / `memories_semantic` 表均无 `reflected` 列；加列需迁移 + 回填，收益低于成本。backlog 游标机制已保证"未反思记忆最终被覆盖" |
| M3b `_default_registry = EvolutionTaskRegistry()` 模块级立即构造 | 改为 `get_registry()` 惰性构造 | 模块级构造时 `MemoryReflectionTask` 等类尚未定义完，导入期会 NameError |
| M3b `create_all()` 统一注入 `hooks` | 引入 `takes_hooks` / `needs_memory_manager` 标记 | `MemoryReflectionTask` 构造签名不接受 `hooks`；`memory_consolidation` / `memory_reflection` 共享同一个 `MemoryManager` 实例 |
| 集成验证用「本地启动后端 + 触发写入 + 看日志」 | 改为 Python 级集成测试 `test_evolution_trigger_wiring.py` | 触发器挂在 `lifecycle.on_turn_complete`（对话轮次结束）上，真机路径必须跑完整 LLM 对话轮，无法用 curl 触发；集成测试用替身注入同样的真实组件（`MemoryLifecycleManager` + 真实 `EvolutionTrigger` 单例），覆盖同一条链路且可重复 |
| M3b 注册表与 7 个任务类同处 `evolution.py` | 注册表机制抽到 `backend/scheduler/evolution_registry.py` | `evolution.py` 已 2749 行（架构棘轮上限），继续增长会触发棘轮红线；注册机制不依赖具体任务类，抽离后无循环依赖 |

### 实施中发现并修复的缺陷

**`EvolutionTrigger._request_run` 丢失 `trigger=` 参数**（真实 `SchedulerService` 上必现）。

原实现用两次 `getattr` 的结果做 `is` 比较来判断走哪条分支：

```python
request_run = getattr(scheduler, "launch_evolution_task", None)
if request_run is None:
    request_run = getattr(scheduler, "run_evolution_task_now", None)
...
if request_run is getattr(scheduler, "launch_evolution_task", None):   # ← 恒为 False
    request_run(task_name, trigger=trigger_type)
else:
    result = request_run(task_name)      # ← trigger 丢失
```

绑定方法每次属性访问都会生成新对象，`is` 对真实对象**恒为 False**，
于是 `launch_evolution_task` 被误判为不存在，`trigger=` 被静默丢弃，
进化日志里所有事件都记成 `"scheduled"`。

之所以一直没暴露：原单测用 `MagicMock` 充当 scheduler，而 `MagicMock`
的属性访问返回**同一个** mock 对象，`is` 恰好为 True。

修复：一次性捕获属性再决定调用签名，不再二次 `getattr` 后比较身份。

回归覆盖：`backend/tests/unit/test_evolution_trigger.py` 新增
`TestPlainSchedulerBinding`（用普通类而非 `MagicMock`），锁定
「普通类 scheduler 也能收到 `trigger=`」和「只有 `run_evolution_task_now`
时回退且不传 `trigger`」两条行为。

### 新增契约

- `prune_for_context(content, budget)` **保证返回长度 ≤ budget** —— 裁剪标记本身也计入预算
  （`marker_budget = 26`），`_extract_key_sentences` 不再强行塞入超长句。
- `_collect_candidates()` 返回的 `scan_stats` 新增 `truncated` 字段（被 `MAX_PER_RUN` 截断的条数）。

### 涉及文件

| 文件 | 改动 |
|------|------|
| `backend/scheduler/evolution_trigger.py` | 新增（~230 行）；含 `_request_run` 绑定方法缺陷修复 |
| `backend/memory/recall_pruner.py` | 新增（~170 行） |
| `backend/scheduler/evolution_registry.py` | 新增（107 行）—— 注册表机制，与任务类解耦 |
| `backend/memory/manager.py` | `recall()` / `get_context_with_hits()` 接入裁剪器 |
| `backend/memory/lifecycle.py` | `on_turn_complete` 末尾通知触发器 |
| `backend/scheduler/evolution.py` | `MAX_PER_RUN` + 优先级排序；注册表抽出后 2742 行（低于 2749 基线） |
| `backend/services/_evolution_register.py` | 从注册表读 schedule |
| `backend/main.py` | lifespan 注入 `scheduler_service` 到触发器 |
| `backend/tests/unit/test_evolution_trigger.py` | 新增（24 测试，含 `TestPlainSchedulerBinding` 回归） |
| `backend/tests/unit/test_recall_pruner.py` | 新增（13 测试） |
| `backend/tests/unit/test_evolution_registry.py` | 新增（10 测试） |
| `backend/tests/integration/test_evolution_trigger_wiring.py` | 新增（5 测试）—— 端到端接线验证 |

---

## 风险评估

| 风险 | 影响 | 缓解 |
|------|------|------|
| 触发器高频触发导致 LLM 成本上升 | 中 | `COOLDOWN_S=300` 防抖；触发仅请求 run-now，实际执行仍受 LLM 可用性门控 |
| 裁剪器误删关键限定语 | 低 | tail 保留 30%（含末尾限定语）；关键句提取优先选含否定词/版本号的句子 |
| 注册表改造影响现有调度 | 低 | 默认注册行为与现有 `_DEFAULT_SCHEDULE` 完全一致，增量扩展 |
| py38 兼容性（win7 分支） | 中 | 所有新代码使用 `from __future__ import annotations`，避免 `list[str]` 等 PEP 585 语法 |

---

## 与 deepseek-harness 的对应关系

| harness 模式 | 本次对应实现 |
|-------------|-------------|
| `SurfaceOp: replace` 上下文替换 | M2 `prune_for_context()` 裁剪后替换原文 |
| `compactIfNeeded()` 压力触发 | M1 `EvolutionTrigger` 写入计数触发 |
| Plugin-based capability seam | M3b `EvolutionTaskRegistry` |
| `runMaintenance()` 空闲期维护 | 本阶段未实施（P3，留待后续） |
