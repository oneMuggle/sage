# 上下文管理 P2 批次 3 实施计划（去重开关 + 压缩 telemetry v34）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ① 给 microcompact 增加**显式开关**的重复工具结果去重（默认关闭，`SAGE_MICROCOMPACT_DEDUPE` 或参数开启）；② 扩展压缩遥测：v34 迁移给 `compaction_events` 加 `duration_ms / failure_class / layer_savings`，写入与统计一并接线。

**Architecture:** 均为追加式改动：去重沿用 batch1 的 `_clear_plan`（stale→generic→dedupe 优先级）；遥测走存量迁移框架（runner 注册 v34，历史条目不动），事件 dataclass 加可选字段，生产者在压缩前后计时/记录异常类名。

**Tech Stack:** Python（py3.8 兼容）、pytest、SQLite。

**Spec:** 本文件 + `docs/plans/2026-12-05_context-mgmt-p2-batch1.md`。

## Global Constraints

- 后端命令用 `/home/fz/anaconda3/envs/sage-backend/bin/python`。
- py3.8 typing；ruff 双引号；中文 docstring。
- 去重默认**关闭**（既有"最近 5 组保护 + 同内容填充测试"语义不变）；开启后仅替换旧副本为 `[重复工具结果已折叠：与后续结果相同]`，最新副本保留；媒体/错误/已清空受保护。
- 迁移纪律：v34 **只追加**，不改 v1–v33；迁移必须幂等（PRAGMA 检查列）；`test_schema_migrations.py` 期望集合同步加 34。
- 遥测 content-free：不写消息正文/摘要；`failure_class` 只写异常类名。

---

## Task 1: 重复工具结果去重（显式开关，默认关闭）

**Files:**
- Modify: `backend/core/legacy/context_microcompact.py`
- Test: `backend/tests/unit/test_context_microcompact.py`（追加用例）

**Interfaces:**
- Produces: `DEDUPED_SENTINEL`；`ENV_MICROCOMPACT_DEDUPE = "SAGE_MICROCOMPACT_DEDUPE"`；`_duplicate_result_indexes(messages) -> Set[int]`；`micro_compact(..., dedupe_duplicates: Optional[bool] = None)` / `estimate_savings(..., dedupe_duplicates: Optional[bool] = None)`。

- [x] **Step 1: 写测试（追加）**

```python
def test_duplicate_dedupe_off_by_default():
    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "查两次"},
        _assistant_call("r1", "read_file"),
        _tool_result("r1", "同内容" + "x" * 400),
        _assistant_call("r2", "read_file"),
        _tool_result("r2", "同内容" + "x" * 400),
    ]
    micro_compact(msgs)
    assert "同内容" in msgs[2]["content"]  # 默认不折叠（最近组保护）


def test_duplicate_dedupe_enabled_folds_oldest(monkeypatch):
    monkeypatch.delenv("SAGE_MICROCOMPACT_DEDUPE", raising=False)
    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "查两次"},
        _assistant_call("r1", "read_file"),
        _tool_result("r1", "同内容" + "x" * 400),
        _assistant_call("r2", "read_file"),
        _tool_result("r2", "同内容" + "x" * 400),
    ]
    micro_compact(msgs, dedupe_duplicates=True)
    assert msgs[2]["content"] == DEDUPED_SENTINEL
    assert "同内容" in msgs[4]["content"]


def test_duplicate_dedupe_env_enables(monkeypatch):
    monkeypatch.setenv("SAGE_MICROCOMPACT_DEDUPE", "1")
    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "查两次"},
        _assistant_call("r1", "read_file"),
        _tool_result("r1", "同内容" + "x" * 400),
        _assistant_call("r2", "read_file"),
        _tool_result("r2", "同内容" + "x" * 400),
    ]
    micro_compact(msgs)
    assert msgs[2]["content"] == DEDUPED_SENTINEL


def test_duplicate_dedupe_protects_media_and_errors():
    media = [{"type": "image", "source": {"data": "..."}}]
    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "媒体"},
        _assistant_call("r1", "read_file"),
        {"role": "tool", "tool_call_id": "r1", "content": media},
        _assistant_call("r2", "read_file"),
        {"role": "tool", "tool_call_id": "r2", "content": media},
    ]
    micro_compact(msgs, dedupe_duplicates=True)
    assert msgs[2]["content"] is media
    assert msgs[4]["content"] is media
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_context_microcompact.py -k dedupe -q`
Expected: FAIL（参数/常量不存在）

- [x] **Step 3: 实现**

`context_microcompact.py`：

1. 常量：
```python
DEDUPED_SENTINEL = "[重复工具结果已折叠：与后续结果相同]"
ENV_MICROCOMPACT_DEDUPE = "SAGE_MICROCOMPACT_DEDUPE"
_MIN_DEDUP_CHARS = 200
```
2. `_resolve_dedupe_enabled(explicit)`：explicit 优先；否则读 env（1/true/on/yes 为真）。
3. `_duplicate_result_indexes(messages) -> Set[int]`：仅白名单工具、非哨兵、非媒体、非错误、len ≥ `_MIN_DEDUP_CHARS`；`(工具名, content)` 记录最新下标；先前副本下标入集合。
4. `_clear_plan(..., dedupe_duplicates=False)`：stale → `SUPERSEDED_SENTINEL`；dedupe → `DEDUPED_SENTINEL`（不覆盖 stale）；generic → `CLEARED_SENTINEL`。
5. `estimate_savings(..., dedupe_duplicates: Optional[bool] = None)` 透传解析后的开关。
6. `micro_compact(..., dedupe_duplicates: Optional[bool] = None)`：dedupe 与 stale 同属确定性优化，**不受 min_token_savings 限制**；时间触发逻辑不变；日志追加 `dedupe=%d`。

- [x] **Step 4: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_context_microcompact.py -q`
Expected: PASS（既有 + 新增）

- [x] **Step 5: 提交**

```bash
git add backend/core/legacy/context_microcompact.py backend/tests/unit/test_context_microcompact.py
git commit -m "feat(context): microcompact 重复结果去重（显式开关，默认关闭）"
```

---

## Task 2: 压缩 telemetry 扩展（v34）

**Files:**
- Create: `backend/data/migrations/v34_compaction_telemetry.py`
- Modify: `backend/data/migrations/runner.py`（import + register 34）
- Modify: `backend/chat/compaction_events.py`（字段/写入/统计）
- Modify: `backend/chat/context_pipeline.py`（report.duration_ms + layer_savings 事件）
- Modify: `backend/api/chat_session_lifecycle.py`（duration_ms / failure_class）
- Modify: `backend/tests/unit/test_schema_migrations.py`（期望集合 +34）
- Test: `backend/tests/unit/chat/test_compaction_telemetry.py`（新建）

**Interfaces:**
- Produces: `CompactionEvent.duration_ms: int = 0`、`failure_class: str = ""`、`layer_savings: Dict[str,int] = field(default_factory=dict)`；`_v34_compaction_telemetry(conn)`。

- [x] **Step 1: 写测试**

```python
"""压缩遥测 v34：迁移列/写入/统计。"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

from backend.chat.compaction_events import (
    CompactionEvent,
    CompactionEventKind,
    CompactionOutcome,
    CompactionTrigger,
    _empty_stats,
)
from backend.data.migrations.v34_compaction_telemetry import (
    _v34_compaction_telemetry,
)


def _legacy_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE compaction_events ("
        "id TEXT PRIMARY KEY, session_id TEXT, kind TEXT NOT NULL,"
        "trigger_kind TEXT NOT NULL, outcome TEXT NOT NULL,"
        "tokens_before INTEGER NOT NULL DEFAULT 0,"
        "tokens_after INTEGER NOT NULL DEFAULT 0,"
        "layers_applied TEXT NOT NULL DEFAULT '[]',"
        "created_at INTEGER NOT NULL)"
    )
    return conn


def test_v34_adds_telemetry_columns_idempotently():
    conn = _legacy_conn()
    try:
        _v34_compaction_telemetry(conn)
        _v34_compaction_telemetry(conn)
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(compaction_events)")
        }
        assert {"duration_ms", "failure_class", "layer_savings"} <= columns
    finally:
        conn.close()


def test_event_dataclass_carries_telemetry_defaults():
    event = CompactionEvent(
        kind=CompactionEventKind.MECHANICAL,
        trigger=CompactionTrigger.TURN_THRESHOLD,
        outcome=CompactionOutcome.COMMITTED,
    )
    assert event.duration_ms == 0
    assert event.failure_class == ""
    assert event.layer_savings == {}


def test_empty_stats_has_telemetry_keys():
    stats = _empty_stats(days=7)
    assert stats["avg_duration_ms"] == 0
    assert stats["failure_classes"] == {}


def test_record_and_stats_include_duration_and_failure(monkeypatch):
    conn = _legacy_conn()
    _v34_compaction_telemetry(conn)
    fake = SimpleNamespace(get_connection=lambda: conn)
    monkeypatch.setattr("backend.data.database.get_database", lambda: fake)
    from backend.chat.compaction_events import (
        get_compaction_stats,
        record_compaction_event,
    )

    record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.MECHANICAL,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.COMMITTED,
            tokens_before=1000,
            tokens_after=400,
            duration_ms=123,
            layer_savings={"microcompact": 600},
        )
    )
    record_compaction_event(
        CompactionEvent(
            kind=CompactionEventKind.SUMMARY,
            trigger=CompactionTrigger.TURN_THRESHOLD,
            outcome=CompactionOutcome.FAILED,
            duration_ms=45,
            failure_class="TimeoutError",
        )
    )
    stats = get_compaction_stats(days=0)
    assert stats["avg_duration_ms"] == 84
    assert stats["failure_classes"] == {"TimeoutError": 1}
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_telemetry.py -q`
Expected: FAIL（模块不存在）

- [x] **Step 3: 新建迁移并注册**

`backend/data/migrations/v34_compaction_telemetry.py`：

```python
# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v34：compaction_events 遥测扩展。

新增 ``duration_ms``（压缩耗时）、``failure_class``（失败异常类名）、
``layer_savings``（JSON，对象：层名 → 节省 token）。content-free 纪律不变。
"""

from __future__ import annotations

from typing import Any

_NEW_COLUMNS = (
    ("duration_ms", "INTEGER NOT NULL DEFAULT 0"),
    ("failure_class", "TEXT NOT NULL DEFAULT ''"),
    ("layer_savings", "TEXT NOT NULL DEFAULT '{}'"),
)


def _v34_compaction_telemetry(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='compaction_events'"
    )
    if not cursor.fetchone():
        return
    cursor.execute("PRAGMA table_info(compaction_events)")
    columns = {row["name"] for row in cursor.fetchall()}
    for name, ddl in _NEW_COLUMNS:
        if name not in columns:
            cursor.execute(f"ALTER TABLE compaction_events ADD COLUMN {name} {ddl}")
    conn.commit()
```

`runner.py`：import `_v34_compaction_telemetry`，文件末尾 `register_migration(34, "compaction_telemetry", _v34_compaction_telemetry)`。

`test_schema_migrations.py`：期望集合加 `34`，注释补 `v34 compaction_events 遥测列`。

- [x] **Step 4: 扩展事件模型与统计**

`compaction_events.py`：`CompactionEvent` 增加三字段（默认值）；`record_compaction_event` INSERT 增加三列并序列化；`_empty_stats` 增加 `avg_duration_ms` / `failure_classes`；`get_compaction_stats` SELECT 增加 `duration_ms, failure_class` 并聚合。

- [x] **Step 5: 生产者接线**

`context_pipeline.py`：
- `CompressionReport` 增加 `duration_ms: int = 0`；
- `prepare()` 计时 `_prepare_layers` 并写入 `report.duration_ms`（`prepare_async` 计时含 LLM 的总时长）；
- `_record_event` 事件带 `duration_ms` 与 `layer_savings=dict(report.layer_savings)`。

`chat_session_lifecycle._maybe_auto_compact_session`：
- `try` 前记录 `started`；成功事件带 `duration_ms`；
- `except Exception as exc:` 的 FAILED 事件带 `duration_ms` 与 `failure_class=type(exc).__name__`，随后 `raise`。

- [x] **Step 6: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_telemetry.py backend/tests/unit/chat/test_compaction_events.py backend/tests/unit/test_schema_migrations.py backend/tests/unit/test_context_pipeline.py backend/tests/integration/test_chat_auto_compaction.py -q`
Expected: PASS

- [x] **Step 7: 提交**

```bash
git add backend/data/migrations/v34_compaction_telemetry.py backend/data/migrations/runner.py backend/chat/compaction_events.py backend/chat/context_pipeline.py backend/api/chat_session_lifecycle.py backend/tests/unit/test_schema_migrations.py backend/tests/unit/chat/test_compaction_telemetry.py
git commit -m "feat(context): 压缩遥测扩展 duration/failure_class/layer_savings（v34）"
```

---

## Task 3: 回归与收尾

- [x] **Step 1: 全量相关测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_context_microcompact.py \
  backend/tests/unit/chat/test_compaction_telemetry.py \
  backend/tests/unit/chat/test_compaction_events.py \
  backend/tests/unit/test_schema_migrations.py \
  backend/tests/unit/test_context_pipeline.py \
  backend/tests/unit/chat/ \
  backend/tests/integration/test_chat_auto_compaction.py -q
```

- [x] **Step 2: 棘轮 + ruff + py38**

```bash
cd /home/fz/project/sage/.worktrees/fix-context-mgmt-p2c
node scripts/architecture-check.mjs
/home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check \
  backend/core/legacy/context_microcompact.py backend/chat/compaction_events.py \
  backend/chat/context_pipeline.py backend/api/chat_session_lifecycle.py \
  backend/data/migrations/v34_compaction_telemetry.py \
  backend/data/migrations/runner.py \
  backend/tests/unit/test_context_microcompact.py \
  backend/tests/unit/chat/test_compaction_telemetry.py \
  backend/tests/unit/test_schema_migrations.py
/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_py38_compat.py
```

- [x] **Step 3: 勾选计划并提交**

```bash
git add docs/plans/2026-12-06_context-mgmt-p2-batch3.md
git commit -m "docs(plans): 记录上下文管理 P2 批次 3 实施进度"
```

---

## 风险评估

| 风险 | 缓解 |
|---|---|
| 迁移版本号冲突（并行 PR） | v34 为当前最大 +1；rebase/CI 冲突时按项目规则顺延 |
| 旧库缺 compaction_events 表 | 迁移先查 sqlite_master，缺表直接返回 |
| 去重误伤 | 默认关闭；仅白名单工具、长度 ≥200、保留最新副本；媒体/错误保护 |
| 遥测写入字段缺列（未迁移库） | 新列有 NOT NULL DEFAULT；未迁移库 INSERT 会失败 → `safe_record` 旁路吞错，与既有语义一致 |
