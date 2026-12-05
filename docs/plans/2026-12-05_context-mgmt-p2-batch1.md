# 上下文管理 P2 批次 1 实施计划（Trident-lite 预处理 + 记忆预算接线）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 落地两项自包含的 P2 优化：① microcompact 增加确定性预处理（旧读被写覆盖即淘汰 = Trident supersede）；② 把已实现但未接线的动态记忆预算接入 legacy producer，并修正 manager 对预算参数的解读。

**Architecture:** 均不改消息结构（只替换 content 哨兵），不引入 LLM 调用：
- `backend/core/legacy/context_microcompact.py` 增加 stale-read 确定性候选集（read_file 结果被后续 write/edit 覆盖即淘汰），与既有白名单清理合并为统一 `_clear_plan`。
- `backend/chat/memory_budget.py` 增加 `memory_items_for_budget(...)`；`backend/memory/manager.py` 用它直接解读预算；`backend/api/legacy_routes.py` 在记忆注入前解析窗口并计算预算。

**Tech Stack:** Python（py3.8 兼容）、pytest。

**Spec:** 本文件 + 对标调研记忆 `sage-context-mgmt-agent-projects-survey.md`（P2-2 / P2-4）。

## Global Constraints

- 后端命令用 `/home/fz/anaconda3/envs/sage-backend/bin/python`。
- py3.8 兼容 typing；中文 docstring；ruff 双引号。
- microcompact 结构不变量不变：**绝不增删消息**、`tool_call_id` 原样、媒体块/错误结果受保护、最近 5 组工具结果保护（stale/duplicate 例外场景见 Task 1）。
- 记忆注入 fail-safe：任何预算计算失败都回退既有行为（`memory_budget_tokens=None`），绝不阻断聊天。
- 行为可观测：日志记录 supersede/dedupe 命中数与记忆预算值（不含正文）。

---

## Task 1: Trident-lite 确定性预处理（P2-2）

**Files:**
- Modify: `backend/core/legacy/context_microcompact.py`
- Test: `backend/tests/unit/test_context_microcompact.py`（追加用例）

**Interfaces:**
- Produces: `SUPERSEDED_SENTINEL`；`_stale_read_indexes(messages) -> Set[int]`；`_clear_plan(messages, clear_error_results=False) -> Dict[int, str]`。

- [x] **Step 1: 写失败测试（追加）**

```python
def _assistant_call(call_id: str, name: str, arguments: str = "{}") -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        ],
    }


def _tool_result(call_id: str, content: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def test_stale_read_result_superseded_by_later_write():
    """read → write → read：第一次读取结果已过期，即使位于最近组也要淘汰。"""
    msgs = [
        {"role": "user", "content": "改文件"},
        _assistant_call("r1", "read_file", '{"path": "a.py"}'),
        _tool_result("r1", "旧内容" + "x" * 400),
        _assistant_call("w1", "edit_file", '{"path": "a.py"}'),
        _tool_result("w1", "done"),
        _assistant_call("r2", "read_file", '{"path": "a.py"}'),
        _tool_result("r2", "新内容" + "y" * 400),
    ]
    from backend.core.legacy.context_microcompact import (
        SUPERSEDED_SENTINEL,
        micro_compact,
    )

    micro_compact(msgs)
    assert msgs[2]["content"] == SUPERSEDED_SENTINEL
    assert "新内容" in msgs[6]["content"]


def test_read_result_kept_when_file_not_rewritten():
    msgs = [
        {"role": "user", "content": "看文件"},
        _assistant_call("r1", "read_file", '{"path": "a.py"}'),
        _tool_result("r1", "内容" + "x" * 400),
    ]
    from backend.core.legacy.context_microcompact import micro_compact

    micro_compact(msgs)
    assert "内容" in msgs[2]["content"]


def test_stale_protects_media_and_errors():
    media = [{"type": "image", "source": {"data": "..."}}]
    msgs = [
        {"role": "user", "content": "媒体"},
        _assistant_call("r1", "read_file", '{"path": "a.png"}'),
        {"role": "tool", "tool_call_id": "r1", "content": media},
        _assistant_call("w1", "edit_file", '{"path": "a.png"}'),
        _tool_result("w1", "done"),
    ]
    from backend.core.legacy.context_microcompact import micro_compact

    micro_compact(msgs)
    assert msgs[2]["content"] is media  # 媒体块原样保留
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_context_microcompact.py -k "stale or duplicate" -q`
Expected: FAIL（常量/行为不存在）

- [x] **Step 3: 实现**

在 `context_microcompact.py`：

1. 新增常量：
```python
SUPERSEDED_SENTINEL = "[旧工具结果已过期：该文件后续被修改]"
_WRITE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch", "create_file", "patch_file"})
```
2. 新增 `_call_paths(name, arguments) -> List[str]`（解析 JSON 字符串/dict；`apply_patch` 取 `patches[].file_path`；其余取 `path`），`_call_name(call)`。
3. 新增 `_stale_read_indexes(messages) -> Set[int]`：
   - 顺序扫描 assistant tool_calls：`read_file` 记录 `(call_id, path, writes_so_far[path])`；write 工具使 `writes_so_far[path] += 1`；
   - 扫描结束后 `writes_total`；若 `writes_total[path] > 记录值` → 该 call_id 对应的 tool 消息下标加入 stale；
   - 建立 `tool_call_id → 下标` 映射（仅 role=tool）。
4. 新增 `_clear_plan(messages, clear_error_results=False) -> Dict[int, str]`：
   - 先取 `_clearable_indexes` → `CLEARED_SENTINEL`；
   - stale 下标（仍排除媒体/错误/已清空）→ `SUPERSEDED_SENTINEL`（覆盖 generic）。
5. `estimate_savings` / `micro_compact` 改为基于 `_clear_plan`：按 plan 的哨兵逐条写入；stale 清理**不受 `min_token_savings` 与最近组保护限制**（确定性正确性优先），generic 清理仍受阈值与保留区约束；日志追加 `stale=%d`。

- [x] **Step 4: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_context_microcompact.py -q`
Expected: PASS（含既有用例）

- [x] **Step 5: 提交**

```bash
git add backend/core/legacy/context_microcompact.py backend/tests/unit/test_context_microcompact.py
git commit -m "feat(context): microcompact 增加 stale-read 淘汰（P2）"
```

---

## Task 2: 记忆预算接线（P2-4）

**Files:**
- Modify: `backend/chat/memory_budget.py`（新增 `memory_items_for_budget`）
- Modify: `backend/memory/manager.py`（预算直接解读）
- Modify: `backend/api/legacy_routes.py`（注入前计算并传入预算）
- Test: `backend/tests/unit/test_memory_budget_wiring.py`（新建）

**Interfaces:**
- Produces: `memory_items_for_budget(budget_tokens, categories=3, avg_item_tokens=200) -> Tuple[int, int]`（返回 `(per_category_limit, max_items)`）。

- [x] **Step 1: 写测试**

```python
"""记忆预算接线（P2）：预算 → 每类条数；manager 直接解读。"""

from __future__ import annotations

from unittest.mock import MagicMock

from backend.chat.memory_budget import memory_items_for_budget
from backend.data.database import Database
from backend.memory.episodic import EpisodicMemory
from backend.memory.manager import MemoryManager
from backend.memory.semantic import SemanticMemory
from backend.memory.working import WorkingMemory


def test_memory_items_for_budget():
    assert memory_items_for_budget(1600) == (2, 8)
    assert memory_items_for_budget(600) == (1, 3)
    assert memory_items_for_budget(8000) == (13, 40)
    assert memory_items_for_budget(0) == (1, 1)


def test_manager_uses_budget_directly(tmp_db_path):
    db = Database(db_path=tmp_db_path)
    db.init_db()
    manager = MemoryManager(
        working=WorkingMemory(max_size=10, max_tokens=2000),
        episodic=EpisodicMemory(db),
        semantic=SemanticMemory(db),
    )
    manager.episodic.get_recent = MagicMock(return_value=[])
    manager.semantic.search = MagicMock(return_value=[])
    manager.get_context_with_hits(memory_budget_tokens=1600)
    # 1600 token -> 8 条 -> 每类 2 条
    assert manager.episodic.get_recent.call_args.kwargs["limit"] == 2
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_memory_budget_wiring.py -q`
Expected: FAIL（`memory_items_for_budget` 不存在 / manager 解读不符）

- [x] **Step 3: 实现**

1. `memory_budget.py`：
```python
def memory_items_for_budget(
    budget_tokens: int,
    categories: int = 3,
    avg_item_tokens: int = 200,
) -> Tuple[int, int]:
    """把记忆 token 预算换算为 (每类条数上限, 总条数上限)。"""
    if budget_tokens <= 0:
        return 1, 1
    max_items = max(1, int(budget_tokens) // max(1, int(avg_item_tokens)))
    per_category = max(1, max_items // max(1, int(categories)))
    return per_category, max_items
```
（`__all__` 追加。）

2. `manager.get_context_with_hits`：预算分支改为
```python
        if memory_budget_tokens is not None and memory_budget_tokens > 0:
            per_category_limit, _max_items = memory_items_for_budget(
                memory_budget_tokens, categories=_NUM_CATEGORIES
            )
            preview_chars = MAX_MEMORY_PREVIEW_CHARS
```
（移除 `compute_memory_budget_detail(context_window=budget+16384, ...)` 的错误换算；`_NUM_CATEGORIES` 提前定义。）

3. `legacy_routes.py` L13 注入块：
```python
            l13_hits: list = []
            try:
                l13_memory_manager = getattr(agent, "memory_manager", None)
                if l13_memory_manager is not None and not memory_off:
                    memory_budget_tokens = None
                    try:
                        from backend.chat.context_budget_model import resolve_memory_budget
                        from backend.chat.token_estimator import (
                            estimate_messages_tokens as _estimate_memory_msgs,
                            estimate_tokens as _estimate_memory_text,
                        )

                        _memory_window = _resolve_effective_window(
                            model_id=data.model,
                            max_context=data.max_context,
                            request_endpoint_id=data.endpoint_id,
                            auto_context=data.auto_context,
                        )
                        if _memory_window:
                            _system_tokens = _estimate_memory_text(system_content)
                            _history_tokens = _estimate_memory_msgs(
                                [
                                    {
                                        "role": getattr(row, "role", ""),
                                        "content": getattr(row, "content", ""),
                                    }
                                    for row in history_rows
                                ]
                            )
                            memory_budget_tokens = resolve_memory_budget(
                                int(_memory_window), _system_tokens, _history_tokens
                            )
                    except Exception as budget_err:  # noqa: BLE001 — 预算失败回退默认
                        logger.debug(
                            f"[REQ {request_id}] memory budget skipped: {budget_err}"
                        )
                    active_segment_id = repo.get_active_segment_id(data.session_id)
                    l13_memory, l13_hits = l13_memory_manager.get_context_with_hits(
                        limit=10,
                        session_id=data.session_id,
                        segment_id=active_segment_id,
                        memory_budget_tokens=memory_budget_tokens,
                    )
                    if l13_memory and str(l13_memory).strip():
                        dynamic_context_parts.append(
                            "以下是相关的记忆上下文：\n" + str(l13_memory)
                        )
```
注意：`_resolve_effective_window` 已在模块导入（line 36），此处复用；后续 line ~2225 的重复解析保持不变（行为一致）。

- [x] **Step 4: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_memory_budget_wiring.py backend/tests/unit/test_memory_manager.py backend/tests/integration/test_chat_auto_compaction.py -q`
Expected: PASS

- [x] **Step 5: 提交**

```bash
git add backend/chat/memory_budget.py backend/memory/manager.py backend/api/legacy_routes.py backend/tests/unit/test_memory_budget_wiring.py
git commit -m "feat(context): 动态记忆预算接入 legacy 注入路径（P2）"
```

---

## Task 3: 回归与收尾

- [x] **Step 1: 全量相关测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_context_microcompact.py \
  backend/tests/unit/test_memory_budget_wiring.py \
  backend/tests/unit/test_memory_manager.py \
  backend/tests/unit/test_context_pipeline.py \
  backend/tests/unit/chat/ \
  backend/tests/integration/test_chat_auto_compaction.py -q
```

- [x] **Step 2: 棘轮 + ruff + py38**

```bash
cd /home/fz/project/sage/.worktrees/fix-context-mgmt-p2
node scripts/architecture-check.mjs
/home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check \
  backend/core/legacy/context_microcompact.py backend/chat/memory_budget.py \
  backend/memory/manager.py backend/api/legacy_routes.py \
  backend/tests/unit/test_context_microcompact.py \
  backend/tests/unit/test_memory_budget_wiring.py
/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_py38_compat.py
```

- [x] **Step 3: 勾选计划并提交**

```bash
git add docs/plans/2026-12-05_context-mgmt-p2-batch1.md
git commit -m "docs(plans): 记录上下文管理 P2 批次 1 实施进度"
```

---

## 范围说明

P2 其余项（重复工具结果去重、prompt cache 破坏归因、压缩 telemetry 扩展、子代理 isolated/fork handoff）放到后续批次；其中"全局去重"与既有"最近 5 组保护 + 相同内容填充测试"语义冲突，需先设计成显式开关（默认关闭）再落地。本批先落地"零 LLM 成本、可直接验证"的两项。

## 风险评估

| 风险 | 缓解 |
|---|---|
| stale 判定误伤（路径解析失败/相对路径歧义） | 解析失败一律跳过；仅 read_file 单 path 与 write 工具全路径精确字符串比较 |
| 去重误伤（内容相同但语义不同） | 仅白名单工具、长度 ≥200、保留最新副本 |
| 记忆预算拉高注入量 | 预算公式沿用 `ContextBudget`（剩余空间 60%×60%，上限 8k）；preview 800 字符上限沿用 |
| 生产路径变慢 | 只多两次线性扫描（O(n)），无 LLM/IO |
