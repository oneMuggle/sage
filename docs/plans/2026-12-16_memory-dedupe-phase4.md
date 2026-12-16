# 记忆去重合并 Phase 4：手工保存触发、组合游标、向量候选

> 在 `fix/memory-dedupe-opt`（main）与 `fix/memory-dedupe-opt-win7` 实施；Phase 1-3 已推送。

## 背景

Phase 1-3 修好了反思/画像合并、触发目标、共享嵌入器和候选归属过滤。剩余三个
工程缺口：

1. 手工保存（`memory_save` 工具、`POST /memory/save`）虽默认做冲突消解，但
   不通知 `EvolutionTrigger`，不会累计写入阈值/触发反思。
2. backlog 游标只用 `created_at`，同毫秒多条记忆在 `created_at < oldest-1`
   边界可能被漏扫。
3. 冲突候选只有词面 `store.search`（每层 top-N）；语义嵌入器可用时仍无法找到
   完全改写、无词面交集的旧事实。

## 技术方案

### 1. 统一写入通知（两分支）

- `backend/scheduler/evolution_trigger.py` 新增：
  - `async notify_memory_write(memory_manager, memory_id, conflict_op, session_id)`：
    从 manager 的 episodic.db 推导 scope/project 后调用
    `on_memory_written`，`conflict_op == "add"` 时再调 `on_conflict_add`；
    内部异常只 debug，不抛。
  - `notify_memory_write_soon(...)`：同步入口的桥接——当前线程有 running loop
    时 `create_task`，否则 `asyncio.run`，同样 best-effort。
- `MemoryAdapter._notify_evolution_trigger` 改为委托上述 async 函数，消除重复。
- `POST /memory/save` 与 `MemorySaveTool.execute` 在成功写入后调用
  `notify_memory_write_soon(mm, memory_id, conflict_op, session_id)`。
  冲突路径传 `op`，直接追加路径传 `None`。
- 测试：路由测试/工具测试用 monkeypatch 记录通知调用；新增 evolution_trigger
  单测覆盖 async helper 的 add 额外触发 reflection 与异常隔离。

### 2. backlog 组合游标（两分支）

- 游标从单 int 升级为 `(created_at_ms, id)`；metrics 保留旧键
  `reflection_backlog_cursor_ms`，新增 `reflection_backlog_cursor_id`。
- `_load_backlog_cursor` 返回 tuple 或 None；`_collect_backlog(cursor_ms, cursor_id)`
  查询：
  `created_at < ? OR (created_at = ? AND id < ?)`，
  `ORDER BY created_at DESC, id DESC`。
- `_select_candidates` 接收/返回 tuple（兼容 int 入参），backlog 排序按
  `(created_at, id)` 降序；游标指向本轮实际处理的最老一条（含 id）。
- 测试：同毫秒 3 条记忆分两轮被完整消费，不丢失；既有 backlog 测试同步适配。

### 3. 向量候选（两分支）

- `MemoryConflictResolver.__init__` 增加可选 `vector_store=None` 注入。
- 语义嵌入器可用时惰性构造 `VectorStore`（与 adapter 同表名规则），
  `_find_candidates` 在词面候选之外合并向量 top-k：
  - 向量命中 id 经对应 store `get_by_id` 取行，过滤 `invalid_at`、
    scope/project_key、agent 可见性；按 id 去重。
  - 向量库不可用/搜索异常时静默返回空，不影响词面路径。
- 测试：`test_memory_conflict_semantic.py` 注入假 vector store + 语义嵌入器，
  词面 search 返回空时仍能凭向量命中旧事实并判定 UPDATE。

## 涉及文件

- `backend/scheduler/evolution_trigger.py`
- `backend/adapters/out/memory/adapter.py`
- `backend/api/legacy_memory_routes.py`
- `backend/tools/memory_tool.py`
- `backend/memory/conflict.py`
- `backend/scheduler/evolution.py`（两分支）
- `backend/tests/unit/test_evolution_trigger.py`
- `backend/tests/api/test_memory_routes.py`
- `backend/tests/unit/test_memory_tool.py`
- `backend/tests/unit/test_memory_reflection_p4.py`
- `backend/tests/unit/test_memory_conflict_semantic.py`
- `docs/technical/04-memory.md`
- `architecture-baseline.json`（evolution.py 棘轮）

## 步骤

- [x] 1. 写计划
- [x] 2. 触发器 helper + 路由/工具接线 + 测试
- [x] 3. 组合游标 + 测试
- [x] 4. 向量候选 + 测试
- [x] 5. 文档/基线/测试/ruff/architecture-check/py39 compile
- [x] 6. 两分支提交并 push
