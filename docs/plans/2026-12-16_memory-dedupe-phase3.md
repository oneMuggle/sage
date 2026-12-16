# 记忆去重合并 Phase 3：project_profile 软失效与 LLM 反思

> 在 `fix/memory-dedupe-opt`（main）与 `fix/memory-dedupe-opt-win7` 两个 worktree
> 上继续实施；Phase 1/2 已推送。TDD。

## 背景

Phase 2 让 `user_profile` 进入 LLM 反思，但 `project_profile` 仍不参与：
- 表没有 `invalidated_at` / `supersedes_id`，只能物理删除（破坏审计与时间有效区）。
- 反思任务只扫描两张 token 表 + user_profile，项目画像的同义/冲突条目不会合并。

## 技术方案

### 1. schema：v47 project_profile 软失效列（两分支）

- `backend/data/database.py` 的 `project_profile` CREATE TABLE 增加
  `invalidated_at INTEGER DEFAULT 0`、`supersedes_id TEXT`。
- 新增 `backend/data/migrations/v47_project_profile_soft_invalidation.py`
  （PRAGMA 判列后 ALTER，幂等），在 `runner.py` 注册 v47。
- `ProjectProfileStore._query_all()` 只读活跃行（`invalidated_at = 0 OR NULL`），
  返回字段补 `invalidated_at / supersedes_id`。
- `add()` 写入字段补默认 `invalidated_at=0, supersedes_id=None`。
- 新增 `invalidate_entry(profile_id)`：软失效、从内存 `_by_project` 移除、
  不重建冻结快照。
- 新增 `merge_entries(project_key, member_ids, content, category, importance,
  supersedes_id)`：安全扫描 + 类目/重要度校验，直接写入一条 `source='evolution'`
  的新行（`supersedes_id` 指向最新成员），再软失效成员并同步内存。
  不重建快照（保 prefix cache）。合并产物写失败时不失效任何成员。

### 2. 反思任务整理 project_profile（两分支）

- `MemoryReflectionTask._reflect_project_profiles(tracker)`：
  - 用当前 `self.db` 构造 `ProjectProfileStore` 并 `load()`。
  - 按 `(project_key, category)` 分组（项目 + 类别双隔离，绝不跨项目/跨类合并）。
  - 复用 `_chat` / `_parse_ops` 的 MERGE / INVALIDATE 协议；编号 1-based。
  - MERGE → `merge_entries(...)`；INVALIDATE → `invalidate_entry(id)`；
    每个成员写 `memories_evolution_log`（`memory_type='project_profile'`）。
  - 统计：`project_profile_scanned / project_profile_merged /
    project_profile_invalidated / project_profile_llm_available`。
- `run_async` 在 user_profile 反思后调用，错误隔离（单组失败不影响任务）。

### 3. 测试

- `test_schema_migrations.py` 期望版本集合加 47。
- `test_project_profile_p2.py`：schema 列存在；`invalidate_entry` 软失效且
  不刷新冻结快照；`merge_entries` 写新行并失效成员、保留 supersedes 链。
- `test_memory_reflection_p4.py`：项目画像同项目同类别 LLM MERGE 用例
  （跨类别不分组不被误合并）。
- win7 同步上述测试。

## 涉及文件

- `backend/data/database.py`
- `backend/data/migrations/v47_project_profile_soft_invalidation.py`（新增）
- `backend/data/migrations/runner.py`
- `backend/memory/project_profile.py`
- `backend/scheduler/evolution.py`（两分支）
- `backend/tests/unit/test_schema_migrations.py`
- `backend/tests/unit/test_project_profile_p2.py`
- `backend/tests/unit/test_memory_reflection_p4.py`
- `docs/technical/04-memory.md`
- `architecture-baseline.json`（evolution.py 行数棘轮）

## 步骤

- [x] 1. schema v47 + 迁移测试
- [x] 2. ProjectProfileStore soft invalidate / merge_entries + 单测
- [x] 3. reflection project_profile 分组 + 测试（两分支）
- [x] 4. 文档 / 基线 / 全量目标测试 / ruff / architecture-check / py39 compile
- [x] 5. 两分支提交并 push
