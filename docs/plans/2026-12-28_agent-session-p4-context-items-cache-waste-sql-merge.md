# 会话 0129a189 P4 批次：上下文构成条目明细 + 会话级缓存浪费账本 + 会话组 SQL 原子 merge

> **For agentic workers:** 按任务逐个 TDD（先写失败测试 → 最小实现 → 通过 → commit）。
> 每任务一个 commit，message 用 conventional commits。

**Goal:** 补齐会话 0129a189 复盘剩余 backlog 的前三项：① 上下文分类明细的**条目级**构成（ZCode context-composition 的 items：工具/技能名 + 大小）；② **会话级缓存浪费账本**（pi cache-stats：累计 miss 次数/token/成本 + 按原因分解）；③ `record_session_groups` 从进程内锁升级为 **SQLite `BEGIN IMMEDIATE` 原子读-改-写**（多进程/多 worker 安全）。

**Architecture:**
- T1：`backend/chat/context_breakdown.py` 新增 `compute_category_items`（tools 按单工具 schema 序列化估算、skills 按 `<available-skills>` 行解析），`build_breakdown_snapshot` 落 `items` 字段并按校准系数等比缩放；ContextMeter 类别行可展开显示 top 条目。
- T2：新模块 `backend/chat/cache_waste_ledger.py`（纯函数 `summarize_cache_waste` + fail-open DB 读取 `load_session_cache_waste`），`usage_tracker.session_summary` 一行接线 `cache_waste` 字段；ContextMeter 显示账本摘要。
- T3：`backend/tools/tool_groups.py::record_session_groups` 的读-改-写包进 `_SQLITE_LOCK` + `BEGIN IMMEDIATE` 事务（复用 `research_pipeline/store.py` 的既有模式），删除 `_SESSION_GROUPS_LOCK`。

**Tech Stack:** Python 3.8+（win7 LTS 兼容：`Dict`/`List` typing，不用 `X | Y`）、SQLite WAL、React + Vitest。

**Spec:** 本文件（无独立 spec；沿用 [[sage-session-0129a189-analysis]] 复盘结论与 /home/fz/project/agent 对标：ZCode context-composition、pi cache-stats）。

## Global Constraints

- Python 3.8 兼容：`from __future__ import annotations` + `typing` 老式注解；`python scripts/check_py38_compat.py` 0 violations。
- 宽泛 `except Exception` 必须有 `# noqa: BLE001 — 原因` 且不能只 pass/return（`python scripts/check_silent_exceptions.py`）。
- 架构棘轮：`usage_tracker.py` 当前 wc=1248（基线 1249=wc+1，0 余量）——T2 接线新增的行数必须等量压缩既有注释/合并行，保持 ≤1248；新模块 `cache_waste_ledger.py` < 800 行。
- `cd backend && python -m ruff check .` 全绿；测试用 `/home/fz/anaconda3/envs/sage-backend/bin/python`。
- 无键值敏感数据、不接触消息正文（content-free）。
- 前端测试 `npx vitest run src/widgets/chat/__tests__/...`。

---

### Task 1: 上下文分类条目明细（context-composition items）

**Files:**
- Modify: `backend/chat/context_breakdown.py`
- Modify: `src/shared/api/usageApi.ts`
- Modify: `src/widgets/chat/ContextMeter.tsx`
- Test: `backend/tests/unit/chat/test_context_breakdown.py`
- Test: `src/widgets/chat/__tests__/ContextMeter.items.test.tsx`（新文件）

**Interfaces:**
- Consumes: 既有 `compute_context_breakdown` / `calibrate_breakdown` / `build_breakdown_snapshot` 签名不变。
- Produces:
  - `MAX_CATEGORY_ITEMS = 20`、`MAX_ITEM_NAME_CHARS = 200`。
  - `compute_category_items(messages, tools=None) -> Dict[str, List[Dict[str, Any]]]`：`{"tools": [{"name","tokens"}...], "skills": [...]}`（各类降序、截断 20 条；空类别不出键）。
  - `build_breakdown_snapshot` 返回值新增 `items` 字段（无条目时不出键）；`calibrated=True` 时 `tokens` 按 `actual_prompt_tokens / est_total` 等比缩放取整。
  - 前端 `ContextBreakdown.items?: Record<string, ContextBreakdownItem[]>`，`ContextBreakdownItem = { name: string; tokens: number }`。

**Steps:**

- [x] Step 1：在 `test_context_breakdown.py` 写失败测试：
  - `test_tool_items_sorted_desc_and_capped`：25 个不同大小的 tool schema（不同 description 长度）→ `items["tools"]` 长度 20、降序、第一名对应该最大的 tool、`tokens > 0`。
  - `test_tool_item_name_truncated_to_200`：构造 >200 字符的 tool 名 → item name 长度 == 200。
  - `test_skill_items_parsed_from_skills_block`：`<available-skills>` 块含 2 条 `- /name：desc` → `items["skills"]` 含两技能名且 tokens>0；闭合标签不混入。
  - `test_category_items_empty_when_none`：无 tools、无 skills 块 → `compute_category_items(...) == {}`。
  - `test_snapshot_includes_items_and_scales`：`build_breakdown_snapshot(_messages(), _TOOLS, actual_prompt_tokens=2*est_total)` → `items` 存在且各 item tokens 翻倍（round）；无 tools/无 skills 时 snapshot 不含 `items` 键。
- [x] Step 2：运行 `pytest backend/tests/unit/chat/test_context_breakdown.py -q`（RED：`ImportError: compute_category_items` / 断言失败）。
- [x] Step 3：实现 `_truncate_name` / `_tool_items` / `_skill_items` / `compute_category_items`（skills 解析用 `^- /(?P<name>[^\s:：]+)[:：]`，块取到闭合标签之前；条目按行累积估算），`build_breakdown_snapshot` 末尾并入 `items`（`scale` 与 `sources` 共用一次计算）；`__all__` 加 `compute_category_items`。
- [x] Step 4：运行同命令（GREEN）。
- [x] Step 5：前端——`usageApi.ts` 加 `ContextBreakdownItem` 与 `items?`；`ContextMeter.tsx` 把类别行抽成可展开行（有 items 才可点，点击显示条目 name + tokens；testid：`context-meter-category-toggle-<key>` / `context-meter-category-items-<key>` / `context-meter-category-item-<key>`）。
- [x] Step 6：新文件 `ContextMeter.items.test.tsx`（仿 `ContextMeter.sources.test.tsx` 的 `usageFixture`）：有 `items.tools` 时点击展开列出最大工具与 token；无 items 的类别行不可展开；展开文案含「本地估算」说明。
- [x] Step 7：运行 `npx vitest run src/widgets/chat/__tests__/ContextMeter`（含既有 ContextMeter 全部测试不回归）。
- [x] Step 8：Commit：`feat(chat): 上下文分类明细增加条目级构成（工具/技能名+大小）`

---

### Task 2: 会话级缓存浪费账本（pi cache-stats）

**Files:**
- Create: `backend/chat/cache_waste_ledger.py`
- Modify: `backend/services/usage_tracker.py`（`session_summary` 接线；净增行数必须被等量压缩抵消）
- Modify: `src/shared/api/usageApi.ts`
- Modify: `src/widgets/chat/ContextMeter.tsx`
- Test: `backend/tests/unit/chat/test_cache_waste_ledger.py`（新文件）
- Test: `src/widgets/chat/__tests__/ContextMeter.test.tsx`（追加 1 个用例）

**Interfaces:**
- Produces（纯函数，content-free）:
  - `NOISE_FLOOR_TOKENS = 1024`、`DEFAULT_LEDGER_WINDOW = 500`、`MAX_MISS_DETAILS = 10`、`REASON_KEYS = ("route_changed", "ttl_expired", "history_rewrite", "unknown")`。
  - `summarize_cache_waste(samples, compaction_times_ms, ttl_seconds, *, pricing_lookup=None, noise_floor_tokens=NOISE_FLOOR_TOKENS, max_samples=DEFAULT_LEDGER_WINDOW, max_details=MAX_MISS_DETAILS) -> Dict[str, Any]`，返回：
    ```python
    {
      "samples": int, "miss_count": int, "missed_tokens": int, "missed_cost_usd": float,
      "by_reason": {reason: {"count": int, "missed_tokens": int}, ...},  # 四键恒在
      "misses": [{"at_ms", "missed_tokens", "idle_seconds", "reason", "model_changed", "endpoint_changed"}, ...],  # 最近 max_details 条
    }
    ```
  - `load_session_cache_waste(session_id, *, limit=500) -> Dict[str, Any]`：读 `usage_events`（`session_id=? AND task_id IS NULL`，最近 limit 条，含 model/endpoint_id/prompt_tokens/cached_tokens/cache_read_tokens/cache_creation_tokens/created_at）+ `compaction_events` 时间戳，调 `summarize_cache_waste`；`pricing_lookup` 用 `usage_tracker.pricing_for_model`（函数内懒导入）；fail-open 返回零值骨架。
- 语义（pi `detectMiss`/`scan` 移植 + Sage 归因扩展）：
  - 相邻样本按 `created_at_ms` 升序；`hit = max(cache_read_tokens, cached_tokens)`；
  - reported-cache 粘性门控：`cache_read + cache_creation > 0` 记 `reported_cache=True`；`curr hit == 0` 且此前从未 reported → 不计数（无缓存能力的 provider 不误报）；
  - `(prev, curr]` 内有 compaction 事件 → 豁免（上下文合法改变，不计浪费）；
  - `missed = min(prev.prompt, curr.prompt) - hit`，`missed <= noise_floor_tokens(1024)` 不计数；
  - 原因优先级：`route_changed`（model 或 endpoint_id 变化）→ `ttl_expired`（gap > ttl）→ `history_rewrite`（curr.prompt < prev.prompt*0.8）→ `unknown`；
  - 成本：`missed_tokens * input_price * (1 - 0.1) / 1e6`（pricing 未知/无 lookup → 不累加）。
- Consumes: `usage_tracker.session_summary` 追加 `"cache_waste": load_session_cache_waste(session_id)`（+1 行；顶部 import +1 行；压缩 2 行既有注释抵消以守 1248 行）。

**Steps:**

- [x] Step 1：写失败测试 `test_cache_waste_ledger.py`：
  - 纯函数：空/单样本零骨架；warm 对不计数；reported 后全 miss 计数（reason `unknown`）；missed <= 1024 不计数；从未 reported 的 provider 不计数；compaction 豁免；model 变化 → `route_changed` + `model_changed=True`；endpoint 变化 → `route_changed` + `endpoint_changed=True`；gap>ttl → `ttl_expired`；prompt 缩水 <80% → `history_rewrite`；`pricing_lookup=(10.0,30.0)` → `missed_cost_usd == round(missed*10*0.9/1e6, 6)`；`by_reason` 四键恒在且与 `miss_count` 自洽；`misses` 截断 max_details、取最近；`max_samples` 窗口截旧。
  - DB 接线（`setup_test_db` + `ensure_session`，仿 `test_cache_warm_observation.py::_seed`）：种 2 条 usage（第二条 cache_read=0）→ `load_session_cache_waste(sid)["miss_count"] == 1`；`UsageTracker().session_summary(sid)["cache_waste"]["miss_count"] == 1`；monkeypatch `backend.data.database.get_database` 抛错 → 零骨架不抛。
- [x] Step 2：运行 `pytest backend/tests/unit/chat/test_cache_waste_ledger.py -q`（RED）。
- [x] Step 3：实现 `cache_waste_ledger.py`（`_has_compaction_between` 可复用 `cache_warm_observation` 的 bisect 思路；模块注释说明与 `prompt_cache_attribution`/`cache_warm_observation` 的分工：前者看最近一对、后者只看 TTL 过期、本模块是全会话累计账本）；`usage_tracker.py` 顶部 import + `session_summary` dict 一行接线，并压缩等量注释行保持 wc ≤ 1248。
- [x] Step 4：`pytest backend/tests/unit/chat/test_cache_waste_ledger.py backend/tests/unit/test_usage_tracker.py backend/tests/unit/chat/test_cache_warm_observation.py -q`（GREEN）＋ `node scripts/architecture-check.mjs`（usage_tracker 不超基线）。
- [x] Step 5：前端——`usageApi.ts` 加 `CacheWaste`/`CacheWasteReasonStat`/`CacheWasteMissDetail` 与 `SessionUsage.cache_waste?`；`ContextMeter.tsx` `CompactionStatsBlock` 加 `cacheWaste` prop（`miss_count > 0` 才显示，一行摘要：N 次 · X tokens · 约 $Y（原因分解），testid `context-meter-cache-waste`；空态门控把 `hasWaste` 并进 early-return 条件）。
- [x] Step 6：`ContextMeter.test.tsx` 追加用例：`cache_waste: {miss_count: 2, missed_tokens: 50000, missed_cost_usd: 0.45, by_reason: {ttl_expired: {count: 1, missed_tokens: 30000}, unknown: {...}}, misses: []}` → 弹层含「缓存浪费」「2 次」「50.0k」「$0.45」；`miss_count: 0` 时不渲染该行。
- [x] Step 7：`npx vitest run src/widgets/chat/__tests__/ContextMeter`（GREEN）。
- [x] Step 8：Commit：`feat(usage): 会话级缓存浪费账本（累计 miss 次数/token/成本 + 按原因分解）`

---

### Task 3: record_session_groups SQLite 原子读-改-写（多进程安全）

**Files:**
- Modify: `backend/tools/tool_groups.py`
- Test: `backend/tests/unit/test_tool_groups.py`

**Interfaces:**
- Consumes: `backend.data.database._SQLITE_LOCK`（RLock）、`get_database().get_connection()`（`_LockedConnection` 代理，`__getattr__` 透传 `in_transaction`）、`SessionRepository.get/update`（update 内部 `conn.commit()`）。
- Produces: `record_session_groups(session_id, groups)` 签名不变；语义升级——读-改-写在 `with _SQLITE_LOCK:` + `conn.execute("BEGIN IMMEDIATE")` 事务内完成；`conn.in_transaction` 为真时跳过本次持久化（不嵌套事务，fail-open）；异常回滚后照旧 fail-open。删除 `_SESSION_GROUPS_LOCK` 与旧注释（同步更新模块顶部「作用域 = 单进程」的注释）。

**Steps:**

- [x] Step 1：写失败测试 `test_record_session_groups_holds_write_txn_during_merge(setup_test_db, monkeypatch)`：
  - `SessionRepository().create("s-txn")` 建真会话；`db_path = get_database().db_path`；
  - 包装 `SessionRepository.get`：调用真实 get 后，用 `sqlite3.connect(db_path, timeout=0.05)` 开第二连接执行 `BEGIN IMMEDIATE` → 断言 `pytest.raises(sqlite3.OperationalError)`（写锁已被我方事务持有 → 并发写者必须等待，读改写窗口不可穿插）；
  - 调 `record_session_groups(sid, ["office"])` 后恢复 get，断言最终 metadata `tool_groups == ["office"]`。
  - 旧实现（无事务）下第二连接能拿到写锁 → 测试失败。
- [x] Step 2：运行 `pytest backend/tests/unit/test_tool_groups.py -q`（RED：新用例失败，旧用例仍绿）。
- [x] Step 3：按 Interfaces 改写 `record_session_groups`；保留 `_parse_session_meta_row` 解析失败不回写（review M5）与去重保序；成功路径 `repo.update(...)` 后补 `conn.commit()` 兜底（repo.update 已 commit 时为 no-op；mock 测试中 fake update 不 commit 也能闭合事务）；`row is None` / `merged == current` / 解析失败路径 `conn.rollback()`。
- [x] Step 4：`pytest backend/tests/unit/test_tool_groups.py -q`（GREEN，含既有 `test_record_session_groups_serialized` 与 `test_record_session_groups_parse_failure_no_overwrite`）。
- [x] Step 5：Commit：`fix(tools): record_session_groups 改为 SQLite BEGIN IMMEDIATE 原子读改写（多进程安全）`

---

## 门禁（全部任务后）

- [x] `cd backend && /home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/unit/chat/test_context_breakdown.py tests/unit/chat/test_cache_waste_ledger.py tests/unit/chat/test_cache_warm_observation.py tests/unit/test_usage_tracker.py tests/unit/test_tool_groups.py -q`
- [x] `node scripts/architecture-check.mjs`（usage_tracker ≤ 基线；新文件 <800）
- [x] `/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_py38_compat.py`（0 violations）
- [x] `/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_silent_exceptions.py`（39/39+）
- [x] `cd backend && /home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check .`
- [x] `npx vitest run src/widgets/chat/__tests__/ContextMeter`（全绿）
- [ ] python-reviewer 评审 → 修复 → push + PR → CI 绿 → squash merge main → win7 cherry-pick 同步 → 文档归档 §260（`docs/technical/260-agent-session-p4-context-items-cache-waste.md` + README 目录 + 删除本计划）→ 清理分支/worktree → 更新记忆。

## 剩余 backlog（本批不做）

- LSP 只读工具（deepseek-harness tool-lsp）
- subagent 里 `session_read` 的权限/预算细化
