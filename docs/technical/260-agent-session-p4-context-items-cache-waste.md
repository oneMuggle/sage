# 260 — 会话 0129a189 P4 批次：上下文构成条目明细 + 会话级缓存浪费账本 + 会话组 SQL 原子 merge

> 来源：§259 长尾 backlog 前三项（承接 [§256](./256-agent-session-p0-downgrade-grounding.md) / [§257](./257-agent-session-p1-tools-accounting.md) / [§258](./258-agent-session-p2-deferred-rpc-session-groups.md) / [§259](./259-agent-session-p3-session-refs-read-stale-result-cap.md)）。
> 交付：PR #4088（squash `171cfa093`）；win7 同步 #4089（cherry-pick，零冲突）；评审修复 `8a25d2dc9` 随 squash 进入。

## 1. 背景

- ContextMeter 的上下文分类明细只有类别总数（`tools` 一个桶），无法定位是哪些工具/技能占据大头（会话 0129a189：90 个工具 schema ≈ 15.3k tokens）→ 对标 ZCode context-composition 的 items（条目名+大小，top-N）。
- 缓存观测已有「最近一对归因」（`prompt_cache_attribution`）与「TTL 过期机会」（`cache_warm_observation`），缺全会话累计的「缓存浪费账本」（miss 次数 / 浪费 token / 多花美元 / 按原因分解）→ 对标 pi `cache-stats.ts`（`computeCacheWaste`）。
- `record_session_groups` 的并发保护是进程内 `threading.Lock`（[§258](./258-agent-session-p2-deferred-rpc-session-groups.md) 明示多进程需 SQL 原子 merge）→ 升级为 SQLite `BEGIN IMMEDIATE` 事务内读-改-写。

## 2. 改动

### 2.1 上下文分类条目明细（`backend/chat/context_breakdown.py` + ContextMeter）
- `compute_category_items(messages, tools)`：`tools` 逐工具 schema 序列化估算、`skills` 按 `<available-skills>` 条目行解析；降序 top-20（`MAX_CATEGORY_ITEMS`）、名字 ≤200 字（`MAX_ITEM_NAME_CHARS`）；空类别不出键。
- 技能条目行正则 `^- /(?P<name>[^\s:：]+)(?:[:：]|$)`——兼容预算截断产生的仅名字行 `- /b`（单独成条，不并入上一条；评审 M2）。
- `build_breakdown_snapshot` 新增可选 `items` 键；`calibrated=True` 时条目 tokens 按 `actual_prompt_tokens / est_total` 等比缩放（round）；无条目不出键（旧快照 / 无 tools 无技能块向后兼容）。
- 前端：`usageApi.ts` 加 `ContextBreakdownItem` + `ContextBreakdown.items?`；`ContextMeter.tsx` 类别行抽 `CategoryRow`——有 items 时可点击展开（`context-meter-category-toggle-<key>` / `-items-` / `-item-` testid），标注「本地估算」。

### 2.2 会话级缓存浪费账本（`backend/chat/cache_waste_ledger.py` + `usage_tracker`）
- 纯函数 `summarize_cache_waste(samples, compaction_times_ms, ttl_seconds, *, pricing_lookup=None, noise_floor_tokens=1024, max_samples=500, max_details=10)`：
  - 相邻主链路样本（按 created_at 升序）：`hit = max(cache_read_tokens, cached_tokens)`；`missed = min(prev.prompt, curr.prompt) − hit`，`≤ 1024` 不计数（pi noise floor）；
  - reported-cache 粘性门控：`hit + cache_creation_tokens > 0` 记 reported（含 legacy `cached_tokens` 别名——评审 M1）；从未 reported 的 provider 不误报；
  - `(prev, curr]` 内有 compaction 事件 → 豁免（上下文合法改变，不是浪费）；
  - 原因优先级：`route_changed`（model/endpoint_id 变化）→ `ttl_expired`（gap > TTL）→ `history_rewrite`（prompt 缩水 <80%）→ `unknown`；
  - 成本：`missed × 输入价 × (1 − 0.1) / 1e6`（缓存读按输入价 10%，与 `CACHE_INPUT_PRICE_FACTOR` 同口径）；定价未知不累加；
  - 返回 `{samples, miss_count, missed_tokens, missed_cost_usd, by_reason（四键恒在）, misses（最近 max_details 条：at_ms/missed_tokens/idle_seconds/reason/model_changed/endpoint_changed）}`；compaction 时间戳非数值容错（评审 L5）。
- `load_session_cache_waste(session_id, *, limit=500)`：读 `usage_events`（`session_id=? AND task_id IS NULL`）+ `compaction_events`；**整函数 fail-open**（DB / TTL 解析 / 汇总 / 定价任一异常 → 零值骨架——评审 M3）；`max_samples=limit`（评审 L1）。
- `usage_tracker.session_summary` 接线 `"cache_waste"` 字段（`usage_tracker.py` 守 1248 行棘轮——压缩注释抵消 import+接线）。
- 前端：`usageApi.ts` 加 `CacheWaste` / `CacheWasteReasonStat` / `CacheWasteMissDetail`；`ContextMeter` 的 `CompactionStatsBlock` 显示「缓存浪费（本会话）N 次 · tokens · 约 $Y（原因分解）」（`context-meter-cache-waste`），`miss_count == 0` 不渲染。

### 2.3 会话组 SQL 原子读-改-写（`backend/tools/tool_groups.py`）
- `record_session_groups`：`with _SQLITE_LOCK:` + `conn.execute("BEGIN IMMEDIATE")` 包住 repo.get → merge → repo.update（update 内含 commit，末尾 `conn.commit()` 兜底闭合事务），异常 `rollback` 后 fail-open；`conn.in_transaction` 为真时跳过本次持久化（不嵌套事务）。
- 删除进程内 `_SESSION_GROUPS_LOCK`（由事务 + `_SQLITE_LOCK` 取代）；多进程/多 worker 并发写同一会话不再互相覆盖丢组。

## 3. 测试与门禁

- 新增/更新：`test_context_breakdown.TestCategoryItems`（+6：工具条目排序/截断、名字 200 截断、技能条目、仅名字行不并入上一条、空输入、快照缩放与无条目无键）；`test_cache_waste_ledger.py`（新，19：纯函数口径全套 + legacy cached 别名 + compaction 容错 + DB 接线 + task 行忽略 + fail-open ×2 + limit 窗口）；`test_tool_groups`（+1：第二 sqlite3 连接在合并窗口内拿不到写锁的原子性证明）；前端 `ContextMeter.items.test.tsx`（新 2）+ `ContextMeter.test.tsx`（+2 账本展示 / 零态不渲染）。
- 回归：backend 171 passed（context_breakdown / cache_waste / cache_warm / usage_tracker / tool_groups / usage_persistence / prompt_cache_attribution / usage_routes）；前端 ContextMeter 22 passed；tsc 全绿。
- 门禁：architecture-check（usage_tracker 1248/1249 基线）、check_py38_compat 0 violations、silent-exception 39/39、ruff 全绿。
- 评审（python-reviewer）：0 CRITICAL / 0 HIGH / 3 MEDIUM + 5 LOW；MEDIUM 全修（M1 legacy cached 别名门控 / M2 技能仅名字行 / M3 账本整函数 fail-open），L1（limit↔max_samples）与 L5（compaction 时间戳容错）一并修。

## 4. 未做（backlog）

LSP 只读工具（deepseek-harness tool-lsp）、subagent 里 `session_read` 的权限/预算细化。
