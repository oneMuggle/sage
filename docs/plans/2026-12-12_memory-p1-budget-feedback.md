# 记忆系统 P1 批次实施计划（预算回收 / 反馈闭环 / 候选缓存）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 回收分层记忆预算的空层额度、把用户反馈接入质量分与修剪保护、为候选全库打分加 TTL 缓存。

**Architecture:** ① `MemoryLayerBudget` 支持按"活跃层"归一化占比（空层额度分配给有内容的层），`get_context_with_hits` 改为先预取五层内容、再构建预算、最后渲染；② 质量分叠加 `memories_feedback`（👍 +0.10 / 👎 −0.15，👍 永不自动清理），列表/候选查询在打分前挂载反馈，修剪把 👍 记忆加入 `protected_ids`；③ 质量候选端点增加 60s 进程内 TTL 缓存，批量删除与反馈写入时失效。

**Tech Stack:** Python 3.10 / FastAPI / SQLite；pytest。

**Spec:** 记忆治理 P0 的后续建议（记忆文件 `sage-memory-bloat-diagnosis-2026-12-10.md` P1 项）与 `docs/technical/145-memory-quality-optimization.md`。前置批次的空层预算浪费、反馈未参与质量判定、候选接口每次全库打分是本次输入。

## Global Constraints

- **不新增数据库迁移**（全部使用既有表/列）。
- 后端测试使用 `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`；新代码保持 Python 3.8 语法（`typing.Optional/List/Dict`）。
- 所有新增逻辑 best-effort：反馈/缓存失败不得影响主流程。
- 修改后运行 `node scripts/architecture-check.mjs`，按 ratchet 更新 `architecture-baseline.json`（`split('\n').length` 口径）。
- 提交遵循 conventional commits，每任务独立 commit。

---

### Task 0: 工作区与基线

**Files:** 无代码改动

- [x] **Step 1: 安装前端依赖**

```bash
cd /home/fz/project/sage/.worktrees/feat-memory-p1-budget-feedback
npm install
```

- [x] **Step 2: 后端基线**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/chat/test_memory_budget.py \
  backend/tests/unit/test_memory_quality_scorer.py \
  backend/tests/unit/test_evolution_tasks.py -q
```

（若 `test_memory_budget.py` 路径不存在，用 `ls backend/tests/unit/chat | grep budget` 找到实际文件名。）

---

### Task 1: 分层预算空层回收

**Files:**
- Modify: `backend/chat/memory_layers.py`
- Modify: `backend/memory/manager.py`（`get_context_with_hits`，约 780-1010 行）
- Test: `backend/tests/unit/chat/test_memory_budget_reclaim.py`（新建）
- Test: `backend/tests/unit/chat/test_memory_budget.py`（如存在，追加用例）

**Interfaces:**
- Produces:
  - `layer_token_budgets(total_tokens: int, active_layers: Optional[Iterable[str]] = None) -> Dict[str, int]`
  - `MemoryLayerBudget(total_tokens, active_layers: Optional[Set[str]] = None)`

**背景：** P1-13 的固定占比（profile 20% / working 35% / summary 15% / episodic 15% / semantic 15%）在 working/summary 为空时把 50% 预算永久浪费。改为：有内容的层按原占比归一化分享全部预算；无内容的层额度为 0。

- [x] **Step 1: 写失败测试**

`backend/tests/unit/chat/test_memory_budget_reclaim.py`：

```python
"""P1: 分层预算空层额度回收。"""
from __future__ import annotations

from backend.chat.memory_layers import MemoryLayerBudget, layer_token_budgets


def test_inactive_layers_reclaim_zero_and_shares_sum_to_total() -> None:
    budgets = layer_token_budgets(
        1000, active_layers={"profile", "episodic", "semantic"}
    )
    assert budgets["working"] == 0
    assert budgets["summary"] == 0
    assert sum(budgets.values()) == 1000
    # episodic/semantic 原占比 0.15，profile 0.20 → 归一化后各 0.3
    assert budgets["episodic"] == 300
    assert budgets["semantic"] == 300
    assert budgets["profile"] == 400


def test_unknown_active_layers_are_ignored() -> None:
    budgets = layer_token_budgets(100, active_layers={"episodic", "nope"})
    assert budgets["episodic"] == 100
    assert budgets["profile"] == 0


def test_empty_active_set_yields_all_zero() -> None:
    budgets = layer_token_budgets(100, active_layers=set())
    assert set(budgets.values()) == {0}


def test_no_active_param_keeps_legacy_behaviour() -> None:
    budgets = layer_token_budgets(1000)
    assert budgets == {
        "profile": 200,
        "working": 350,
        "summary": 150,
        "episodic": 150,
        "semantic": 150,
    }


def test_budget_object_accepts_active_layers() -> None:
    plan = MemoryLayerBudget(1000, active_layers={"episodic"})
    assert plan.budgets["episodic"] == 1000
    assert plan.budgets["working"] == 0
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_memory_budget_reclaim.py -q`
Expected: FAIL（`unexpected keyword argument 'active_layers'` / 占比未归一化）。

- [x] **Step 3: 实现**

`backend/chat/memory_layers.py`：

```python
from typing import Dict, Iterable, Optional, Set


def layer_token_budgets(
    total_tokens: int,
    active_layers: Optional[Iterable[str]] = None,
) -> Dict[str, int]:
    """把记忆总预算按占比切到各层。

    ``active_layers`` 给定时：无内容的层额度为 0，有内容的层按原占比
    归一化分享全部预算（空层额度回收）。``None`` 保持 P1-13 旧口径。
    """
    if total_tokens <= 0:
        return {layer: 0 for layer in LAYER_SHARES}
    if active_layers is None:
        budgets = {
            layer: int(total_tokens * share) for layer, share in LAYER_SHARES.items()
        }
        budgets["working"] += total_tokens - sum(budgets.values())
        return budgets
    active: Set[str] = {str(layer) for layer in active_layers if layer in LAYER_SHARES}
    if not active:
        return {layer: 0 for layer in LAYER_SHARES}
    share_sum = sum(LAYER_SHARES[layer] for layer in active)
    budgets = {
        layer: (int(total_tokens * LAYER_SHARES[layer] / share_sum) if layer in active else 0)
        for layer in LAYER_SHARES
    }
    remainder = total_tokens - sum(budgets.values())
    if remainder:
        # 余数给预算最大的活跃层（LAYER_SHARES 顺序下首个最大，确定性）
        target = max(
            (layer for layer in LAYER_SHARES if layer in active),
            key=lambda layer: budgets[layer],
        )
        budgets[target] += remainder
    return budgets


@dataclass
class MemoryLayerBudget:
    total_tokens: int
    active_layers: Optional[Set[str]] = None
    budgets: Dict[str, int] = field(init=False)
    used: Dict[str, int] = field(init=False)

    def __post_init__(self) -> None:
        self.budgets = layer_token_budgets(self.total_tokens, self.active_layers)
        self.used = {layer: 0 for layer in self.budgets}
```

`backend/memory/manager.py`：重排 `get_context_with_hits` 为三段 —— **预取**（profile/project 快照、working_context、latest_ready、recent_episodic、recent_semantic）→ **构建预算**（按内容非空计算 `active_layers`）→ **渲染**（原逻辑顺序不变）。关键片段：

```python
        # 预取：先取数，再按活跃层归一化预算（空层额度回收）。
        profile_snapshot = ""
        project_snapshot = ""
        if self._tier_allowed("semantic"):
            try:
                from backend.memory.user_profile import get_user_profile

                store = get_user_profile()
                profile_store = (
                    store.get_snapshot_for(session_id) if session_id else store
                )
                profile_snapshot = profile_store.get_snapshot() or ""
            except Exception as exc:
                logger.debug(f"用户画像快照读取失败: {exc}")
            try:
                project_key = memory_scope.resolve_session_project_key(
                    getattr(self.episodic, "db", None), session_id
                )
                if project_key:
                    from backend.memory.project_profile import get_project_profile

                    project_snapshot = get_project_profile().get_snapshot(project_key) or ""
            except Exception as exc:
                logger.debug(f"项目画像快照读取失败: {exc}")

        active_layers: Set[str] = set()
        if profile_snapshot or project_snapshot:
            active_layers.add("profile")
        if working_context:
            active_layers.add("working")
        if latest_ready is not None and latest_ready.content:
            active_layers.add("summary")
        if recent_episodic:
            active_layers.add("episodic")
        if recent_semantic:
            active_layers.add("semantic")

        layer_plan = (
            MemoryLayerBudget(int(memory_budget_tokens), active_layers=active_layers)
            if memory_budget_tokens is not None and memory_budget_tokens > 0
            else None
        )
```

（`working_context` / `latest_ready` / `recent_*` 的获取代码整体上移，读取逻辑与 `track_access=True` 保持不变；渲染块原样使用这些变量。）

- [x] **Step 4: 运行测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_memory_budget_reclaim.py backend/tests/unit/chat/test_memory_budget.py -q
```

Expected: PASS（旧预算测试保持通过）。

- [x] **Step 5: 提交**

```bash
git add backend/chat/memory_layers.py backend/memory/manager.py backend/tests/unit/chat/test_memory_budget_reclaim.py
git commit -m "feat(memory): 分层预算回收空层额度（按活跃层归一化）"
```

---

### Task 2: 反馈接入质量分与候选/列表

**Files:**
- Modify: `backend/memory/quality_scorer.py`
- Modify: `backend/api/legacy_memory_list_routes.py`（三个分支在 enrich 前挂载反馈）
- Modify: `backend/api/legacy_memory_quality_routes.py`（候选排除 👍）
- Test: `backend/tests/unit/test_memory_quality_scorer.py`（追加）
- Test: `backend/tests/api/test_memory_quality_feedback.py`（新建）

**Interfaces:**
- Produces:
  - 常量 `FEEDBACK_BONUS_UP = 0.10`、`FEEDBACK_PENALTY_DOWN = 0.15`；
  - `MemoryQualityScorer` 读取记录字段 `user_feedback`（`'up'/'down'/'neutral'/None`）。

- [x] **Step 1: 写失败测试**

`test_memory_quality_scorer.py` 追加：

```python
def test_feedback_up_boosts_and_down_penalises() -> None:
    base = _mem(id="a", content="用户偏好使用 Python 编写后端服务")
    up = dict(base, user_feedback="up")
    down = dict(base, user_feedback="down")
    scorer = _scorer()
    assert scorer.calculate_quality_score(up) > scorer.calculate_quality_score(base)
    assert scorer.calculate_quality_score(down) < scorer.calculate_quality_score(base)


def test_feedback_up_never_auto_deleted() -> None:
    row = _mem(
        id="a",
        content="很短的旧记忆",
        importance=1,
        created_at=NOW_MS - 400 * 86_400_000,
        user_feedback="up",
    )
    assert _scorer().should_delete(row) is False
```

`backend/tests/api/test_memory_quality_feedback.py`：

```python
"""P1: 质量候选排除用户点赞（👍）记忆。"""
from __future__ import annotations

from typing import Any, Dict, List

from backend.api import legacy_memory_quality_routes as routes


class _FakeStore:
    def __init__(self, rows: List[Dict[str, Any]], db: Any = None) -> None:
        self.rows = rows
        self.db = db

    def get_all(self, limit: int = 2000):
        return list(self.rows)


def test_upvoted_candidate_is_excluded(monkeypatch) -> None:
    row = {
        "id": "m1",
        "content": "旧的低价值记忆",
        "importance": 1,
        "created_at": 0,
        "access_count": 0,
        "user_feedback": "up",
    }

    class _MM:
        episodic = _FakeStore([row])
        semantic = _FakeStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    result = routes.get_quality_candidates(limit=10, threshold=0.55)
    assert result["total"] == 0
```

（若 `attach_feedback` 尚未导入到该模块，Step 3 会添加导入；测试中的 monkeypatch 用于隔离数据库。）

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_memory_quality_scorer.py backend/tests/api/test_memory_quality_feedback.py -q`
Expected: FAIL（反馈不影响分数 / 候选未排除）。

- [x] **Step 3: 实现**

`quality_scorer.py`：

```python
#: 用户反馈对质量分的修正（👍 加分 / 👎 扣分），都是 0-1 分制。
FEEDBACK_BONUS_UP = 0.10
FEEDBACK_PENALTY_DOWN = 0.15


def _feedback_adjustment(memory: Dict[str, Any]) -> float:
    fb = memory.get("user_feedback")
    if fb == "up":
        return FEEDBACK_BONUS_UP
    if fb == "down":
        return -FEEDBACK_PENALTY_DOWN
    return 0.0
```

`calculate_quality_score`：

```python
        parts = self.score_breakdown(memory)
        score = sum(WEIGHTS[key] * value for key, value in parts.items())
        score += _feedback_adjustment(memory)
        return max(0.0, min(1.0, score))
```

`score_lower_bound` 同样在返回值前加 `_feedback_adjustment(memory)` 并 clamp。

`should_delete` 首行：

```python
        if memory.get("user_feedback") == "up":
            return False
```

`legacy_memory_list_routes.py`：在 episodic / semantic / all 三个分支里，取到 `episodic_items` / `semantic_items` 后、构建 scorer 与 enrich 之前调用：

```python
            attach_feedback(mm.episodic.db, episodic_items)
            attach_feedback(mm.episodic.db, semantic_items)
```

（`attach_feedback` 已在模块导入。分页后的 `attach_feedback(mm.episodic.db, page_items)` 保留，给 working/summary 行补 None。）

`legacy_memory_quality_routes.py`：

```python
from backend.memory.feedback_store import attach_feedback
```

在 `library` 组装后、构建 scorer 前：

```python
        attach_feedback(mm.episodic.db, [record for record, _ in library])
```

候选循环内最前面：

```python
            if record.get("user_feedback") == "up":
                continue
```

- [x] **Step 4: 运行测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_memory_quality_scorer.py backend/tests/api/test_memory_quality_feedback.py backend/tests/api/test_memory_quality_candidates_total.py backend/tests/api/test_legacy_memory_list_agent_filter.py -q
```

Expected: PASS。

- [x] **Step 5: 提交**

```bash
git add backend/memory/quality_scorer.py backend/api/legacy_memory_list_routes.py backend/api/legacy_memory_quality_routes.py backend/tests/unit/test_memory_quality_scorer.py backend/tests/api/test_memory_quality_feedback.py
git commit -m "feat(memory): 用户反馈接入质量分与候选（点赞不清理）"
```

---

### Task 3: 反馈保护修剪

**Files:**
- Modify: `backend/scheduler/evolution.py`（`_load_prunable_rows` 联查反馈；`run_async` 把 👍 并入 `protected_ids`）
- Test: `backend/tests/unit/test_evolution_pruning_staleness.py`（追加）

**Interfaces:**
- Consumes: `memories_feedback(memory_id, memory_type, feedback)`。
- Produces: 修剪行带 `user_feedback` 字段；👍 行进入 `protected_ids`。

- [x] **Step 1: 写失败测试**

在 `test_evolution_pruning_staleness.py` 追加：

```python
def _insert_feedback(db, memory_id: str, memory_type: str = "episodic", feedback: str = "up") -> None:
    db.get_connection().execute(
        "INSERT OR REPLACE INTO memories_feedback"
        "(id, memory_id, memory_type, feedback, reason, created_at)"
        " VALUES (?,?,?,?,?,?)",
        [f"{memory_type}:{memory_id}", memory_id, memory_type, feedback, None, 1],
    )
    db.get_connection().commit()


class TestFeedbackProtection:
    async def test_upvoted_low_value_memory_survives_hard_rule(self, setup_test_db):
        db = setup_test_db
        old = _now_ms() - 60 * MS_PER_DAY
        mid = _insert_episodic(
            db, content="用户点赞过的低价值记忆", importance=1, access_count=0, created_at=old
        )
        _insert_feedback(db, mid)

        await MemoryPruningTask(db=db).run_async()

        row = _fetch_episodic(db, mid)
        assert row is not None
        assert row["is_valid"] == 1

    async def test_upvoted_old_memory_not_age_archived(self, setup_test_db):
        db = setup_test_db
        old = _now_ms() - 200 * MS_PER_DAY
        mid = _insert_episodic(
            db, content="用户点赞过的老记忆", importance=3, access_count=0, created_at=old
        )
        _insert_feedback(db, mid)

        await MemoryPruningTask(db=db).run_async()

        assert _fetch_episodic(db, mid)["is_valid"] == 1
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_evolution_pruning_staleness.py -q -k FeedbackProtection`
Expected: FAIL（行被规则 3 硬删 / 被年龄归档）。

- [x] **Step 3: 实现**

`_load_prunable_rows` 的 SELECT 改为联查（保持列顺序与现有消费点兼容）：

```python
        cursor.execute(
            f"""
            SELECT e.id, e.content, e.importance, e.access_count, e.created_at,
                   e.accessed_at, e.tags, e.agent_id, f.feedback AS user_feedback
            FROM memories_episodic e
            LEFT JOIN memories_feedback f
              ON f.memory_id = e.id AND f.memory_type = 'episodic'
            WHERE e.is_valid = 1
              AND e.invalid_at IS NULL
              AND COALESCE(e.tags, '') NOT LIKE '%environment%'
            ORDER BY e.created_at DESC
            LIMIT ?
            """,
            [limit],
        )
```

`run_async` 在计算 `protected_ids |= retention_protected` 之后、构建 `protect_sql` 之前加入：

```python
        feedback_protected = {
            row.get("id")
            for row in prunable_rows
            if row.get("user_feedback") == "up"
        }
        if feedback_protected:
            protected_ids |= feedback_protected
            logger.info(f"用户点赞保护 {len(feedback_protected)} 条记忆")
```

（`should_delete` 已在 Task 2 对 👍 返回 False，质量合并双保险。）

- [x] **Step 4: 运行测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_evolution_pruning_staleness.py backend/tests/unit/test_evolution_tasks.py -q
```

Expected: 全 PASS。

- [x] **Step 5: 提交**

```bash
git add backend/scheduler/evolution.py backend/tests/unit/test_evolution_pruning_staleness.py
git commit -m "feat(memory): 用户点赞的记忆在修剪中受保护"
```

---

### Task 4: 质量候选打分 TTL 缓存

**Files:**
- Modify: `backend/api/legacy_memory_quality_routes.py`
- Modify: `backend/api/legacy_memory_feedback_routes.py`（反馈写入后失效缓存）
- Test: `backend/tests/api/test_memory_quality_cache.py`（新建）

**Interfaces:**
- Produces: `_invalidate_quality_candidates_cache() -> None`；模块常量 `_CANDIDATE_CACHE_TTL_S = 60.0`。

- [x] **Step 1: 写失败测试**

`backend/tests/api/test_memory_quality_cache.py`：

```python
"""P1: 质量候选全库打分 60s TTL 缓存。"""
from __future__ import annotations

from typing import Any, Dict, List

from backend.api import legacy_memory_quality_routes as routes


class _CountingStore:
    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self.rows = rows
        self.calls = 0
        self.db = None

    def get_all(self, limit: int = 2000):
        self.calls += 1
        return list(self.rows)


def _row(mid: str) -> Dict[str, Any]:
    return {
        "id": mid,
        "content": "旧的低价值记忆",
        "importance": 1,
        "created_at": 0,
        "access_count": 0,
    }


def test_second_call_within_ttl_hits_cache(monkeypatch) -> None:
    store = _CountingStore([_row("m1"), _row("m2")])

    class _MM:
        episodic = store
        semantic = _CountingStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    routes._invalidate_quality_candidates_cache()

    routes.get_quality_candidates(limit=10, threshold=0.55)
    routes.get_quality_candidates(limit=10, threshold=0.55)

    assert store.calls == 1


def test_invalidation_forces_rescan(monkeypatch) -> None:
    store = _CountingStore([_row("m1")])

    class _MM:
        episodic = store
        semantic = _CountingStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    routes._invalidate_quality_candidates_cache()

    routes.get_quality_candidates(limit=10, threshold=0.55)
    routes._invalidate_quality_candidates_cache()
    routes.get_quality_candidates(limit=10, threshold=0.55)

    assert store.calls == 2
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_quality_cache.py -q`
Expected: FAIL（第二次仍重扫 / `_invalidate_quality_candidates_cache` 不存在）。

- [x] **Step 3: 实现**

`legacy_memory_quality_routes.py`：

```python
import time

#: 候选全库打分的进程内缓存 TTL（秒）。860+ 条全库 O(N*M) 打分在
#: 快速切换筛选时重复触发，60s 内复用同一结果；写操作按需失效。
_CANDIDATE_CACHE_TTL_S = 60.0
_CANDIDATE_CACHE: Dict[str, Any] = {}


def _invalidate_quality_candidates_cache() -> None:
    _CANDIDATE_CACHE.clear()
```

`get_quality_candidates` 在参数 clamp 后、取库前：

```python
        cache_entry = _CANDIDATE_CACHE.get("candidates")
        now = time.monotonic()
        if (
            cache_entry is not None
            and cache_entry["threshold"] == safe_threshold
            and now - cache_entry["ts"] < _CANDIDATE_CACHE_TTL_S
        ):
            cached = cache_entry["items"]
            return {"items": cached[:safe_limit], "total": len(cached)}
```

计算完候选后写入缓存：

```python
        _CANDIDATE_CACHE["candidates"] = {
            "ts": now,
            "threshold": safe_threshold,
            "items": candidates,
        }
        return {"items": candidates[:safe_limit], "total": len(candidates)}
```

`batch_delete_memories` 成功删除后调用 `_invalidate_quality_candidates_cache()`。

`legacy_memory_feedback_routes.py` 在 upsert 反馈成功后：

```python
    try:
        from backend.api.legacy_memory_quality_routes import (
            _invalidate_quality_candidates_cache,
        )

        _invalidate_quality_candidates_cache()
    except Exception:  # noqa: BLE001 — 缓存失效失败不影响反馈写入
        pass
```

- [x] **Step 4: 运行测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_quality_cache.py backend/tests/api/test_memory_quality_feedback.py backend/tests/api/test_memory_quality_candidates_total.py -q
```

Expected: PASS。

- [x] **Step 5: 提交**

```bash
git add backend/api/legacy_memory_quality_routes.py backend/api/legacy_memory_feedback_routes.py backend/tests/api/test_memory_quality_cache.py
git commit -m "perf(memory): 质量候选打分加 60s TTL 缓存并在写操作后失效"
```

---

### Task 5: 文档、架构棘轮与最终验证

**Files:**
- Modify: `docs/technical/145-memory-quality-optimization.md`（追加 §9 P1 批次）
- Modify: `docs/technical/README.md`（145 行简介追加 P1）
- Modify: `architecture-baseline.json`
- Modify: 本计划（勾选）

- [x] **Step 1: 文档**

在 §145 末尾（§8 之后）追加：

```markdown
## 九、P1 记忆预算与反馈闭环批次（2026-12-12）

| 问题 | 修复 |
|---|---|
| 分层预算空层不回收（working+summary 空时浪费 50%） | `layer_token_budgets(total, active_layers)`：无内容层额度 0，有内容层按占比归一化；`get_context_with_hits` 改为先预取再构建预算再渲染 |
| 用户反馈不参与质量判定 | 质量分叠加 👍 +0.10 / 👎 −0.15；👍 记忆 `should_delete` 恒 False；列表/候选在打分前挂载 `user_feedback`，候选排除 👍 |
| 👍 记忆仍可能被修剪 | `_load_prunable_rows` 联查 `memories_feedback`，👍 行加入 `protected_ids`（硬规则/年龄归档/质量合并全部豁免） |
| 候选全库打分被频繁触发 | 候选结果 60s 进程内 TTL 缓存，批量删除与反馈写入后失效 |
```

- [x] **Step 2: 架构棘轮**

```bash
cd /home/fz/project/sage/.worktrees/feat-memory-p1-budget-feedback
node scripts/architecture-check.mjs
```

按输出更新 `architecture-baseline.json`（只升不降）。

- [x] **Step 3: 全量目标测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/chat/test_memory_budget_reclaim.py \
  backend/tests/unit/chat/test_memory_budget.py \
  backend/tests/unit/test_memory_quality_scorer.py \
  backend/tests/api/test_memory_quality_feedback.py \
  backend/tests/api/test_memory_quality_candidates_total.py \
  backend/tests/api/test_memory_quality_cache.py \
  backend/tests/api/test_legacy_memory_list_agent_filter.py \
  backend/tests/unit/test_evolution_pruning_staleness.py \
  backend/tests/unit/test_evolution_tasks.py -q
```

- [x] **Step 4: 勾选计划并提交**

把本文件 `[ ]` 改为 `[x]`，然后：

```bash
git add docs/technical/145-memory-quality-optimization.md docs/technical/README.md architecture-baseline.json docs/plans/2026-12-12_memory-p1-budget-feedback.md
git commit -m "docs(memory): 归档 P1 预算与反馈批次并更新架构基线"
```

---

## 风险与回滚

- **预算回收**：`active_layers=None` 路径保持旧行为；仅在有预算且已知内容时启用归一化。回滚 = revert Task 1。
- **反馈修正**：仅影响质量分/候选/自动修剪；用户可恢复（软失效）。👍 保护为 fail-safe（保护更多）。回滚 = revert Task 2/3。
- **缓存**：TTL 60s，写操作主动失效；最坏情况是 60s 内看到稍旧候选。回滚 = revert Task 4。

## release/win7 同步注意

- 无 schema 迁移；新代码保持 py38 语法。
- win7 的 `evolution.py` 有独立 `_prune_low_quality_memories`（软失效），cherry-pick 时保持其保留策略/点赞保护语义一致；`architecture-baseline.json` 按 win7 实测值单独更新。
