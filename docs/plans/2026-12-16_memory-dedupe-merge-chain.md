# 记忆去重/合并主链路修复（LLM 合并、触发目标、语义嵌入对齐）

> 在 `fix/memory-dedupe-opt` worktree（基于 origin/main）执行；win7 同步在
> `fix/memory-dedupe-opt-win7`（基于 origin/release/win7）。TDD，先失败测试再实现。

## 背景与目标

用户反馈：使用中记忆条目持续增长，看不到去重/合并优化被触发。核查代码与
本机日志后，主链路存在断点，不是单纯的阈值问题：

1. `MemoryReflectionTask._chat()` 对生产 `LLMResponse` dataclass 调用
   `.get("content")`，日志实证每轮反思都以
   `'LLMResponse' object has no attribute 'get'` 失败，LLM `MERGE` /
   `INVALIDATE` 恒为 0；`PreferenceLearningTask` 有同一处写法。
2. 事件触发器的“写入累计达 20 条”调度的是 `memory_consolidation`，而该任务
   只做晋升/重要性衰减，明确不做去重；真正合并的是 `memory_reflection`。
3. main 的全局 `MemoryManager` 没有嵌入器（`embedder=None`），而 win7 已用
   `get_shared_embedder` 接通；语义冲突消解与语义去重在 main 生产路径实际关闭。
4. `user_profile` 自动抽取路径：写入不通知进化触发器、提取器的
   `existing_facts` 也不包含画像内容，画像自身的去重只做字面 0.95，改写后的
   同义画像会持续堆积。
5. 手工 `memory_save` 工具与 `POST /memory/save` 的 `conflict_check` 默认关闭，
   手工写入直接绕过冲突消解。

**本轮目标**

- 修复 reflection / preference learning 的 LLM 响应解析，让 LLM 合并真实执行。
- 写入计数阈值触发的任务改为 `memory_reflection`（保留 `memory_consolidation`
  的定时晋升职责）。
- main 与 win7 对齐为同一套进程级共享嵌入器接线（工厂、registry、adapter、
  reflection 解析），语义去重/冲突消解开关生效。
- `user_profile` 纳入提取器 known-facts；画像 upsert 在语义嵌入器可用时按
  0.92 余弦合并同义条目（无嵌入器时维持 0.95 字面口径）。
- 手工保存默认启用冲突消解。

**本轮不做**

- `user_profile` / `project_profile` 纳入 `MemoryReflectionTask` 的 LLM
  MERGE：画像没有 scope/project 归属列，类别语义也不同，需要单独设计分组
  与写回规则。
- 反思候选 `MAX_PER_RUN=50` 的 backlog 游标跳过问题：另行批次处理，避免
  与本次主链路修复混在一起。

## 技术方案

### 1. LLM 响应解析（两分支）

`backend/scheduler/evolution.py`：

- `MemoryReflectionTask._chat` 与 `PreferenceLearningTask` 的内联
  `Message`/dict/`.get` 兼容分支统一替换为基类已有的
  `_complete_text(llm, prompt, tracker)`（它处理 `LLMResponse.content`、
  dict、纯字符串与 `complete()` 客户端）。
- 外层保留异常日志与空串降级；`tracker.record` 由 `_complete_text` 负责，
  避免重复记账。

测试：新增返回 `SimpleNamespace(content="...", usage={...})` 形态的 LLM
替身（模拟生产 `LLMResponse`），断言 reflection 的 MERGE 被真实执行；
preference learning 同型用例覆盖不因 `.get` 缺失丢信号。

### 2. 触发目标（两分支）

`backend/scheduler/evolution_trigger.py`：

- 写入计数达到 `WRITE_THRESHOLD` 时请求 `memory_reflection`，trigger 标签
  仍为 `incremental_consolidation`（表示累计写入触发的增量整理）。
- 更新模块 docstring 与测试期望；`memory_consolidation` 仍由每周定时任务执行。

测试：`test_evolution_trigger.py`、main 的
`test_evolution_trigger_wiring.py`；win7 对应集成测试按实际断言同步。

### 3. 共享嵌入器对齐（main 对齐 win7）

- `backend/memory/embedder_factory.py`：补 `get_shared_embedder()` /
  `set_shared_embedder()`（与 win7 相同实现），进程级懒加载单例。
- `backend/memory/registry.py`：`get_memory_manager()` 传
  `embedder=get_shared_embedder`，resolver 每次解析拿当前共享实例。
- `backend/adapters/out/memory/adapter.py`：init 改用
  `get_shared_embedder()`；`reconfigure()` 调 `set_shared_embedder(embedder)`。
- `backend/scheduler/evolution.py::MemoryReflectionTask._resolve_semantic_embedder`：
  候选来源改为 `get_shared_embedder`，与 win7 一致。
- win7 已具备上述实现，本轮只补测试/同步相同语义，不改重复逻辑。

测试：main 的 `test_memory_registry.py` 断言全局 manager 带嵌入器入口；
adapter reconfigure 后共享单例被替换；reflection 解析到语义嵌入器。

### 4. 画像 known-facts 与语义去重（两分支）

- main `backend/adapters/out/memory/adapter.py::recent_fact_contents`：合并
  `user_profile.list()` 的活跃内容（数量计入 limit），供提取器 `existing_facts`
  使用。
- win7 `backend/memory/lifecycle.py::_collect_known_facts`：在 episodic/semantic
  召回结果后追加 `user_profile` 活跃内容（读取受异常隔离）。
- `backend/memory/user_profile.py`：
  - `UserProfileStore.__init__(..., embedder=None)` 接收可选嵌入器；
  - `_semantic_embedder()` 优先注入实例，否则 `get_shared_embedder()`；
  - `_match_existing` 在完成字面匹配后，若语义嵌入器可用，批量编码当前内容
    与同类别活跃条目，余弦 ≥ `SEMANTIC_DEDUPE_RATIO=0.92` 时返回
    `similar`（supersedes）；无嵌入器/编码失败保持原 0.95 字面逻辑。
- 不改变 `DEDUPE_RATIO=0.95` 字面口径，避免未配置语义模型时误合并。

测试：main `test_user_profile.py` 增加假语义嵌入器同义改写合并用例、
HashEmbedder/None 保持旧行为；win7 同步同一用例；main 增加
`recent_fact_contents` 包含画像用例，win7 增加 `_collect_known_facts`
包含画像用例。

### 5. 手工保存默认冲突消解（两分支）

- `backend/tools/memory_tool.py`：`conflict_check` 参数与 schema 默认改为
  `True`，描述更新。
- `backend/api/legacy_memory_routes.py::MemorySaveRequest`：
  `conflict_check: bool = True`。
- 路由响应保留 `op`；旧调用传 `conflict_check=false` 可维持直接 append。

测试：更新 `test_memory_routes.py` 替身与默认写入断言；工具 schema 默认值
测试；保留显式 opt-out 用例。

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/scheduler/evolution.py` | 两处 LLM 调用改用 `_complete_text`；main 共享嵌入器解析 |
| `backend/scheduler/evolution_trigger.py` | 写入阈值请求 `memory_reflection` |
| `backend/memory/embedder_factory.py` | main 补共享单例 |
| `backend/memory/registry.py` | main 注入 `get_shared_embedder` |
| `backend/adapters/out/memory/adapter.py` | main 共享嵌入器；known facts 含画像 |
| `backend/memory/lifecycle.py` | win7 known facts 含画像 |
| `backend/memory/user_profile.py` | 画像语义去重（两分支） |
| `backend/tools/memory_tool.py` | 默认 `conflict_check=True` |
| `backend/api/legacy_memory_routes.py` | 默认 `conflict_check=True` |
| `backend/tests/**` | 上述回归测试 |
| `docs/technical/04-memory.md` | 更新触发/去重语义说明 |

## 实施步骤

- [x] 1. main worktree 写本计划；从 origin/release/win7 开 win7 worktree
- [x] 2. LLM 响应回归测试（生产 `LLMResponse` 形态）→ 修复实现
- [x] 3. 触发器目标测试 → 修改实现
- [x] 4. main 共享嵌入器对齐 + 回归测试
- [x] 5. 画像 known-facts / 语义去重 + 两分支测试
- [x] 6. 手工保存默认冲突消解 + 测试
- [x] 7. 跑目标后端测试 + py38 兼容静态检查；win7 同步改动并复跑
- [x] 8. 提交 main / win7 两个 worktree（不 push，等待用户确认）

## 风险

- LLM 替身测试须覆盖真实响应形态，避免 `str` 替身掩盖 `.get` 缺陷。
- 共享嵌入器默认仍是 HashEmbedder（无语义能力）；未配置 ONNX/HTTP 模型时
  语义阈值不生效，需在技术文档说明启用路径。
- 手工保存默认改冲突消解后，响应可能多 `op` 字段；旧客户端读取 `id/status`
  的契约保持。
- win7 `evolution.py` 与 main 结构差异大（win7 有主题聚类/质量门），只做
  精准移植，不能整文件覆盖。
