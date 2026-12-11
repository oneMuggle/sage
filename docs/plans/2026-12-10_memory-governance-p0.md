# 记忆治理 P0 批次实施计划（工作记忆 / 会话摘要 / 低质量候选 / 防膨胀）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 让记忆页的「工作记忆 / 会话摘要 / 低质量候选」三个分类真正产生条目，并止住记忆库只增不减的反馈回路。

**Architecture:** 不新增数据库迁移，全部在现有表/字段上完成：① 主聊天流把每轮 user/assistant 消息写入 `WorkingMemory`，超 3000 token 走既有 `ConsolidationPipeline` 生成 `session_summaries`；② 聊天压缩（`_persist_compaction`）的 LLM 摘要同步写一条 `session_summaries`；③ 低质量候选阈值从 0.4 校准到 0.55 并返回候选总数；④ 修剪任务用 `accessed_at` 陈旧度替代 `access_count=0` 免疫条件，新增年龄软归档与 semantic 容量上限；⑤ 自动抽取加同批去重、会话日配额与「只记长期事实」提示；⑥ 新增治理统计端点与设置页治理面板（复用已有 `POST /scheduled/evolution/{name}/run` 手动触发）。

**Tech Stack:** Python 3.10（主线）/ FastAPI / SQLite；React + TypeScript + zustand + vitest；Electron IPC（`electron/commandRoutes/memory.ts`）。

**Spec:** 本会话诊断结论（记忆文件 `sage-memory-bloat-diagnosis-2026-12-10.md`）与 `docs/technical/145-memory-quality-optimization.md`。目标问题：内网 Win7 部署版 860 条记忆只增不减，工作记忆/会话摘要/低质量候选恒空。

## Global Constraints

- **不新增数据库迁移**；semantic 表没有 `session_id`/`access_count`/`importance` 列，相关逻辑只能按 `created_at`/`invalid_at` 排序。
- 后端测试一律使用 `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`。
- 所有新代码保持 Python 3.8 可解析（为后续 cherry-pick 到 release/win7 铺路）：新代码用 `typing.Optional/List/Dict`，不用 `X | None`、`match`。
- 记忆写入/摘要/修剪等增强逻辑全部 **best-effort**：异常只 `logger.warning`，不得影响聊天主流程或压缩结果。
- 新增后端端点必须同步在 `electron/commandRoutes/memory.ts` 注册 IPC 路由，并执行 `npm run ipc:manifest`；IPC 契约测试 `electron/__tests__/commands.test.ts` 必须绿。
- 修改后端/前端文件后执行 `node scripts/architecture-check.mjs`，按 ratchet 协议把 `architecture-baseline.json` 中受影响文件的行数改为当前实测值（`split('\n').length` 口径）。
- 提交遵循 conventional commits；每个任务独立 commit。

---

### Task 0: 工作区准备与基线

**Files:**
- 无代码改动

- [x] **Step 1: 安装前端依赖（worktree 首次）**

```bash
cd /home/fz/project/sage/.worktrees/feat-memory-governance-p0
npm install
```

- [x] **Step 2: 后端基线测试（目标子集）**

```bash
cd /home/fz/project/sage/.worktrees/feat-memory-governance-p0
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_memory_quality_scorer.py \
  backend/tests/unit/test_evolution_tasks.py \
  backend/tests/api/test_legacy_memory_list_agent_filter.py -q
```

Expected: 全部 PASS（若有个别已知环境性失败，记录失败集合作为基线）。

- [x] **Step 3: 前端基线测试（目标子集）**

```bash
cd /home/fz/project/sage/.worktrees/feat-memory-governance-p0
npm run test -- --run src/widgets/memory/__tests__/MemoryBrowser.test.tsx
```

Expected: PASS。

---

### Task 1: 主聊天流写入工作记忆 + 压缩触发 + summary_store 接线

**Files:**
- Modify: `backend/api/chat_session_lifecycle.py:732`（`_extract_legacy_chat_memory` 内新增写入）
- Modify: `backend/memory/manager.py:415-432`（`consolidate` 构造 pipeline 时传入 `summary_store`）
- Test: `backend/tests/unit/api/test_legacy_working_memory_wiring.py`（新建）

**Interfaces:**
- Consumes: `get_memory_manager()`（`backend.memory`）、`MessageRepository().get_active_segment_id(session_id)`、`MemoryManager.add_to_working(role, content, session_id=None, segment_id=0)`、`MemoryManager.consolidate(session_id) -> Awaitable`。
- Produces: `_record_legacy_working_memory(request_id, session_id, user_text, assistant_text, segment_id=0) -> Awaitable[None]`（模块级，供测试直接调用）。

**背景：** 桌面主聊天走 `/chat/stream`（`backend/api/legacy_routes.py:427`），此前从不写 `WorkingMemory`，导致工作记忆恒空、3000-token 压缩永不触发。legacy 非流式 agent（`backend/core/legacy/agent.py:903,941`）已有同款写入，可直接对齐。

- [x] **Step 1: 写失败测试**

```python
"""Task 1: 主聊天流把一轮对话写入工作记忆并在超阈值时触发压缩。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from backend.api import chat_session_lifecycle as lifecycle


class _FakeWorking:
    def __init__(self) -> None:
        self.messages: List[Dict[str, Any]] = []
        self.total_tokens = 0

    def total_tokens_for(self, session_id: str) -> int:
        return self.total_tokens


class _FakeManager:
    def __init__(self) -> None:
        self.working = _FakeWorking()
        self.consolidated: List[str] = []

    def add_to_working(self, role: str, content: str, session_id: str = None, segment_id: int = 0) -> None:
        self.working.messages.append(
            {"role": role, "content": content, "session_id": session_id, "segment_id": segment_id}
        )

    async def consolidate(self, session_id: str = None) -> None:
        self.consolidated.append(session_id or "")


@pytest.fixture()
def fake_manager(monkeypatch: pytest.MonkeyPatch) -> _FakeManager:
    mgr = _FakeManager()
    monkeypatch.setattr(lifecycle, "get_memory_manager", lambda: mgr)
    monkeypatch.setattr(
        lifecycle,
        "MessageRepository",
        lambda: type(
            "_Repo", (), {"get_active_segment_id": lambda self, sid: 7}
        )(),
    )
    return mgr


def test_records_user_and_assistant_messages(fake_manager: _FakeManager) -> None:
    asyncio.run(
        lifecycle._record_legacy_working_memory("req", "s1", "用户消息", "助手回复")
    )
    assert [(m["role"], m["content"]) for m in fake_manager.working.messages] == [
        ("user", "用户消息"),
        ("assistant", "助手回复"),
    ]
    assert all(m["segment_id"] == 7 for m in fake_manager.working.messages)


def test_consolidates_only_above_threshold(fake_manager: _FakeManager) -> None:
    fake_manager.working.total_tokens = 2999
    asyncio.run(lifecycle._record_legacy_working_memory("req", "s1", "u", "a"))
    assert fake_manager.consolidated == []

    fake_manager.working.total_tokens = 3001
    asyncio.run(lifecycle._record_legacy_working_memory("req", "s1", "u", "a"))
    assert fake_manager.consolidated == ["s1"]


def test_errors_are_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(lifecycle, "get_memory_manager", _boom)
    asyncio.run(lifecycle._record_legacy_working_memory("req", "s1", "u", "a"))  # 不抛
```

- [x] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/api/test_legacy_working_memory_wiring.py -q`
Expected: FAIL（`AttributeError: ... _record_legacy_working_memory`）。

- [x] **Step 3: 实现 `_record_legacy_working_memory` 并接线**

在 `backend/api/chat_session_lifecycle.py` 顶部（导入区）确认/补充：

```python
from backend.memory import get_memory_manager
from backend.data.session_repo import MessageRepository
```

在 `_extract_legacy_chat_memory` 之前新增：

```python
#: 工作记忆压缩阈值（token）—— 与 MemoryAdapter.compress 的 3000 口径一致。
_WORKING_COMPRESS_THRESHOLD_TOKENS = 3000


async def _record_legacy_working_memory(
    request_id: str,
    session_id: str,
    user_text: str,
    assistant_text: str,
    segment_id: int = 0,
) -> None:
    """把一轮对话写入工作记忆；超过阈值时压缩成会话摘要（best-effort）。

    主聊天流此前从不写 WorkingMemory（只有 legacy 非流式 agent 会写），
    导致工作记忆恒空、ConsolidationPipeline 永不触发、session_summaries
    永远没有行。这里对齐 legacy agent 的写入语义，并复用既有压缩管道。
    """
    try:
        mm = get_memory_manager()
        if not segment_id:
            try:
                segment_id = int(
                    MessageRepository().get_active_segment_id(session_id) or 0
                )
            except Exception:  # noqa: BLE001 — 段 id 解析失败按 0 处理
                segment_id = 0
        if user_text:
            mm.add_to_working(
                "user", user_text, session_id=session_id, segment_id=segment_id
            )
        if assistant_text:
            mm.add_to_working(
                "assistant", assistant_text, session_id=session_id, segment_id=segment_id
            )
        if mm.working.total_tokens_for(session_id) > _WORKING_COMPRESS_THRESHOLD_TOKENS:
            await mm.consolidate(session_id)
    except Exception as exc:  # noqa: BLE001 — 记忆写入不得影响聊天
        logger.warning(
            f"[REQ {request_id}] legacy 工作记忆写入失败(忽略): {exc}"
        )
```

在 `_extract_legacy_chat_memory` 的 `if not enabled: return` 之后、提交提取队列之前插入：

```python
        await _record_legacy_working_memory(
            request_id, session_id, user_text, assistant_text
        )
```

修改 `backend/memory/manager.py` 的 `consolidate`：

```python
        if self._consolidation_pipeline is None:
            from backend.memory.consolidation import ConsolidationPipeline

            self._consolidation_pipeline = ConsolidationPipeline(
                summary_store=self.summary_store
            )
```

- [x] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/api/test_legacy_working_memory_wiring.py -q`
Expected: 3 passed。

- [x] **Step 5: 回归相关测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/integration/test_chat_auto_compaction.py -q`
Expected: PASS（若该文件不在当前基线内，先跑 Task 0 的基线集合）。

- [x] **Step 6: Commit**

```bash
git add backend/api/chat_session_lifecycle.py backend/memory/manager.py backend/tests/unit/api/test_legacy_working_memory_wiring.py
git commit -m "feat(memory): 主聊天流写入工作记忆并在超阈值时压缩生成会话摘要"
```

---

### Task 2: 聊天压缩摘要写入 session_summaries

**Files:**
- Modify: `backend/api/chat_session_lifecycle.py:204-292`（`_persist_compaction`）
- Test: `backend/tests/unit/api/test_compaction_summary_persist.py`（新建）

**Interfaces:**
- Consumes: `get_memory_manager().summary_store.create(session_id, content, status=READY, source_turn_id=None)`（`SessionSummaryStore`，`READY = "ready"`）。
- Produces: `_record_session_summary(session_id: str, content: str, source_turn_id: Optional[str] = None) -> None`。

**背景：** 聊天压缩的 LLM 摘要（结构化 7 节）只作为续接消息写进会话时间线，不写 `session_summaries`，导致记忆页「会话摘要」永远为空。这是最真实的摘要来源。

- [x] **Step 1: 写失败测试**

```python
"""Task 2: 压缩摘要落 session_summaries（best-effort）。"""
from __future__ import annotations

from typing import Any, List, Optional

import pytest

from backend.api import chat_session_lifecycle as lifecycle


class _FakeStore:
    def __init__(self) -> None:
        self.calls: List[dict] = []

    def create(
        self,
        session_id: str,
        content: str,
        status: str = "pending",
        source_turn_id: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> Any:
        self.calls.append(
            {
                "session_id": session_id,
                "content": content,
                "status": status,
                "source_turn_id": source_turn_id,
            }
        )
        return type("Row", (), {"id": "x"})()


class _FakeMM:
    def __init__(self, store: Optional[_FakeStore]) -> None:
        self.summary_store = store


def test_writes_ready_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeStore()
    monkeypatch.setattr(lifecycle, "get_memory_manager", lambda: _FakeMM(store))
    lifecycle._record_session_summary("s1", "摘要正文", "turn-1")
    assert store.calls == [
        {
            "session_id": "s1",
            "content": "摘要正文",
            "status": "ready",
            "source_turn_id": "turn-1",
        }
    ]


def test_skips_empty_content(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeStore()
    monkeypatch.setattr(lifecycle, "get_memory_manager", lambda: _FakeMM(store))
    lifecycle._record_session_summary("s1", "   ")
    assert store.calls == []


def test_swallows_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "get_memory_manager", lambda: _FakeMM(None))
    lifecycle._record_session_summary("s1", "摘要正文")  # 不抛
```

- [x] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/api/test_compaction_summary_persist.py -q`
Expected: FAIL（`_record_session_summary` 不存在）。

- [x] **Step 3: 实现并接入 `_persist_compaction`**

在 `chat_session_lifecycle.py` 的 `_safe_log_field` 之后新增：

```python
from backend.memory.summary import READY as _SUMMARY_READY


def _record_session_summary(
    session_id: str,
    content: str,
    source_turn_id: Optional[str] = None,
) -> None:
    """把聊天压缩摘要追加到 session_summaries（best-effort）。

    压缩摘要是记忆页「会话摘要」最真实的来源；此前它只作为续接
    消息留在会话时间线，记忆子系统完全看不见。
    """
    text = (content or "").strip()
    if not text or not session_id:
        return
    try:
        mm = get_memory_manager()
        store = getattr(mm, "summary_store", None)
        if store is None:
            return
        store.create(
            session_id=session_id,
            content=text,
            status=_SUMMARY_READY,
            source_turn_id=source_turn_id,
        )
    except Exception as exc:  # noqa: BLE001 — 摘要入库失败不阻断压缩
        logger.warning(
            "[M4] session=%s 压缩摘要入库失败(忽略): %s",
            _safe_log_field(session_id),
            exc,
        )
```

修改 `_persist_compaction`：把 `summary_content` 的构造拆成核心摘要 + 运行中清单：

```python
    summary = new_messages[0]
    summary_core = str(summary["content"])
    summary_content = summary_core
    if running_work_note:
        summary_content = f"{summary_content}\n\n{running_work_note}"
```

并在 `MessageRepository().replace_prefix_with_continuation(...)` 成功之后加入：

```python
    _record_session_summary(session_id, summary_core, source_turn_id=continuation.id)
```

- [x] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/api/test_compaction_summary_persist.py -q`
Expected: 3 passed。

- [x] **Step 5: 回归压缩测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/integration/test_chat_auto_compaction.py -q`
Expected: PASS。

- [x] **Step 6: Commit**

```bash
git add backend/api/chat_session_lifecycle.py backend/tests/unit/api/test_compaction_summary_persist.py
git commit -m "feat(memory): 聊天压缩摘要同步写入 session_summaries"
```

---

### Task 3: 摘要最近会话端点 + IPC + 前端选择器/统计

**Files:**
- Modify: `backend/api/legacy_memory_list_routes.py`（新增端点）
- Modify: `electron/commandRoutes/memory.ts`（IPC 路由）
- Modify: `electron/__tests__/commands.test.ts`（契约断言）
- Modify: `src/shared/api/memoryApi.ts`（新方法 + 类型）
- Modify: `src/widgets/memory/MemoryBrowser.tsx`（摘要视图下拉 + 统计）
- Test: `backend/tests/api/test_memory_summaries_recent.py`（新建）
- Test: `src/widgets/memory/__tests__/MemoryBrowser.test.tsx`（更新 mock + 新用例）

**Interfaces:**
- Consumes: `session_summaries(session_id, content, status, created_at_ms)`、`sessions(id, title)`。
- Produces:
  - `GET /api/v1/memory/summaries/recent?limit=20` →
    `{"items": [{"session_id": str, "title": str, "summary_count": int, "updated_at_ms": int, "latest_content": str}], "total_sessions": int, "total_summaries": int}`
  - 前端 `memoryApi.getRecentSummarySessions(limit?: number): Promise<{items: RecentSummarySession[]; totalSessions: number; totalSummaries: number}>`
  - IPC channel `get_recent_summary_sessions`。

- [x] **Step 1: 写后端失败测试**

```python
"""Task 3: /memory/summaries/recent 返回有摘要的会话列表与总数。"""
from __future__ import annotations

from typing import Any

import pytest

from backend.api import legacy_memory_list_routes as routes


class _FakeDB:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def get_connection(self) -> Any:
        return self._conn


class _FakeStore:
    def __init__(self, db: Any) -> None:
        self.db = db


class _FakeMM:
    def __init__(self, db: Any) -> None:
        self.summary_store = _FakeStore(db)


def test_lists_recent_sessions(monkeypatch: pytest.MonkeyPatch, setup_test_db) -> None:
    db = setup_test_db
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?,?,?,?)",
        ["s1", "第一个会话", 1, 1],
    )
    conn.execute(
        "INSERT INTO session_summaries (id, session_id, content, created_at_ms, updated_at_ms, status)"
        " VALUES (?,?,?,?,?,?)",
        ["a", "s1", "摘要一", 1000, 1000, "ready"],
    )
    conn.execute(
        "INSERT INTO session_summaries (id, session_id, content, created_at_ms, updated_at_ms, status)"
        " VALUES (?,?,?,?,?,?)",
        ["b", "s1", "摘要二", 2000, 2000, "ready"],
    )
    conn.commit()
    monkeypatch.setattr(routes, "get_memory_manager", lambda: _FakeMM(db))

    result = routes.list_recent_summary_sessions(limit=10)

    assert result["total_sessions"] == 1
    assert result["total_summaries"] == 2
    assert result["items"][0]["session_id"] == "s1"
    assert result["items"][0]["title"] == "第一个会话"
    assert result["items"][0]["summary_count"] == 2
    assert result["items"][0]["latest_content"] == "摘要二"
```

（`setup_test_db` 是 `backend/tests/conftest.py` 提供的临时库 fixture；若签名不同，参照 `backend/tests/unit/test_evolution_tasks.py` 的用法改为对应 fixture。）

- [x] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_summaries_recent.py -q`
Expected: FAIL（`list_recent_summary_sessions` 不存在）。

- [x] **Step 3: 实现后端端点**

在 `legacy_memory_list_routes.py` 的 `list_session_summaries` 之后新增：

```python
@router.get("/memory/summaries/recent")
@with_db_lock
def list_recent_summary_sessions(limit: int = 20):
    """列出最近有摘要的会话（管理视图，跨会话只读聚合）。

    与 `/memory/summaries` 的差别：后者按单会话读取、供注入使用；
    本端点只服务记忆页的会话选择器与统计，返回会话标题/摘要数/最新
    摘要预览，不参与任何提示词注入。
    """
    try:
        safe_limit = max(1, min(_MEMORY_LIST_MAX_PAGE_SIZE, int(limit)))
        mm = get_memory_manager()
        if mm.summary_store is None:
            return {"items": [], "total_sessions": 0, "total_summaries": 0}
        conn = mm.summary_store.db.get_connection()
        rows = conn.execute(
            """
            SELECT s.session_id AS session_id,
                   COALESCE(ses.title, '') AS title,
                   COUNT(*) AS summary_count,
                   MAX(s.created_at_ms) AS updated_at_ms,
                   (SELECT s2.content FROM session_summaries s2
                     WHERE s2.session_id = s.session_id AND s2.status = 'ready'
                     ORDER BY s2.created_at_ms DESC, s2.rowid DESC LIMIT 1) AS latest_content
            FROM session_summaries s
            LEFT JOIN sessions ses ON ses.id = s.session_id
            GROUP BY s.session_id
            ORDER BY updated_at_ms DESC
            LIMIT ?
            """,
            [safe_limit],
        ).fetchall()
        total_summaries = conn.execute(
            "SELECT COUNT(*) FROM session_summaries"
        ).fetchone()[0] or 0
        items = [
            {
                "session_id": row["session_id"],
                "title": row["title"] or "",
                "summary_count": int(row["summary_count"] or 0),
                "updated_at_ms": int(row["updated_at_ms"] or 0),
                "latest_content": row["latest_content"] or "",
            }
            for row in rows
        ]
        return {
            "items": items,
            "total_sessions": len(items),
            "total_summaries": int(total_summaries),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
```

- [x] **Step 4: 运行后端测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_summaries_recent.py -q`
Expected: PASS。

- [x] **Step 5: 注册 IPC 路由**

在 `electron/commandRoutes/memory.ts` 的 `get_session_summaries` 之后新增：

```ts
  get_recent_summary_sessions: {
    method: 'GET',
    path: (a) => `/api/v1/memory/summaries/recent?limit=${(a?.limit as number) ?? 20}`,
  },
```

在 `electron/__tests__/commands.test.ts` 的 `get_session_summaries` 用例旁新增一条：

```ts
  it('has get_recent_summary_sessions route posting to /api/v1/memory/summaries/recent', () => {
    const r = COMMAND_ROUTES.get_recent_summary_sessions;
    expect(r.method).toBe('GET');
    expect(r.path({})).toBe('/api/v1/memory/summaries/recent?limit=20');
    expect(r.path({ limit: 5 })).toBe('/api/v1/memory/summaries/recent?limit=5');
  });
```

执行：

```bash
npm run ipc:manifest
```

- [x] **Step 6: 前端 API + 组件实现**

`src/shared/api/memoryApi.ts` 新增类型与方法：

```ts
export interface RecentSummarySession {
  sessionId: string;
  title: string;
  summaryCount: number;
  updatedAtMs: number;
  latestContent: string;
}

export interface RecentSummarySessionsResponse {
  items: RecentSummarySession[];
  totalSessions: number;
  totalSummaries: number;
}

  async getRecentSummarySessions(limit = 20): Promise<RecentSummarySessionsResponse> {
    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('get_recent_summary_sessions', {
          limit: Math.min(100, Math.max(1, Math.floor(Number(limit) || 20))),
        });
        const itemsRaw = isRecord(raw) && Array.isArray(raw.items) ? raw.items : [];
        return {
          items: itemsRaw.filter(isRecord).map((r): RecentSummarySession => ({
            sessionId: asOptionalString(r.session_id) ?? '',
            title: asOptionalString(r.title) ?? '',
            summaryCount: asNumber(r.summary_count, 0),
            updatedAtMs: asNumber(r.updated_at_ms, 0),
            latestContent: asOptionalString(r.latest_content) ?? '',
          })),
          totalSessions: isRecord(raw) ? asNumber(raw.total_sessions, 0) : 0,
          totalSummaries: isRecord(raw) ? asNumber(raw.total_summaries, 0) : 0,
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },
```

`MemoryBrowser.tsx`：
- 新增 state：`const [summarySessions, setSummarySessions] = useState<RecentSummarySession[]>([]);`（类型从 `memoryApi` 导出）。
- 新增 effect（`viewMode === 'summaries'` 时拉一次）：

```tsx
  useEffect(() => {
    if (viewMode !== 'summaries') return;
    let cancelled = false;
    memoryApi
      .getRecentSummarySessions(50)
      .then((res) => {
        if (cancelled) return;
        setSummarySessions(res.items);
        if (!summarySessionId && res.items.length > 0) {
          setSummarySessionId(res.items[0].sessionId);
        }
      })
      .catch(() => {
        /* 选择器失败不阻断手输 session_id */
      });
    return () => {
      cancelled = true;
    };
  }, [viewMode, summarySessionId]);
```

- 摘要视图渲染下拉（保留手输框作为兜底）：

```tsx
        {viewMode === 'summaries' && (
          <select
            data-testid="summary-session-select"
            value={summarySessionId}
            onChange={(e) => {
              setSummarySessionId(e.target.value);
              void loadSummaries(e.target.value);
            }}
            className="px-2 py-1 border border-border rounded text-xs bg-surface text-text max-w-64"
          >
            <option value="">选择会话…</option>
            {summarySessions.map((s) => (
              <option key={s.sessionId} value={s.sessionId}>
                {(s.title || s.sessionId).slice(0, 24)} · {s.summaryCount} 条摘要
              </option>
            ))}
          </select>
        )}
```

- 全局统计：在 `loadMemories` 成功后追加一次最近摘要总量（best-effort）：

```tsx
        // 摘要卡：全局视图不带 session_id 时列表端点恒为 0，
        // 用管理端点补真实总数（只统计，不参与注入）。
        memoryApi
          .getRecentSummarySessions(1)
          .then((res) => setStats((prev) => ({ ...prev, session_summary: res.totalSummaries })))
          .catch(() => undefined);
```

- [x] **Step 7: 更新前端测试**

在 `MemoryBrowser.test.tsx` 的 mock 中加入 `getRecentSummarySessionsMock`，默认返回 `{ items: [], totalSessions: 0, totalSummaries: 0 }`；新增用例：

```tsx
  it('shows a session picker in summaries view and loads the first session', async () => {
    getRecentSummarySessionsMock.mockResolvedValue({
      items: [
        { sessionId: 's1', title: '会话一', summaryCount: 2, updatedAtMs: 1, latestContent: '摘要' },
      ],
      totalSessions: 1,
      totalSummaries: 2,
    });
    render(<MemoryBrowser />);
    fireEvent.click(screen.getByText('按会话查看摘要'));
    await waitFor(() => expect(getRecentSummarySessionsMock).toHaveBeenCalled());
    await waitFor(() =>
      expect(getSessionSummariesMock).toHaveBeenCalledWith('s1', 1, 100, expect.anything()),
    );
    expect(screen.getByTestId('summary-session-select')).toBeTruthy();
  });
```

Run: `npm run test -- --run src/widgets/memory/__tests__/MemoryBrowser.test.tsx`
Expected: PASS。

- [x] **Step 8: Commit**

```bash
git add backend/api/legacy_memory_list_routes.py backend/tests/api/test_memory_summaries_recent.py \
  electron/commandRoutes/memory.ts electron/__tests__/commands.test.ts electron/ipc-manifest.json \
  src/shared/api/memoryApi.ts src/widgets/memory/MemoryBrowser.tsx src/widgets/memory/__tests__/MemoryBrowser.test.tsx
git commit -m "feat(memory): 新增摘要最近会话端点与记忆页会话选择器"
```

（manifest 文件路径以 `npm run ipc:manifest` 实际输出为准。）

---

### Task 4: 低质量候选阈值校准 + 总数口径

**Files:**
- Modify: `backend/memory/quality_scorer.py:50-51`
- Modify: `backend/api/legacy_memory_quality_routes.py:68-144`
- Modify: `src/shared/api/types/domainEntityTypes.ts:7`
- Modify: `src/shared/api/memoryApi.ts:764-800`
- Modify: `src/widgets/memory/MemoryBrowser.tsx`（统计卡与候选视图）
- Modify: `electron/commandRoutes/memory.ts:92-101`（默认阈值）
- Test: `backend/tests/unit/test_memory_quality_scorer.py`、`backend/tests/api/test_memory_quality_candidates_total.py`（新建）
- Test: `src/widgets/memory/__tests__/MemoryBrowser.test.tsx`

**Interfaces:**
- Produces: `GET /memory/quality-candidates` 响应增加 `total: int`（截断前候选总数）。
- 前端 `memoryApi.getQualityCandidates(...): Promise<{items: MemoryQualityCandidate[]; total: number}>`。

**背景：** 实测 quality_score 分布：importance 4–6 的普通记忆即使 240 天 + 完全重复仍 ≥0.39，大多数 ≥0.5，0.4 阈值几乎不可达。校准到 0.55，并让"低质量"卡用后端候选总数（原来只数当前页）。

- [x] **Step 1: 写失败测试**

`backend/tests/api/test_memory_quality_candidates_total.py`：

```python
"""Task 4: quality-candidates 返回截断前的候选总数。"""
from __future__ import annotations

import pytest

from backend.api import legacy_memory_quality_routes as routes


def test_response_includes_total(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Store:
        def __init__(self) -> None:
            self.db = None

        def get_all(self, limit: int = 2000):
            return []

    class _MM:
        episodic = _Store()
        semantic = _Store()

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    result = routes.get_quality_candidates(limit=50, threshold=0.55)
    assert result == {"items": [], "total": 0}
```

另在 `test_memory_quality_scorer.py` 更新/新增：

```python
def test_default_threshold_is_calibrated() -> None:
    assert LOW_QUALITY_THRESHOLD == 0.55
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_quality_candidates_total.py backend/tests/unit/test_memory_quality_scorer.py -q`
Expected: FAIL（`total` 缺失 / 阈值仍 0.4）。

- [x] **Step 3: 后端实现**

`quality_scorer.py`：

```python
#: 质量分低于此值才具备被清理的资格（还要再满足"长期未访问"）。
#: 2026-12-10 校准：原 0.4 在真实分布下不可达（普通记忆任何年龄都
#: ≥0.44，只有 importance≤2 且极旧且重复才会跌破）；0.55 对应
#: "低重要性 + 陈旧 + 与库内重复" 这一真实低质量形态。
LOW_QUALITY_THRESHOLD = 0.55
```

`legacy_memory_quality_routes.py` 返回：

```python
        return {"items": candidates[:safe_limit], "total": len(candidates)}
```

并更新 docstring（Returns 段）说明 `total`。

- [x] **Step 4: 前端实现**

`domainEntityTypes.ts`：`export const QUALITY_LOW_THRESHOLD = 0.55;`

`memoryApi.ts`：把 `getQualityCandidates` 返回类型改为：

```ts
  async getQualityCandidates(
    limit: number = 50,
    threshold: number = QUALITY_LOW_THRESHOLD,
  ): Promise<{ items: MemoryQualityCandidate[]; total: number }> {
    // ...解析逻辑不变，返回 { items, total }
  }
```

`MemoryBrowser.tsx`：
- 候选视图：`const res = await memoryApi.getQualityCandidates(50);` 用 `res.items` 映射、`setStats({ lowQuality: res.total })`。
- 全局视图：在 `loadMemories` 成功后追加：

```tsx
        memoryApi
          .getQualityCandidates(1)
          .then((res) => setStats((prev) => ({ ...prev, lowQuality: res.total })))
          .catch(() => undefined);
```

- 候选说明条文案改为读取常量：`质量分 < {QUALITY_LOW_THRESHOLD}`。

`electron/commandRoutes/memory.ts` 候选路由默认阈值 0.4 → 0.55。

- [x] **Step 5: 运行测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_quality_candidates_total.py backend/tests/unit/test_memory_quality_scorer.py -q
npm run test -- --run src/widgets/memory/__tests__/MemoryBrowser.test.tsx
npm run ipc:manifest
```

Expected: 全部 PASS。

- [x] **Step 6: Commit**

```bash
git add backend/memory/quality_scorer.py backend/api/legacy_memory_quality_routes.py \
  backend/tests/api/test_memory_quality_candidates_total.py backend/tests/unit/test_memory_quality_scorer.py \
  src/shared/api/types/domainEntityTypes.ts src/shared/api/memoryApi.ts \
  src/widgets/memory/MemoryBrowser.tsx src/widgets/memory/__tests__/MemoryBrowser.test.tsx \
  electron/commandRoutes/memory.ts electron/ipc-manifest.json
git commit -m "feat(memory): 校准低质量候选阈值并返回候选总数"
```

---

### Task 5: 修剪规则修复（访问陈旧替代 access_count=0 + 年龄软归档 + semantic 容量）

**Files:**
- Modify: `backend/scheduler/evolution.py`（`MemoryPruningTask`）
- Test: `backend/tests/unit/test_evolution_tasks.py`（追加测试类）

**Interfaces:**
- Consumes: `memories_episodic(accessed_at, access_count, importance, created_at, tags, agent_id, is_valid, invalid_at)`、`memories_semantic(created_at, invalid_at)`、`memories_vec(memory_id)`。
- Produces: `MemoryPruningTask.run_async` 新增两类删除/失效；`metrics` 增加 `age_archived`、`semantic_capped`。

**背景：** 注入即 `track_access=True` 抬高了 `access_count`/`accessed_at`；现有规则 3/4 要求 `access_count=0` → 被注入过的低价值记忆永久免疫。semantic 表完全没有清理路径。修复原则：用"访问已陈旧"而非"从未访问"作为可清理条件，并引入可恢复的软失效（`invalid_at` + `is_valid=0`）而非硬删。

- [x] **Step 1: 写失败测试（追加到 `test_evolution_tasks.py`）**

```python
class TestPruningStaleness:
    """2026-12-10 P0：访问陈旧替代 access_count=0；年龄归档；semantic 容量。"""

    async def test_accessed_long_ago_low_value_row_is_pruned(self, setup_test_db):
        db = setup_test_db
        conn = db.get_connection()
        now_ms = int(time.time() * 1000)
        old = now_ms - 60 * 24 * 3600 * 1000
        conn.execute(
            "INSERT INTO memories_episodic"
            " (id, content, importance, access_count, accessed_at, created_at, is_valid, tags)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ["m-stale", "旧的低价值记忆", 1, 5, old, old, 1, "[]"],
        )
        conn.commit()

        await MemoryPruningTask(db=db).run_async()

        row = conn.execute(
            "SELECT is_valid FROM memories_episodic WHERE id='m-stale'"
        ).fetchone()
        assert row is None  # 规则 3 为硬删

    async def test_age_archive_soft_invalidates(self, setup_test_db):
        db = setup_test_db
        conn = db.get_connection()
        now_ms = int(time.time() * 1000)
        old = now_ms - 200 * 24 * 3600 * 1000
        conn.execute(
            "INSERT INTO memories_episodic"
            " (id, content, importance, access_count, accessed_at, created_at, is_valid, tags)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ["m-old", "半年前的普通记忆", 3, 2, old, old, 1, "[]"],
        )
        conn.commit()

        await MemoryPruningTask(db=db).run_async()

        row = conn.execute(
            "SELECT is_valid, invalid_at FROM memories_episodic WHERE id='m-old'"
        ).fetchone()
        assert row is not None
        assert row["is_valid"] == 0
        assert row["invalid_at"] is not None

    async def test_semantic_capacity_invalidates_oldest(self, setup_test_db):
        db = setup_test_db
        conn = db.get_connection()
        now_ms = int(time.time() * 1000)
        for i, age_days in enumerate((300, 200, 100)):
            conn.execute(
                "INSERT INTO memories_semantic (id, content, created_at)"
                " VALUES (?,?,?)",
                ["sem-%d" % i, "语义记忆%d" % i, now_ms - age_days * 24 * 3600 * 1000],
            )
        conn.commit()

        await MemoryPruningTask(db=db, config={"max_semantic_memories": 2}).run_async()

        rows = conn.execute(
            "SELECT id FROM memories_semantic WHERE invalid_at IS NULL ORDER BY id"
        ).fetchall()
        assert [r["id"] for r in rows] == ["sem-1", "sem-2"]
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_evolution_tasks.py -q -k PruningStaleness`
Expected: FAIL（stale 行未删 / 无年龄归档 / semantic 未清理）。

- [x] **Step 3: 实现**

在 `backend/scheduler/evolution.py` 的 `MemoryPruningTask` 常量区新增：

```python
#: 年龄软归档：importance<=3 且超过该天数的记忆转 archived（可恢复）。
_AGE_ARCHIVE_DAYS = 180
#: semantic 表容量上限（默认值，可由 task config 覆盖）。
_SEMANTIC_DEFAULT_MAX_MEMORIES = 500
#: 单轮年龄归档上限（防止一次扫爆）。
_PRUNE_ARCHIVE_MAX = 200
```

规则 3 的 SQL 改为（规则 4 同样处理）：

```python
        cursor.execute(
            """
            DELETE FROM memories_episodic
            WHERE importance <= 1
            AND (access_count = 0 OR accessed_at IS NULL OR accessed_at < ?)
            AND created_at < ?
            AND COALESCE(tags, '') NOT LIKE '%environment%'
            """
            + protect_sql,
            [thirty_days_ago, thirty_days_ago] + protect_params,
        )
```

新增方法：

```python
    def _archive_stale_low_importance(
        self,
        rows: List[Dict],
        leaders: Dict[str, str],
        protected_ids: set,
        now_ts: int,
    ) -> int:
        """把"低重要性 + 超龄"的记忆软归档（invalid_at + is_valid=0）。

        为什么忽略 access_count：注入 system prompt 即 track_access，
        被注入过的低价值记忆会永久逃过 access_count=0 规则。年龄 + 低
        重要性是更可靠的生命周期信号；软失效保留可恢复性。
        """
        cutoff = now_ts - _AGE_ARCHIVE_DAYS * 24 * 3600 * 1000
        conn = self.db.get_connection()
        cursor = conn.cursor()
        archived = 0
        for row in rows:
            if archived >= _PRUNE_ARCHIVE_MAX:
                break
            memory_id = row.get("id")
            if memory_id in protected_ids or leaders.get(memory_id) == memory_id:
                continue
            if int(row.get("importance") or 0) > 3:
                continue
            if int(row.get("created_at") or 0) >= cutoff:
                continue
            cursor.execute(
                """
                UPDATE memories_episodic
                SET invalid_at = ?, is_valid = 0
                WHERE id = ? AND is_valid = 1 AND invalid_at IS NULL
                """,
                (now_ts, memory_id),
            )
            if cursor.rowcount <= 0:
                continue
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,)
                )
            except Exception:  # noqa: BLE001 — 向量清理失败不阻断归档
                logger.warning("向量索引删除失败 (memory_id=%s)", memory_id, exc_info=True)
            archived += 1
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=memory_id,
                operation="prune",
                before_content=str(row.get("content") or "")[:500],
                after_content="(archived)",
                reason="memory_pruning:age_archive",
            )
        if archived:
            conn.commit()
            logger.info("年龄软归档: %d 条", archived)
        return archived

    def _prune_semantic_capacity(self, now_ts: int) -> int:
        """semantic 表容量上限：超出时软失效最旧的超额行。"""
        cap = int(self.config.get("max_semantic_memories", _SEMANTIC_DEFAULT_MAX_MEMORIES))
        conn = self.db.get_connection()
        cursor = conn.cursor()
        count = cursor.execute(
            "SELECT COUNT(*) FROM memories_semantic WHERE invalid_at IS NULL"
        ).fetchone()[0] or 0
        excess = int(count) - cap
        if excess <= 0:
            return 0
        rows = cursor.execute(
            """
            SELECT id, content FROM memories_semantic
            WHERE invalid_at IS NULL
            ORDER BY created_at ASC, id ASC
            LIMIT ?
            """,
            [excess],
        ).fetchall()
        invalidated = 0
        for row in rows:
            cursor.execute(
                "UPDATE memories_semantic SET invalid_at = ? WHERE id = ? AND invalid_at IS NULL",
                (now_ts, row["id"]),
            )
            if cursor.rowcount <= 0:
                continue
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (row["id"],)
                )
            except Exception:  # noqa: BLE001
                logger.warning("向量索引删除失败 (memory_id=%s)", row["id"], exc_info=True)
            invalidated += 1
            _write_evolution_log(
                self.db,
                memory_type="semantic",
                memory_id=row["id"],
                operation="prune",
                before_content=str(row["content"] or "")[:500],
                after_content="(invalidated)",
                reason="memory_pruning:semantic_cap",
            )
        if invalidated:
            conn.commit()
            logger.info("semantic 容量清理: %d 条", invalidated)
        return invalidated
```

在 `run_async` 末尾（质量合并之后）接线并计入统计：

```python
        age_archived = self._archive_stale_low_importance(
            prunable_rows, leaders, protected_ids, now_ts
        )
        semantic_capped = self._prune_semantic_capacity(now_ts)
        total_deleted += age_archived + semantic_capped
```

并把 `metrics` 与日志描述补充 `age_archived` / `semantic_capped`。

- [x] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_evolution_tasks.py -q`
Expected: 全 PASS（含既有修剪/巩固测试）。

- [x] **Step 5: Commit**

```bash
git add backend/scheduler/evolution.py backend/tests/unit/test_evolution_tasks.py
git commit -m "fix(memory): 修剪按访问陈旧度判定并新增年龄归档与 semantic 容量"
```

---

### Task 6: 自动抽取写入准入（同批去重 + 会话日配额 + 提示词）

**Files:**
- Modify: `backend/application/services/chat_service.py:1380-1520`（`extract_and_store_memory`）
- Modify: `backend/adapters/out/memory/adapter.py`（新增 `count_auto_memories_since`）
- Modify: `backend/memory/extractor.py:123-160`（提示词加"只记长期事实"）
- Test: `backend/tests/unit/test_memory_extract_admission.py`（新建）

**Interfaces:**
- Produces: `MemoryAdapter.count_auto_memories_since(session_id: str, since_ms: int) -> int`（结构性探测，测试替身可省略）。
- 常量：`MAX_FACTS_PER_TURN = 8`、`MAX_AUTO_MEMORIES_PER_SESSION_PER_DAY = 40`。

- [x] **Step 1: 写失败测试**

```python
"""Task 6: 抽取写入准入——同批去重 / 单轮上限 / 会话日配额。"""
from __future__ import annotations

import asyncio

from backend.application.services.chat_service import extract_and_store_memory


class _FakeExtractor:
    def __init__(self, facts):
        self.facts = facts

    async def extract(self, **kwargs):
        return list(self.facts)


class _FakePort:
    def __init__(self, existing_today: int = 0) -> None:
        self.stored = []
        self._existing_today = existing_today

    async def store(
        self,
        content,
        session_id,
        importance=5,
        tags=None,
        source_turn_id=None,
        source_message_id=None,
        memory_category=None,
        agent_id=None,
        title=None,
    ):
        self.stored.append(content)
        return "id-%d" % len(self.stored)

    def count_auto_memories_since(self, session_id, since_ms):
        return self._existing_today


def _fact(content, importance=5, category="preference"):
    return {"content": content, "importance": importance, "category": category}


def test_within_batch_duplicates_are_skipped():
    port = _FakePort()
    extractor = _FakeExtractor(
        [
            _fact("用户偏好使用中文撰写技术文档"),
            _fact("用户偏好使用中文撰写技术文档"),
            _fact("用户喜欢简洁的回答"),
        ]
    )
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 2
    assert port.stored == ["用户偏好使用中文撰写技术文档", "用户喜欢简洁的回答"]


def test_turn_cap_limits_facts():
    port = _FakePort()
    extractor = _FakeExtractor([_fact("事实%d" % i, importance=5) for i in range(20)])
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 8
    assert len(port.stored) == 8


def test_daily_quota_blocks_writes():
    port = _FakePort(existing_today=40)
    extractor = _FakeExtractor([_fact("用户偏好深色主题")])
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 0
    assert port.stored == []
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_memory_extract_admission.py -q`
Expected: FAIL（重复/超限/配额未实现）。

- [x] **Step 3: 实现**

`chat_service.py` 在 `extract_and_store_memory` 之前新增：

```python
#: 单轮最多写入的抽取事实数（防一次提取灌爆库）。
MAX_FACTS_PER_TURN = 8
#: 每会话每 24h 自动抽取写入上限；超出后本轮跳过（手动/用户显式写入不受限）。
MAX_AUTO_MEMORIES_PER_SESSION_PER_DAY = 40

_AUTO_MEMORY_QUOTA_WINDOW_MS = 24 * 3600 * 1000


def _fact_bigrams(text: str) -> set:
    compact = "".join((text or "").split()).lower()
    if len(compact) < 2:
        return {compact} if compact else set()
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def _dedupe_facts(facts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """同批事实去重：字符二元组 Jaccard ≥ 0.95 视为同一条。"""
    kept: List[Dict[str, Any]] = []
    kept_bigrams: List[set] = []
    for fact in facts or []:
        bigrams = _fact_bigrams(str(fact.get("content") or ""))
        if not bigrams:
            continue
        duplicate = False
        for other in kept_bigrams:
            inter = len(bigrams & other)
            if inter and inter / float(len(bigrams | other)) >= 0.95:
                duplicate = True
                break
        if duplicate:
            continue
        kept.append(fact)
        kept_bigrams.append(bigrams)
    return kept
```

在 `facts = await extractor.extract(...)` 之后插入：

```python
        facts = _dedupe_facts(facts)[:MAX_FACTS_PER_TURN]
        if not facts:
            return 0
        # 会话日配额（结构性探测扩展方法；测试替身可省略）
        count_fn = (
            getattr(memory_port, "count_auto_memories_since", None)
            if hasattr(type(memory_port), "count_auto_memories_since")
            else None
        )
        if callable(count_fn) and session_id:
            try:
                from backend.memory.time_utils import now_ms

                written_today = int(
                    count_fn(session_id, now_ms() - _AUTO_MEMORY_QUOTA_WINDOW_MS)
                )
                if written_today >= MAX_AUTO_MEMORIES_PER_SESSION_PER_DAY:
                    logger.info(
                        "记忆抽取日配额已满 (session=%s, %d)，本轮跳过",
                        session_id,
                        written_today,
                    )
                    return 0
            except Exception as exc:  # noqa: BLE001 — 配额查询失败不阻断写入
                logger.debug(f"记忆抽取配额查询失败(忽略): {exc}")
```

`adapter.py` 新增方法（放在 `recent_fact_contents` 附近）：

```python
    def count_auto_memories_since(self, session_id: str, since_ms: int) -> int:
        """统计会话自 ``since_ms`` 起写入的情景记忆数（日配额用）。"""
        try:
            conn = self.memory_manager.episodic.db.get_connection()
            row = conn.execute(
                "SELECT COUNT(*) FROM memories_episodic"
                " WHERE session_id = ? AND created_at >= ? AND is_valid = 1",
                (session_id, int(since_ms)),
            ).fetchone()
            return int(row[0] or 0) if row else 0
        except Exception as exc:  # noqa: BLE001 — 配额查询失败按 0 处理
            logger.debug(f"count_auto_memories_since 查询失败: {exc}")
            return 0
```

`extractor.py` 的提示词在"只提取"规则段追加一行（找到提示词模板中 rules 列表后追加）：

```
- 只记录长期稳定、未来仍有用的事实（偏好/身份/决策/项目事实）；不要记录寒暄、一次性任务状态、临时调试信息。
```

- [x] **Step 4: 运行测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_memory_extract_admission.py -q
```

Expected: 3 passed。

- [x] **Step 5: 回归抽取相关测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests -q -k "extract and not slow"`
Expected: PASS（或与 Task 0 基线集合一致）。

- [x] **Step 6: Commit**

```bash
git add backend/application/services/chat_service.py backend/adapters/out/memory/adapter.py \
  backend/memory/extractor.py backend/tests/unit/test_memory_extract_admission.py
git commit -m "feat(memory): 抽取写入准入——同批去重/单轮上限/会话日配额"
```

---

### Task 7: 记忆治理统计端点 + 设置页治理面板

**Files:**
- Create: `backend/api/legacy_memory_governance_routes.py`
- Modify: `backend/api/legacy_routes.py:3466-3478`（挂载 router）
- Modify: `electron/commandRoutes/memory.ts`（IPC）
- Modify: `electron/__tests__/commands.test.ts`
- Modify: `src/shared/api/memoryApi.ts`（`getGovernance` + 类型）
- Modify: `src/pages/settings/MemoryTab.tsx`（治理 section）
- Test: `backend/tests/api/test_memory_governance_routes.py`（新建）
- Test: `src/pages/settings/__tests__/MemoryTab.test.tsx`（更新）

**Interfaces:**
- Produces: `GET /api/v1/memory/governance` →
  ```json
  {
    "counts": {"episodic": 0, "semantic": 0, "summaries": 0, "working_sessions": 0, "working_messages": 0},
    "last_runs": {"memory_pruning": null, "memory_reflection": null, "memory_consolidation": null},
    "policy": {"quality_threshold": 0.55, "max_memories": 1000, "max_semantic_memories": 500}
  }
  ```
  `last_runs[name] = {"status", "created_at", "description"} | null`。
- 前端 `memoryApi.getGovernance()`；治理面板复用 `useEvolutionRunStore` 的 `trigger('memory_pruning')` / `trigger('memory_reflection')`（后端已有 `POST /scheduled/evolution/{name}/run`）。

- [x] **Step 1: 写后端失败测试**

```python
"""Task 7: /memory/governance 汇总计数与最近运行。"""
from __future__ import annotations

import pytest

from backend.api import legacy_memory_governance_routes as gov


def test_counts_and_last_runs(monkeypatch: pytest.MonkeyPatch, setup_test_db) -> None:
    db = setup_test_db
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO memories_episodic (id, content, importance, created_at, is_valid)"
        " VALUES (?,?,?,?,?)",
        ["e1", "情景", 5, 1000, 1],
    )
    conn.execute(
        "INSERT INTO memories_semantic (id, content, created_at) VALUES (?,?,?)",
        ["s1", "语义", 1000],
    )
    conn.execute(
        "INSERT INTO session_summaries (id, session_id, content, created_at_ms, updated_at_ms, status)"
        " VALUES (?,?,?,?,?,?)",
        ["sm1", "sess", "摘要", 1000, 1000, "ready"],
    )
    conn.execute(
        "INSERT INTO working_memory_snapshot (session_id, role, content, tokens, timestamp, created_at)"
        " VALUES (?,?,?,?,?,?)",
        ["sess", "user", "hi", 1, 1.0, 1000],
    )
    conn.execute(
        "INSERT INTO evolution_log (evolution_type, description, status, created_at)"
        " VALUES (?,?,?,?)",
        ["memory_pruning", "修剪完成", "success", 2000],
    )
    conn.commit()

    class _MM:
        class episodic:
            db = None

    _MM.episodic.db = db
    monkeypatch.setattr(gov, "get_memory_manager", lambda: _MM())

    result = gov.get_memory_governance()
    assert result["counts"]["episodic"] == 1
    assert result["counts"]["semantic"] == 1
    assert result["counts"]["summaries"] == 1
    assert result["counts"]["working_sessions"] == 1
    assert result["last_runs"]["memory_pruning"]["status"] == "success"
    assert result["last_runs"]["memory_reflection"] is None
    assert result["policy"]["quality_threshold"] == 0.55
```

（实现前先 `PRAGMA table_info(evolution_log)` 确认列名/主键，按实际 schema 调整 INSERT。）

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_governance_routes.py -q`
Expected: FAIL（模块不存在）。

- [x] **Step 3: 实现后端**

新建 `backend/api/legacy_memory_governance_routes.py`：

```python
"""记忆治理统计端点（2026-12-10 P0）。

只读聚合：各表有效条数 + 最近一次修剪/反思/固化运行 + 当前策略值。
数据全部来自既有表（memories_episodic / memories_semantic /
session_summaries / working_memory_snapshot / evolution_log），不新增迁移。
"""
from __future__ import annotations

import logging
from typing import Dict

from fastapi import APIRouter, HTTPException

from backend.data.database import (  # noqa: F401 — _SQLITE_LOCK 由闭包解析
    _SQLITE_LOCK,
    make_with_db_lock,
)
from backend.memory import get_memory_manager
from backend.memory.quality_scorer import LOW_QUALITY_THRESHOLD

logger = logging.getLogger(__name__)


def with_db_lock(func):
    return make_with_db_lock(globals())(func)


router = APIRouter()

_RUN_TYPES = ("memory_pruning", "memory_reflection", "memory_consolidation")


@router.get("/memory/governance")
@with_db_lock
def get_memory_governance():
    """记忆治理面板的数据源：计数 + 最近运行 + 策略值。"""
    try:
        mm = get_memory_manager()
        conn = mm.episodic.db.get_connection()

        def _count(sql: str) -> int:
            row = conn.execute(sql).fetchone()
            return int(row[0] or 0) if row else 0

        counts = {
            "episodic": _count(
                "SELECT COUNT(*) FROM memories_episodic WHERE is_valid = 1"
            ),
            "semantic": _count(
                "SELECT COUNT(*) FROM memories_semantic WHERE invalid_at IS NULL"
            ),
            "summaries": _count("SELECT COUNT(*) FROM session_summaries"),
            "working_sessions": _count(
                "SELECT COUNT(DISTINCT session_id) FROM working_memory_snapshot"
            ),
            "working_messages": _count("SELECT COUNT(*) FROM working_memory_snapshot"),
        }
        last_runs = {}
        for name in _RUN_TYPES:
            try:
                row = conn.execute(
                    """
                    SELECT status, created_at, description
                    FROM evolution_log
                    WHERE evolution_type = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT 1
                    """,
                    [name],
                ).fetchone()
                last_runs[name] = dict(row) if row is not None else None
            except Exception:  # noqa: BLE001 — 单任务日志读取失败不影响面板
                last_runs[name] = None
        return {
            "counts": counts,
            "last_runs": last_runs,
            "policy": {
                "quality_threshold": LOW_QUALITY_THRESHOLD,
                "max_memories": 1000,
                "max_semantic_memories": 500,
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
```

在 `backend/api/legacy_routes.py` 的 memory quality 路由挂载处（约 3466-3478）追加：

```python
from backend.api.legacy_memory_governance_routes import (
    router as legacy_memory_governance_routes_router,
)

router.include_router(legacy_memory_governance_routes_router)
```

- [x] **Step 4: 运行后端测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/api/test_memory_governance_routes.py -q`
Expected: PASS。

- [x] **Step 5: IPC 注册**

`electron/commandRoutes/memory.ts` 新增：

```ts
  get_memory_governance: {
    method: 'GET',
    path: () => '/api/v1/memory/governance',
  },
```

`electron/__tests__/commands.test.ts` 补一条路由断言；执行 `npm run ipc:manifest`。

- [x] **Step 6: 前端 API + 设置页面板**

`memoryApi.ts` 新增类型与方法：

```ts
export interface MemoryGovernance {
  counts: {
    episodic: number;
    semantic: number;
    summaries: number;
    workingSessions: number;
    workingMessages: number;
  };
  lastRuns: Record<string, { status: string; createdAt: number; description: string } | null>;
  policy: { qualityThreshold: number; maxMemories: number; maxSemanticMemories: number };
}

  async getGovernance(): Promise<MemoryGovernance> {
    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('get_memory_governance');
        const rec = isRecord(raw) ? raw : {};
        const counts = isRecord(rec.counts) ? rec.counts : {};
        const lastRunsRaw = isRecord(rec.last_runs) ? rec.last_runs : {};
        const policy = isRecord(rec.policy) ? rec.policy : {};
        const lastRuns: MemoryGovernance['lastRuns'] = {};
        for (const [name, v] of Object.entries(lastRunsRaw)) {
          lastRuns[name] = isRecord(v)
            ? {
                status: String(v.status ?? ''),
                createdAt: asNumber(v.created_at, 0),
                description: String(v.description ?? ''),
              }
            : null;
        }
        return {
          counts: {
            episodic: asNumber(counts.episodic, 0),
            semantic: asNumber(counts.semantic, 0),
            summaries: asNumber(counts.summaries, 0),
            workingSessions: asNumber(counts.working_sessions, 0),
            workingMessages: asNumber(counts.working_messages, 0),
          },
          lastRuns,
          policy: {
            qualityThreshold: asNumber(policy.quality_threshold, 0.55),
            maxMemories: asNumber(policy.max_memories, 1000),
            maxSemanticMemories: asNumber(policy.max_semantic_memories, 500),
          },
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },
```

`MemoryTab.tsx` 新增 section（放在「记忆固化」section 之后），组件内新增 state/订阅：

```tsx
  const [governance, setGovernance] = useState<MemoryGovernance | null>(null);
  const pruningRun = useEvolutionRunStore((s) => s.runs.memory_pruning ?? null);
  const reflectionRun = useEvolutionRunStore((s) => s.runs.memory_reflection ?? null);

  const loadGovernance = useCallback(async () => {
    try {
      setGovernance(await memoryApi.getGovernance());
    } catch {
      setGovernance(null);
    }
  }, []);

  useEffect(() => {
    void loadGovernance();
  }, [loadGovernance]);

  useEffect(() => {
    if (pruningRun?.state || reflectionRun?.state) {
      void loadGovernance();
    }
  }, [pruningRun?.state, reflectionRun?.state, loadGovernance]);
```

```tsx
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">记忆治理</h3>
        <p className="text-xs text-text-secondary mb-2">
          查看各层记忆规模与最近一次修剪/反思结果，并可手动运行。
        </p>
        <div
          className="grid grid-cols-2 gap-2 text-xs text-text-secondary mb-3"
          data-testid="memory-governance-counts"
        >
          {governance ? (
            <>
              <span>
                情景 {governance.counts.episodic} · 语义 {governance.counts.semantic}
              </span>
              <span>
                摘要 {governance.counts.summaries} · 工作会话 {governance.counts.workingSessions}
              </span>
              <span>工作消息 {governance.counts.workingMessages}</span>
              <span>低质量阈值 {governance.policy.qualityThreshold}</span>
            </>
          ) : (
            <span>统计数据不可用</span>
          )}
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            data-testid="memory-pruning-run"
            disabled={pruningRun?.state === 'running'}
            onClick={() => {
              void triggerEvolutionRun('memory_pruning').catch((err: unknown) => {
                toast.error(
                  t('settings.memory.consolidation_failed').replace(
                    '{error}',
                    String(err instanceof Error ? err.message : String(err)),
                  ),
                );
              });
            }}
            className="px-3 py-1.5 text-xs rounded-radius-sm border border-border text-text hover:bg-bg-hover disabled:opacity-50"
          >
            {pruningRun?.state === 'running'
              ? `修剪中…${pruningRun.phase_label ? ` · ${pruningRun.phase_label}` : ''}`
              : '立即修剪'}
          </button>
          <button
            type="button"
            data-testid="memory-reflection-run"
            disabled={reflectionRun?.state === 'running'}
            onClick={() => {
              void triggerEvolutionRun('memory_reflection').catch((err: unknown) => {
                toast.error(
                  t('settings.memory.consolidation_failed').replace(
                    '{error}',
                    String(err instanceof Error ? err.message : String(err)),
                  ),
                );
              });
            }}
            className="px-3 py-1.5 text-xs rounded-radius-sm border border-border text-text hover:bg-bg-hover disabled:opacity-50"
          >
            {reflectionRun?.state === 'running' ? '反思中…' : '立即反思'}
          </button>
        </div>
        {governance?.lastRuns.memory_pruning && (
          <p className="text-xs text-text-secondary mt-2" data-testid="memory-pruning-last">
            上次修剪：{governance.lastRuns.memory_pruning.description}
          </p>
        )}
      </section>
```

- [x] **Step 7: 前端测试**

在 `MemoryTab.test.tsx` 的 memoryApi mock 中补 `getGovernance: vi.fn().mockResolvedValue({...})`，新增用例：

```tsx
  it('renders governance counts and triggers pruning', async () => {
    render(<MemoryTab />);
    await waitFor(() =>
      expect(screen.getByTestId('memory-governance-counts')).toHaveTextContent('情景'),
    );
    fireEvent.click(screen.getByTestId('memory-pruning-run'));
    await waitFor(() => expect(triggerMock).toHaveBeenCalledWith('memory_pruning'));
  });
```

Run: `npm run test -- --run src/pages/settings/__tests__/MemoryTab.test.tsx`
Expected: PASS。

- [x] **Step 8: Commit**

```bash
git add backend/api/legacy_memory_governance_routes.py backend/api/legacy_routes.py \
  backend/tests/api/test_memory_governance_routes.py \
  electron/commandRoutes/memory.ts electron/__tests__/commands.test.ts electron/ipc-manifest.json \
  src/shared/api/memoryApi.ts src/pages/settings/MemoryTab.tsx src/pages/settings/__tests__/MemoryTab.test.tsx
git commit -m "feat(memory): 新增记忆治理统计端点与设置页治理面板"
```

---

### Task 8: 文档归档、架构棘轮与最终验证

**Files:**
- Modify: `docs/technical/145-memory-quality-optimization.md`（追加 P0 批次章节）
- Modify: `docs/technical/README.md`（若需更新 145 的一句话简介）
- Modify: `architecture-baseline.json`（按实测更新）
- Modify: 本计划文件（勾选步骤）

- [x] **Step 1: 更新技术文档**

在 `145-memory-quality-optimization.md` 末尾追加：

```markdown
## 八、P0 记忆治理批次（2026-12-10）

针对内网 Win7 部署版「记忆 860 条只增不减、工作记忆/会话摘要/低质量候选恒空」的根因修复：

| 问题 | 修复 |
|---|---|
| 主聊天流不写工作记忆 → 摘要永不触发 | `/chat/stream` 收尾把 user/assistant 写入 `WorkingMemory`，>3000 token 走 `ConsolidationPipeline` 生成摘要；`MemoryManager.consolidate` 补传 `summary_store` |
| 聊天压缩摘要不落记忆子系统 | `_persist_compaction` 同步写 `session_summaries`（READY） |
| 摘要页无入口 | 新增 `GET /memory/summaries/recent` + 记忆页会话选择器与摘要总数统计 |
| 低质量阈值 0.4 不可达 | 校准 `LOW_QUALITY_THRESHOLD=0.55`；候选端点返回 `total`；前端统计改用候选总数 |
| 注入即访问使低价值记忆免疫 | 修剪规则改用 `accessed_at` 陈旧度；新增 180 天年龄软归档与 semantic 容量上限（默认 500） |
| 抽取无准入门槛 | 同批去重（Jaccard≥0.95）、单轮上限 8 条、会话日配额 40 条、提示词只记长期事实 |
| 治理不可见 | `GET /memory/governance` + 设置页「记忆治理」面板与一键修剪/反思 |

所有失效均为软失效（`invalid_at` + `is_valid=0`）可恢复；无 schema 迁移。
```

- [x] **Step 2: 架构棘轮**

```bash
cd /home/fz/project/sage/.worktrees/feat-memory-governance-p0
node scripts/architecture-check.mjs
```

按输出把 growth violations 的文件在 `architecture-baseline.json` 中的行数改为当前实测值（`split('\n').length` 口径，即 `wc -l` + 1），只升不降。再次运行确认通过。

- [x] **Step 3: 全量目标测试**

```bash
cd /home/fz/project/sage/.worktrees/feat-memory-governance-p0
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_memory_quality_scorer.py \
  backend/tests/unit/test_evolution_tasks.py \
  backend/tests/unit/test_memory_extract_admission.py \
  backend/tests/unit/api/test_legacy_working_memory_wiring.py \
  backend/tests/unit/api/test_compaction_summary_persist.py \
  backend/tests/api/test_legacy_memory_list_agent_filter.py \
  backend/tests/api/test_memory_summaries_recent.py \
  backend/tests/api/test_memory_quality_candidates_total.py \
  backend/tests/api/test_memory_governance_routes.py -q
npm run test -- --run src/widgets/memory/__tests__/MemoryBrowser.test.tsx src/pages/settings/__tests__/MemoryTab.test.tsx
npm run ipc:manifest:check
```

Expected: 全部 PASS。

- [x] **Step 4: 前端构建（推荐）**

```bash
npm run build
```

- [x] **Step 5: 勾选计划并提交**

把本文件中已完成步骤的 `[ ]` 改为 `[x]`，然后：

```bash
git add docs/technical/145-memory-quality-optimization.md docs/technical/README.md \
  architecture-baseline.json docs/plans/2026-12-10_memory-governance-p0.md
git commit -m "docs(memory): 归档记忆治理 P0 批次并更新架构基线"
```

---

## 风险与回滚

- **工作记忆写入**：`_extract_legacy_chat_memory` 已受 `autoMemory` 开关与 `memory_off` 双重门控；写入失败只 warning。回滚 = revert Task 1 commit。
- **摘要入库**：`session_summaries` 允许同一会话多行（latest READY 注入），重复压缩只是多一条历史摘要；回滚 = revert Task 2 commit。
- **阈值 0.55**：`should_delete` 更积极，但仍有 30 天未访问门槛 + 组长保护；如需保守可改回常数。回滚 = revert Task 4 commit。
- **修剪软归档/容量**：全部软失效（可恢复）；`environment` 标签与组长/保留策略保护不变。回滚 = revert Task 5 commit。
- **抽取配额**：仅限制自动抽取，手动 `save_memory` 与用户编辑不受影响；配额查询失败自动放行。回滚 = revert Task 6 commit。

## 对 release/win7 的后续同步

本批次无 schema 迁移，全部为既有表操作，适合 cherry-pick。同步时注意：

- 新代码保持 Python 3.8 语法（本计划已约束 `typing.Optional/List/Dict`）。
- `architecture-baseline.json` 按 win7 分支实测值独立更新（不照抄 main）。
- win7 的 `MemoryBrowser.tsx` / `MemoryTab.tsx` 若存在分支差异，按 win7 现状手工冲突解决。
- 双分支需分别跑同一组测试；win7 的 pydantic v1 不影响本批次（无模型改动）。
