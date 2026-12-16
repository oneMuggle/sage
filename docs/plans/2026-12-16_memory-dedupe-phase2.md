# 记忆去重合并 Phase 2：画像反思、backlog 游标、同归属候选

> 在 `fix/memory-dedupe-opt`（main）与 `fix/memory-dedupe-opt-win7` 两个 worktree
> 上继续实施；Phase 1 已推送。TDD：先加失败测试再实现。

## 背景

Phase 1 修复了 LLM 响应解析、触发目标、共享嵌入器对齐、画像 known-facts 与
手工保存默认冲突消解。遗留三个会导致“仍感觉记忆变多”的缺口：

1. `user_profile` 的偏好/目标不进入 `MemoryReflectionTask`；paraphrase 只能靠
   写入时字面 0.95（或启用了语义嵌入时的 0.92）合并，LLM MERGE 覆盖不到。
2. 反思候选 `MAX_PER_RUN=50` 截断后 backlog 游标仍按“扫描到的最老行”推进，
   被截断的旧记忆永久跳过；`recent` 很多时 backlog 会饿死。
3. 写入时冲突消解的候选检索没有把 `scope/project_key` 下推到存储层查询，
   先取 top-N（按重要度/访问数）再做归属过滤，会被其它归属的高重要记忆挤满，
   导致同归属重复事实被误判为 ADD。

## 技术方案

### 1. 用户画像进入 LLM 反思（两分支）

- `UserProfileStore.invalidate_entry(profile_id)`：软失效单条（`invalidated_at`），
  保留行供审计，更新内存 `_entries` 但不刷新冻结快照（保 prefix cache）。
- `MemoryReflectionTask` 新增独立方法 `_reflect_user_profiles(tracker)`，
  在常规记忆反思之后、写 evolution_log 之前调用：
  - 只处理 `dimension is None` 的自由文本画像；按 `category` 分组，绝不跨类别。
  - 每组编号列表送 `_chat`（复用 Phase 1 修好的响应解析），解析
    `MERGE` / `INVALIDATE`；MERGE 经 `UserProfileStore.upsert(..., source="evolution")`
    写新行，并软失效其余成员（若 upsert 复用/取代了某个成员，跳过该 id）。
  - 每步写 `memories_evolution_log`（`memory_type="user_profile"`）。
  - 统计键：`profile_scanned` / `profile_merged` / `profile_invalidated` /
    `profile_llm_available`。
- 不把画像塞进通用 `memories_episodic/semantic` 分组，避免类别语义被 scope 分组
  混淆；`project_profile` 表没有 `invalidated_at` 列，单独批次处理。

测试：`test_memory_reflection_p4.py` 增加画像 MERGE 用例（两分支测试文件相同）；
`test_user_profile.py` 增加 `invalidate_entry` 行为用例。

### 2. 反思候选预算与 backlog 游标（两分支）

- 抽出 `_select_candidates(recent, backlog, cursor, mode)`（便于单测）：
  - recent 按 `(access_count, created_at)` 降序；backlog 按 `created_at` 降序。
  - `MAX_PER_RUN` 预算：两边都有时保证 backlog 至少 `max(1, quota//2)` 条且取
    **最新连续前缀**，避免任意优先级选择导致游标跳跃。
  - 游标只推进到“本轮实际处理的 backlog 最老一条 - 1”；backlog 被扫描但
    未处理时保持原游标不动；backlog 为空时回到 recent 窗口边界（旧行为）。
  - 统计新增 `recent_processed` / `backlog_processed`。
- 测试：`test_memory_reflection_p4.py` 覆盖 backlog 连续推进不丢失、
  both 模式给 backlog 留预算。

### 3. 同归属候选下推到存储查询（两分支）

- `MemoryConflictResolver._find_candidates` 调 `store.search` 时传
  `scope=write_scope` 及 project 的 `project_key=write_key`；保留后续归属
  校验作防御。
- 测试：`test_memory_conflict_p3.py` 用 6 条高重要 user 记忆挤满 top5，
  验证 project 同归属重复事实仍能 NOOP（旧实现会 ADD）。

## 涉及文件

- `backend/memory/user_profile.py`
- `backend/memory/conflict.py`
- `backend/scheduler/evolution.py`（main / win7 各自实现）
- `backend/tests/unit/test_memory_reflection_p4.py`
- `backend/tests/unit/test_user_profile.py`
- `backend/tests/unit/test_memory_conflict_p3.py`
- `docs/technical/04-memory.md`

## 步骤

- [x] 1. 写本文档（两个 worktree）
- [x] 2. _select_candidates + 测试 → 两分支实现
- [x] 3. conflict 同归属候选 + 测试 → 两分支实现
- [x] 4. invalidate_entry + 画像 LLM 反思 + 测试 → 两分支实现
- [x] 5. 目标测试 / ruff / architecture-check / py39 compile
- [x] 6. 两分支提交并 push
