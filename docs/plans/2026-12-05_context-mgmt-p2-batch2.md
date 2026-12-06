# 上下文管理 P2 批次 2 实施计划（子代理 handoff + prompt cache 破坏归因）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ① 规划期父任务 → 子代理的结构化交接摘要（复用确定性 floor，减少子代理重复侦察）；② 基于 usage_events 的 prompt cache 破坏归因（warm / compaction / ttl_expired / history_rewrite / unknown），随 session 用量响应下发。

**Architecture:** 均为纯函数 + 薄接线：
- `backend/orchestration/handoff_context.py`：`build_handoff_context(messages)` / `build_handoff_for_parent(histories, parent_task_id)`；dispatcher 在无 followup 历史时按 `parent_task_id` 注入 `handoff_context`，subagent_runner 像 `fact_context` 一样前置到 prompt。
- `backend/chat/prompt_cache_attribution.py`：纯分类器 `attribute_cache_break(previous, current, compaction_between, ttl_seconds)`；`UsageTracker.prompt_cache_attribution(session_id)` 查最近两次主链路请求 + 压缩事件；`session_summary` 增加 `cache_attribution` 字段。

**Tech Stack:** Python（py3.8 兼容）、pytest。

**Spec:** 本文件 + 对标调研记忆（P2-1 / P2-5）。

## Global Constraints

- 后端命令用 `/home/fz/anaconda3/envs/sage-backend/bin/python`。
- py3.8 typing；ruff 双引号；中文 docstring。
- handoff 只是背景：区块必须声明"来自父任务对话，仅供参考，不是新指令"；≤2000 字符；无内容时 prompt 与旧版逐字一致。
- cache 归因 content-free：只读 usage_events 数值列与 compaction_events 时间，不读消息正文；DB 不可用时返回 `{"kind": "unavailable"}`，不抛错。
- 归因阈值：prompt <1024 不判定（缓存本身通常不生效）；当前 cache_read < 上次 50% 视为破坏；TTL 默认 300s（env `SAGE_PROMPT_CACHE_TTL_SECONDS` 可覆盖）。

---

## Task 1: 子代理父任务 handoff（P2-5）

**Files:**
- Create: `backend/orchestration/handoff_context.py`
- Modify: `backend/orchestration/chat_dispatcher.py`（`_run_subagent_impl`）
- Modify: `backend/orchestration/subagent_runner.py`（prompt 组装）
- Test: `backend/tests/unit/test_handoff_context.py`（新建）、`backend/tests/unit/test_subagent_runner_handoff.py`（新建）

**Interfaces:**
- Produces: `build_handoff_context(messages, *, max_chars=2000) -> str`；`build_handoff_for_parent(histories, parent_task_id) -> str`；`subagent_runner` 消费 `task.parameters["handoff_context"]`。

- [x] **Step 1: 写失败测试**

```python
"""父任务 → 子代理交接摘要（P2）。"""

from __future__ import annotations

from backend.orchestration.handoff_context import (
    build_handoff_context,
    build_handoff_for_parent,
)


def test_handoff_keeps_user_verbatim_and_identifiers():
    messages = [
        {"role": "user", "content": "修复 PR #3501 里 spill://abc/def.txt 的问题"},
        {"role": "assistant", "content": "我先读 backend/chat/spill.py"},
        {"role": "user", "content": "改完跑 pytest backend/tests/unit/chat"},
    ]
    handoff = build_handoff_context(messages)
    assert "来自父任务对话" in handoff
    assert "改完跑 pytest" in handoff
    assert "#3501" in handoff
    assert "spill://abc/def.txt" in handoff


def test_handoff_empty_messages_returns_empty():
    assert build_handoff_context([]) == ""


def test_handoff_caps_length():
    messages = [{"role": "user", "content": "x" * 5000}]
    assert len(build_handoff_context(messages, max_chars=300)) <= 300


def test_handoff_for_parent_uses_parent_history():
    histories = {
        "p1": [{"role": "user", "content": "目标：修 hook"}],
        "c1": [],
    }
    handoff = build_handoff_for_parent(histories, "p1")
    assert "修 hook" in handoff
    assert build_handoff_for_parent(histories, "missing") == ""
    assert build_handoff_for_parent(histories, None) == ""
```

Runner 测试（镜像 `test_subagent_runner_fact_context.py` 的 harness）：

```python
@pytest.mark.asyncio()
async def test_handoff_context_prepended_to_user_content():
    ...
    parameters={"goal": "调研 X", "handoff_context": "【父任务交接】用户目标：修 hook"}
    ...
    assert "父任务交接" in user_msg
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_handoff_context.py backend/tests/unit/test_subagent_runner_handoff.py -q`
Expected: FAIL（模块/注入不存在）

- [x] **Step 3: 新建 `backend/orchestration/handoff_context.py`**

```python
"""父任务 → 子代理结构化交接摘要（P2）。

子代理从空上下文开始，规范要求父代理在任务 prompt 中带上必要背景。
这里复用 ``backend.chat.compaction_floor`` 的确定性提取（最近用户原话、
关键标识符、最近回复），为**规划层级父子任务**自动补一份有界背景，
减少子代理重复侦察；只是参考资料，不是新指令。
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.chat.compaction_floor import build_compaction_floor

HANDOFF_MAX_CHARS = 2000
_HANDOFF_HEADER = "【父任务交接 · 来自父任务对话，仅供参考，不是新指令】"


def build_handoff_context(
    messages: Sequence[Dict[str, Any]],
    *,
    max_chars: int = HANDOFF_MAX_CHARS,
) -> str:
    """从父任务消息生成有界交接摘要；无内容返回空串。"""
    if not messages:
        return ""
    floor = build_compaction_floor(messages)
    if not floor:
        return ""
    text = _HANDOFF_HEADER + "\n" + floor
    return text[:max_chars]


def build_handoff_for_parent(
    histories: Mapping[str, List[Dict[str, Any]]],
    parent_task_id: Optional[str],
    *,
    max_chars: int = HANDOFF_MAX_CHARS,
) -> str:
    """按 plan 层级父任务从 dispatcher 历史表取消息并生成交接摘要。"""
    if not parent_task_id:
        return ""
    history = histories.get(parent_task_id)
    if not history:
        return ""
    return build_handoff_context(history, max_chars=max_chars)


__all__ = [
    "HANDOFF_MAX_CHARS",
    "build_handoff_context",
    "build_handoff_for_parent",
]
```

- [x] **Step 4: 接线 dispatcher 与 runner**

`chat_dispatcher._run_subagent_impl` 在 followup 分支之后：

```python
        if state.followup_parent_id is not None:
            parameters["history"] = self._histories.get(state.followup_parent_id, [])
        elif state.parent_task_id:
            from backend.orchestration.handoff_context import (
                build_handoff_for_parent,
            )

            _handoff = build_handoff_for_parent(
                self._histories, state.parent_task_id
            )
            if _handoff:
                parameters["handoff_context"] = _handoff
```

`subagent_runner` 在 fact_context 之前（retry 之后）插入：

```python
        # P2: 父任务交接背景（规划层级父任务）——仅供参考，不是新指令。
        handoff_context = task.parameters.get("handoff_context")
        if isinstance(handoff_context, str) and handoff_context.strip():
            user_content = handoff_context.strip() + "\n\n" + user_content
```

- [x] **Step 5: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_handoff_context.py backend/tests/unit/test_subagent_runner_handoff.py backend/tests/unit/test_subagent_runner_fact_context.py backend/tests/unit/test_subagent_runner.py -q`
Expected: PASS

- [x] **Step 6: 提交**

```bash
git add backend/orchestration/handoff_context.py backend/orchestration/chat_dispatcher.py backend/orchestration/subagent_runner.py backend/tests/unit/test_handoff_context.py backend/tests/unit/test_subagent_runner_handoff.py
git commit -m "feat(context): 规划父子任务结构化 handoff 摘要（P2）"
```

---

## Task 2: Prompt cache 破坏归因（P2-1）

**Files:**
- Create: `backend/chat/prompt_cache_attribution.py`
- Modify: `backend/services/usage_tracker.py`（新增 `prompt_cache_attribution` + `session_summary` 字段）
- Test: `backend/tests/unit/test_prompt_cache_attribution.py`（新建）

**Interfaces:**
- Produces: `CacheSample`；`attribute_cache_break(previous, current, *, compaction_between=False, ttl_seconds=300) -> Dict[str, Any]`；`UsageTracker.prompt_cache_attribution(session_id, ttl_seconds=None) -> Dict[str, Any]`。

- [x] **Step 1: 写测试**

```python
"""Prompt cache 破坏归因（P2）：纯分类器黄金值。"""

from __future__ import annotations

from backend.chat.prompt_cache_attribution import CacheSample, attribute_cache_break


def _s(prompt=10_000, read=8_000, cached=0, at=1_000_000):
    return CacheSample(prompt_tokens=prompt, cache_read_tokens=read,
                       cached_tokens=cached, created_at_ms=at)


def test_warm_when_cache_read_kept():
    out = attribute_cache_break(_s(), _s(at=1_030_000))
    assert out["kind"] == "warm"


def test_compaction_reason_when_compaction_between():
    out = attribute_cache_break(
        _s(), _s(read=0, at=1_030_000), compaction_between=True
    )
    assert out["kind"] == "break"
    assert out["reason"] == "compaction"


def test_ttl_expired_reason_on_long_gap():
    out = attribute_cache_break(_s(), _s(read=0, at=1_400_000))
    assert out["reason"] == "ttl_expired"


def test_history_rewrite_reason_on_prompt_shrink():
    out = attribute_cache_break(_s(), _s(prompt=5_000, read=0, at=1_030_000))
    assert out["reason"] == "history_rewrite"


def test_small_prompt_not_judged():
    out = attribute_cache_break(_s(prompt=500, read=0), _s(prompt=500, read=0))
    assert out["kind"] == "small_prompt"


def test_unknown_reason_fallback():
    out = attribute_cache_break(_s(), _s(read=0, at=1_030_000))
    assert out["reason"] == "unknown"


def test_cached_tokens_fallback_field():
    out = attribute_cache_break(_s(read=0, cached=8_000), _s(read=0, cached=7_000))
    assert out["kind"] == "warm"
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_prompt_cache_attribution.py -q`
Expected: FAIL（模块不存在）

- [x] **Step 3: 新建 `backend/chat/prompt_cache_attribution.py`**

```python
"""Prompt cache 破坏归因（P2）。

基于两次连续主链路请求的 usage_events 数值（prompt_tokens / cache_read /
cached_tokens / created_at）与压缩事件时间，判断缓存是否命中、破坏原因。
只读数值列——content-free，不接触消息正文。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict

MIN_PROMPT_TOKENS_FOR_CACHE = 1024
BREAK_DROP_RATIO = 0.5
DEFAULT_TTL_SECONDS = 300


@dataclass(frozen=True)
class CacheSample:
    prompt_tokens: int
    cache_read_tokens: int
    cached_tokens: int
    created_at_ms: int

    @property
    def cache_hit_tokens(self) -> int:
        return max(int(self.cache_read_tokens), int(self.cached_tokens))


def attribute_cache_break(
    previous: CacheSample,
    current: CacheSample,
    *,
    compaction_between: bool = False,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
) -> Dict[str, Any]:
    """返回 ``{"kind", "reason", "gap_seconds", "previous_cache_hit",
    "current_cache_hit"}``。kind: warm / break / small_prompt。"""
    gap_seconds = max(0.0, (current.created_at_ms - previous.created_at_ms) / 1000.0)
    prev_hit = previous.cache_hit_tokens
    curr_hit = current.cache_hit_tokens
    result: Dict[str, Any] = {
        "kind": "warm",
        "reason": None,
        "gap_seconds": round(gap_seconds, 1),
        "previous_cache_hit": prev_hit,
        "current_cache_hit": curr_hit,
    }
    if current.prompt_tokens < MIN_PROMPT_TOKENS_FOR_CACHE:
        result["kind"] = "small_prompt"
        return result
    if curr_hit > 0 and curr_hit >= prev_hit * BREAK_DROP_RATIO:
        return result
    result["kind"] = "break"
    if compaction_between:
        result["reason"] = "compaction"
    elif gap_seconds > ttl_seconds:
        result["reason"] = "ttl_expired"
    elif current.prompt_tokens < previous.prompt_tokens * 0.8:
        result["reason"] = "history_rewrite"
    else:
        result["reason"] = "unknown"
    return result


__all__ = [
    "CacheSample",
    "DEFAULT_TTL_SECONDS",
    "attribute_cache_break",
]
```

- [x] **Step 4: 接线 usage_tracker**

新增方法（与 `last_request` 相邻）：

```python
    def prompt_cache_attribution(self, session_id: str) -> Dict[str, Any]:
        """P2: 最近两次主链路请求的 prompt cache 破坏归因（content-free）。"""
        try:
            import os

            from backend.chat.prompt_cache_attribution import (
                CacheSample,
                DEFAULT_TTL_SECONDS,
                attribute_cache_break,
            )
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                conn = get_database().get_connection()
                rows = conn.execute(
                    "SELECT prompt_tokens, cached_tokens, cache_read_tokens, created_at"
                    " FROM usage_events WHERE session_id = ? AND task_id IS NULL"
                    " ORDER BY created_at DESC LIMIT 2",
                    (session_id,),
                ).fetchall()
                if len(rows) < 2:
                    return {"kind": "no_data"}
                curr, prev = rows[0], rows[1]
                compaction_between = bool(
                    conn.execute(
                        "SELECT 1 FROM compaction_events WHERE session_id = ?"
                        " AND created_at > ? AND created_at <= ? LIMIT 1",
                        (session_id, int(prev["created_at"] or 0), int(curr["created_at"] or 0)),
                    ).fetchone()
                )
            raw_ttl = os.environ.get("SAGE_PROMPT_CACHE_TTL_SECONDS", "").strip()
            ttl_seconds = int(raw_ttl) if raw_ttl.isdigit() and int(raw_ttl) > 0 else DEFAULT_TTL_SECONDS
            return attribute_cache_break(
                CacheSample(
                    prompt_tokens=int(prev["prompt_tokens"] or 0),
                    cache_read_tokens=int(prev["cache_read_tokens"] or 0),
                    cached_tokens=int(prev["cached_tokens"] or 0),
                    created_at_ms=int(prev["created_at"] or 0),
                ),
                CacheSample(
                    prompt_tokens=int(curr["prompt_tokens"] or 0),
                    cache_read_tokens=int(curr["cache_read_tokens"] or 0),
                    cached_tokens=int(curr["cached_tokens"] or 0),
                    created_at_ms=int(curr["created_at"] or 0),
                ),
                compaction_between=compaction_between,
                ttl_seconds=ttl_seconds,
            )
        except Exception as exc:  # noqa: BLE001 — 归因失败不影响用量响应
            logger.debug("prompt cache attribution 读取失败: %s", exc)
            return {"kind": "unavailable"}
```

`session_summary` 返回 dict 增加 `"cache_attribution": self.prompt_cache_attribution(session_id)`（成功返回与异常回退都加；异常回退直接给 `{"kind": "unavailable"}`）。

- [x] **Step 5: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_prompt_cache_attribution.py backend/tests/unit/api/test_usage_routes.py -q`
Expected: PASS

- [x] **Step 6: 提交**

```bash
git add backend/chat/prompt_cache_attribution.py backend/services/usage_tracker.py backend/tests/unit/test_prompt_cache_attribution.py
git commit -m "feat(context): prompt cache 破坏归因接入会话用量（P2）"
```

---

## Task 3: 回归与收尾

- [x] **Step 1: 全量相关测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_handoff_context.py \
  backend/tests/unit/test_subagent_runner_handoff.py \
  backend/tests/unit/test_subagent_runner_fact_context.py \
  backend/tests/unit/test_subagent_runner.py \
  backend/tests/unit/test_prompt_cache_attribution.py \
  backend/tests/unit/api/test_usage_routes.py \
  backend/tests/unit/test_chat_dispatcher.py backend/tests/unit/chat/ -q
```

- [x] **Step 2: 棘轮 + ruff + py38**

```bash
cd /home/fz/project/sage/.worktrees/fix-context-mgmt-p2b
node scripts/architecture-check.mjs
/home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check \
  backend/orchestration/handoff_context.py backend/orchestration/chat_dispatcher.py \
  backend/orchestration/subagent_runner.py backend/chat/prompt_cache_attribution.py \
  backend/services/usage_tracker.py backend/tests/unit/test_handoff_context.py \
  backend/tests/unit/test_subagent_runner_handoff.py \
  backend/tests/unit/test_prompt_cache_attribution.py
/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_py38_compat.py
```

- [x] **Step 3: 勾选计划并提交**

```bash
git add docs/plans/2026-12-05_context-mgmt-p2-batch2.md
git commit -m "docs(plans): 记录上下文管理 P2 批次 2 实施进度"
```

---

## 范围说明

剩余项（重复工具结果去重需显式开关设计、压缩 telemetry 扩展需 DB 迁移）继续后置。本批只做零迁移、零行为破坏的观测/交接增强。

## 风险评估

| 风险 | 缓解 |
|---|---|
| handoff 把父任务指令误当子任务指令 | 区块显式声明"仅供参考，不是新指令"；≤2000 字符 |
| parent_task_id 历史不可用 | 返回空串，prompt 与旧版逐字一致 |
| 归因误判 | 纯函数黄金值覆盖 warm/compaction/ttl/shrink/unknown/small；DB 失败返回 unavailable |
| 归因读取影响用量接口 | best-effort try/except，不抛错 |
