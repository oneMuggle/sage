# 上下文预算口径收敛（P1-5）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 run_loop 高水位、历史截断、压缩阈值、保留预算、注入预算、记忆预算六套口径收敛到单一 `ContextBudget` 模型；现有公开函数保留签名并改为薄委托，**行为不变**（用黄金值测试锁定）。

**Architecture:** 新增叶子模块 `backend/chat/context_budget_model.py`（只依赖 stdlib/typing，不 import 任何 `backend.*`，杜绝循环依赖），集中所有公式、常量与 env 解析；`context_first_aid` / `history_context` / `compaction` / `compaction_plan` / `context_budget` / `memory_budget` 改为委托并保留原常量别名。

**Tech Stack:** Python（py3.8 兼容 typing）、pytest。

**Spec:** 本文件 + `docs/plans/2026-12-05_context-mgmt-p1-hardening.md`（P1 已完成）。

## Global Constraints

- 后端命令用 `/home/fz/anaconda3/envs/sage-backend/bin/python`。
- py3.8 兼容：`Optional/List/Tuple/Dict`，无 PEP 585 注解。
- **行为保持**：所有已有公开函数返回值与既有逻辑逐项一致（含 env 覆盖、0=显式关闭、floor 1、legacy 回退 18000）；发现不一致必须修到一致，不允许顺手改阈值。
- `context_budget_model.py` 不得 import 任何 `backend.*` 模块（防止与 history/compaction 形成环）。
- 常量迁移后必须在原模块保留同名别名（`BUFFER_TOKENS`、`DEFAULT_COMPACT_THRESHOLD_TOKENS`、`DEFAULT_KEEP_RECENT_TOKENS`、`MAX_MEMORY_BUDGET_TOKENS` 等），避免 import 断裂。
- 中文 docstring；ruff 双引号。

---

## Task 1: 新建预算模型 + 黄金值测试

**Files:**
- Create: `backend/chat/context_budget_model.py`
- Test: `backend/tests/unit/chat/test_context_budget_model.py`（新建）

**Interfaces:**
- Produces: `ContextBudget`（frozen dataclass）；`resolve_context_budget(...)`；`derive_run_budget`；`resolve_run_budget`；`resolve_history_budget`；`resolve_compact_threshold`；`resolve_retain_tokens`；`resolve_inject_budget`；`resolve_memory_budget`；常量 `BUFFER_TOKENS / MAX_OUTPUT_RESERVE / DEFAULT_RUN_CTX_BUDGET_TOKENS / HISTORY_RESERVE_TOKENS / MIN_HISTORY_TOKEN_BUDGET / HISTORY_BUDGET_MULTIPLIER / DEFAULT_COMPACT_THRESHOLD_TOKENS / INJECT_BUDGET_RATIO / MIN_INJECT_BUDGET_TOKENS / RETAIN_* / MEMORY_*`。

- [x] **Step 1: 写测试**

```python
"""ContextBudget 单一预算模型（P1-5）：黄金值与边界。"""

from __future__ import annotations

from backend.chat.context_budget_model import (
    derive_run_budget,
    resolve_compact_threshold,
    resolve_context_budget,
    resolve_history_budget,
    resolve_inject_budget,
    resolve_memory_budget,
    resolve_retain_tokens,
    resolve_run_budget,
)


def test_run_budget_matches_legacy_formula():
    assert resolve_run_budget(128_000, 32_000) == (94_000, False)
    # 派生为 0 时回退默认 100k（legacy run_ctx_budget_tokens 语义）
    assert resolve_run_budget(8_192, 4_096) == (100_000, False)
    assert derive_run_budget(8_192, 4_096) == 0
    assert resolve_run_budget(None, None) == (100_000, False)


def test_run_budget_semantics_preserved(monkeypatch):
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "0")
    assert resolve_run_budget(128_000, 32_000) == (0, True)
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "900")
    assert resolve_run_budget(128_000, 32_000) == (900, False)
    assert resolve_run_budget(128_000, 32_000, overhead_tokens=5_000) == (1, False)


def test_history_budget_precedence(monkeypatch):
    monkeypatch.delenv("SAGE_HISTORY_TOKEN_BUDGET", raising=False)
    assert resolve_history_budget(128_000) == 128_000 - 16_384
    assert resolve_history_budget(None, explicit_compact_threshold=10_000) == 30_000
    assert resolve_history_budget(10_000, reserve_tokens=20_000) == 0
    monkeypatch.setenv("SAGE_HISTORY_TOKEN_BUDGET", "7777")
    assert resolve_history_budget(128_000) == 7_777


def test_compact_threshold_prefers_explicit():
    assert resolve_compact_threshold(6_000, 18_000) == 6_000
    assert resolve_compact_threshold(None, 18_000) == 18_000


def test_retain_tokens_formula(monkeypatch):
    monkeypatch.delenv("SAGE_COMPACT_KEEP_RECENT_TOKENS", raising=False)
    assert resolve_retain_tokens(100_000) == 20_000
    assert resolve_retain_tokens(10_000) == 2_000
    assert resolve_retain_tokens(100) == 33
    assert resolve_retain_tokens(None) == 12_000


def test_inject_and_memory_budgets():
    assert resolve_inject_budget(None) is None
    assert resolve_inject_budget(10_000) == 3_500
    assert resolve_inject_budget(5_000) == 3_000
    assert resolve_memory_budget(100_000, 10_000, 40_000) == 8_000
    assert resolve_memory_budget(10_000, 8_000, 3_000) == 500


def test_resolve_context_budget_composes():
    budget = resolve_context_budget(128_000, max_output_tokens=32_000)
    assert budget.run_budget_tokens == 94_000
    assert budget.history_budget_tokens == 128_000 - 16_384
    assert budget.compact_threshold_tokens == budget.history_budget_tokens
    assert budget.retain_tokens == 20_000
    assert budget.inject_budget_tokens == 44_800
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_context_budget_model.py -q`
Expected: FAIL（模块不存在）

- [x] **Step 3: 新建 `backend/chat/context_budget_model.py`**

```python
"""上下文预算单一模型（P1-5）。

此前六套口径各自硬编码公式与阈值：
- run_loop 高水位：``window - min(max_output, 21k) - 13k``
- 历史截断：``window - reserve``（缺窗口时 ``compact_threshold * 3``，下限 18k）
- 压缩阈值：显式 env/settings > 历史预算
- 保留预算：``min(阈值/5, 20k)``，且不超过阈值 1/3
- 注入预算：``max(3k, window * 0.35)``
- 记忆预算：剩余空间的 60% × 60%，夹在 [500, 8000]

本模块是唯一事实源；各调用方保留原函数签名并薄委托，行为保持不变。
仅依赖 stdlib，避免任何 import 环。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# ---- 常量 -----------------------------------------------------------------

DEFAULT_RUN_CTX_BUDGET_TOKENS = 100_000
ENV_RUN_CTX_BUDGET = "SAGE_RUN_CTX_BUDGET_TOKENS"
BUFFER_TOKENS = 13_000
MAX_OUTPUT_RESERVE = 21_000

HISTORY_RESERVE_TOKENS = 16_384
HISTORY_BUDGET_MULTIPLIER = 3
MIN_HISTORY_TOKEN_BUDGET = 18_000
ENV_HISTORY_BUDGET = "SAGE_HISTORY_TOKEN_BUDGET"

DEFAULT_COMPACT_THRESHOLD_TOKENS = 6_000

DEFAULT_KEEP_RECENT_TOKENS = 12_000
MIN_KEEP_RECENT_TOKENS = 2_000
MAX_KEEP_RECENT_TOKENS = 20_000
ENV_KEEP_RECENT_TOKENS = "SAGE_COMPACT_KEEP_RECENT_TOKENS"

INJECT_BUDGET_RATIO = 0.35
MIN_INJECT_BUDGET_TOKENS = 3_000

MEMORY_MAX_RATIO = 0.6
MEMORY_OUTPUT_RESERVE_RATIO = 0.4
MIN_MEMORY_BUDGET_TOKENS = 500
MAX_MEMORY_BUDGET_TOKENS = 8_000


@dataclass(frozen=True)
class ContextBudget:
    context_window: int
    max_output_tokens: int
    output_reserve: int
    tools_overhead_tokens: int
    history_reserve_tokens: int
    run_budget_tokens: int
    run_budget_disabled: bool
    history_budget_tokens: int
    compact_threshold_tokens: int
    retain_tokens: int
    inject_budget_tokens: Optional[int]


def _read_env_int(name: str) -> Optional[int]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        logger.warning("env %s=%r 不是合法整数，忽略", name, raw)
        return None


def resolve_output_reserve(max_output_tokens: Optional[int]) -> int:
    return min(max_output_tokens or 0, MAX_OUTPUT_RESERVE)


def derive_run_budget(
    context_window: Optional[int],
    max_output_tokens: Optional[int],
) -> int:
    """窗口派生预算（未扣 overhead，未 floor）：0 表示无法派生。"""
    if not context_window or context_window <= 0:
        return 0
    return max(
        0,
        int(context_window)
        - resolve_output_reserve(max_output_tokens)
        - BUFFER_TOKENS,
    )


def resolve_run_budget(
    context_window: Optional[int],
    max_output_tokens: Optional[int],
    overhead_tokens: int = 0,
    explicit_run: Optional[int] = None,
) -> Tuple[int, bool]:
    """返回 ``(budget, disabled)``。disabled=True 仅表示显式关闭。"""
    if explicit_run is None:
        env_value = _read_env_int(ENV_RUN_CTX_BUDGET)
        if env_value is not None and env_value >= 0:
            explicit_run = env_value
    if explicit_run is not None:
        if explicit_run == 0:
            return 0, True
        return max(1, explicit_run - max(0, int(overhead_tokens))), False
    derived = derive_run_budget(context_window, max_output_tokens)
    base = derived if derived > 0 else DEFAULT_RUN_CTX_BUDGET_TOKENS
    return max(1, base - max(0, int(overhead_tokens))), False


def resolve_history_budget(
    context_window: Optional[int],
    reserve_tokens: int = HISTORY_RESERVE_TOKENS,
    explicit_history: Optional[int] = None,
    explicit_compact_threshold: Optional[int] = None,
) -> int:
    if explicit_history is None:
        env_value = _read_env_int(ENV_HISTORY_BUDGET)
        if env_value is not None and env_value > 0:
            explicit_history = env_value
    if explicit_history is not None and explicit_history > 0:
        return explicit_history
    if context_window is not None and context_window > 0:
        return max(0, int(context_window) - int(reserve_tokens))
    threshold = (
        explicit_compact_threshold
        if explicit_compact_threshold is not None
        else DEFAULT_COMPACT_THRESHOLD_TOKENS
    )
    return max(threshold * HISTORY_BUDGET_MULTIPLIER, MIN_HISTORY_TOKEN_BUDGET)


def resolve_compact_threshold(
    explicit_threshold: Optional[int], history_budget: int
) -> int:
    if explicit_threshold is not None and explicit_threshold > 0:
        return explicit_threshold
    return history_budget


def resolve_retain_tokens(threshold: Optional[int]) -> int:
    env_value = _read_env_int(ENV_KEEP_RECENT_TOKENS)
    if env_value is not None and env_value > 0:
        return env_value
    if threshold and threshold > 0:
        preferred = min(threshold // 5, MAX_KEEP_RECENT_TOKENS)
        floor = min(MIN_KEEP_RECENT_TOKENS, max(1, threshold // 3))
        return max(floor, preferred)
    return DEFAULT_KEEP_RECENT_TOKENS


def resolve_inject_budget(context_window: Optional[int]) -> Optional[int]:
    if not context_window or context_window <= 0:
        return None
    return max(MIN_INJECT_BUDGET_TOKENS, int(context_window * INJECT_BUDGET_RATIO))


def resolve_memory_budget(
    context_window: int,
    system_prompt_tokens: int,
    history_tokens: int,
) -> int:
    if context_window <= 0:
        return MIN_MEMORY_BUDGET_TOKENS
    remaining = context_window - system_prompt_tokens - history_tokens
    if remaining <= 0:
        return MIN_MEMORY_BUDGET_TOKENS
    budget = int(remaining * MEMORY_MAX_RATIO * (1 - MEMORY_OUTPUT_RESERVE_RATIO))
    return max(MIN_MEMORY_BUDGET_TOKENS, min(budget, MAX_MEMORY_BUDGET_TOKENS))


def resolve_context_budget(
    context_window: Optional[int] = None,
    *,
    max_output_tokens: Optional[int] = None,
    tools_tokens: int = 0,
    reserve_tokens: int = HISTORY_RESERVE_TOKENS,
    explicit_history_budget: Optional[int] = None,
    explicit_compact_threshold: Optional[int] = None,
    explicit_run_budget: Optional[int] = None,
) -> ContextBudget:
    run_budget, disabled = resolve_run_budget(
        context_window,
        max_output_tokens,
        overhead_tokens=tools_tokens,
        explicit_run=explicit_run_budget,
    )
    history_budget = resolve_history_budget(
        context_window,
        reserve_tokens=reserve_tokens,
        explicit_history=explicit_history_budget,
        explicit_compact_threshold=explicit_compact_threshold,
    )
    compact_threshold = resolve_compact_threshold(
        explicit_compact_threshold, history_budget
    )
    return ContextBudget(
        context_window=int(context_window or 0),
        max_output_tokens=int(max_output_tokens or 0),
        output_reserve=resolve_output_reserve(max_output_tokens),
        tools_overhead_tokens=max(0, int(tools_tokens)),
        history_reserve_tokens=int(reserve_tokens),
        run_budget_tokens=run_budget,
        run_budget_disabled=disabled,
        history_budget_tokens=history_budget,
        compact_threshold_tokens=compact_threshold,
        retain_tokens=resolve_retain_tokens(compact_threshold),
        inject_budget_tokens=resolve_inject_budget(context_window),
    )


__all__ = [
    "BUFFER_TOKENS",
    "ContextBudget",
    "DEFAULT_COMPACT_THRESHOLD_TOKENS",
    "DEFAULT_KEEP_RECENT_TOKENS",
    "DEFAULT_RUN_CTX_BUDGET_TOKENS",
    "ENV_HISTORY_BUDGET",
    "ENV_KEEP_RECENT_TOKENS",
    "ENV_RUN_CTX_BUDGET",
    "HISTORY_BUDGET_MULTIPLIER",
    "HISTORY_RESERVE_TOKENS",
    "INJECT_BUDGET_RATIO",
    "MAX_KEEP_RECENT_TOKENS",
    "MAX_MEMORY_BUDGET_TOKENS",
    "MAX_OUTPUT_RESERVE",
    "MEMORY_MAX_RATIO",
    "MEMORY_OUTPUT_RESERVE_RATIO",
    "MIN_HISTORY_TOKEN_BUDGET",
    "MIN_INJECT_BUDGET_TOKENS",
    "MIN_KEEP_RECENT_TOKENS",
    "MIN_MEMORY_BUDGET_TOKENS",
    "derive_run_budget",
    "resolve_compact_threshold",
    "resolve_context_budget",
    "resolve_history_budget",
    "resolve_inject_budget",
    "resolve_memory_budget",
    "resolve_output_reserve",
    "resolve_retain_tokens",
    "resolve_run_budget",
]
```

- [x] **Step 4: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_context_budget_model.py -q`
Expected: PASS

- [x] **Step 5: 提交**

```bash
git add backend/chat/context_budget_model.py backend/tests/unit/chat/test_context_budget_model.py
git commit -m "feat(context): 新增单一 ContextBudget 预算模型（P1-5）"
```

---

## Task 2: 现有预算入口改为薄委托（行为保持）

**Files:**
- Modify: `backend/core/legacy/context_first_aid.py`
- Modify: `backend/chat/history_context.py`
- Modify: `backend/chat/compaction.py`
- Modify: `backend/chat/compaction_plan.py`
- Modify: `backend/chat/context_budget.py`
- Modify: `backend/chat/memory_budget.py`
- Test: `backend/tests/unit/chat/test_context_budget_delegation.py`（新建）

**Interfaces:**
- 所有既有公开函数签名不变；常量原名保留（从模型 re-export）。

- [x] **Step 1: 写黄金值委托测试**

```python
"""既有预算入口与模型一致（P1-5 行为保持）。"""

from __future__ import annotations

from backend.chat.compaction_plan import resolve_keep_recent_tokens
from backend.chat.context_budget import budget_for_window
from backend.chat.history_context import history_token_budget
from backend.chat.memory_budget import compute_memory_budget
from backend.core.legacy.context_first_aid import (
    effective_budget_tokens,
    run_ctx_budget_tokens,
)


def test_run_budget_delegates(monkeypatch):
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    assert effective_budget_tokens(128_000, 32_000) == 94_000
    assert run_ctx_budget_tokens(128_000, 32_000) == 94_000
    assert run_ctx_budget_tokens(128_000, 32_000, overhead_tokens=5_000) == 89_000
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "0")
    assert run_ctx_budget_tokens(128_000, 32_000) == 0


def test_history_budget_delegates(monkeypatch):
    monkeypatch.delenv("SAGE_HISTORY_TOKEN_BUDGET", raising=False)
    assert history_token_budget(128_000) == 128_000 - 16_384
    monkeypatch.delenv("SAGE_COMPACT_THRESHOLD", raising=False)
    assert history_token_budget(None) >= 18_000


def test_inject_and_retain_delegate():
    assert budget_for_window(10_000) == 3_500
    assert budget_for_window(None) is None
    assert resolve_keep_recent_tokens(100_000) == 12_000


def test_memory_budget_delegates():
    assert compute_memory_budget(100_000, 10_000, 40_000) == 8_000
    assert compute_memory_budget(10_000, 8_000, 3_000) == 500
```

- [x] **Step 2: 修改各模块**

1. `context_first_aid.py`：从模型 import 常量与 `derive_run_budget, resolve_run_budget`，删除本地同名常量；`effective_budget_tokens` → `return derive_run_budget(...)`；`run_ctx_budget_tokens` → `budget, _ = resolve_run_budget(...); return budget`。
2. `history_context.py`：常量改为模型别名；`history_token_budget` 保持"仅无窗口时读 get_compact_threshold"：
```python
    if effective_window is not None and effective_window > 0:
        return resolve_history_budget(effective_window, reserve_tokens=reserve)
    try:
        from backend.chat.compaction import get_compact_threshold
        threshold = get_compact_threshold()
    except Exception:  # noqa: BLE001
        threshold = DEFAULT_COMPACT_THRESHOLD_TOKENS
    return resolve_history_budget(
        None, reserve_tokens=reserve, explicit_compact_threshold=threshold
    )
```
3. `compaction.py`：`DEFAULT_COMPACT_THRESHOLD_TOKENS` 从模型 import；`default_compact_threshold` 末尾改为 `return resolve_history_budget(None)`（无显式覆盖时 18000，等价原逻辑且移除对 history_context 的延迟导入）。
4. `compaction_plan.py`：常量从模型 import；`resolve_keep_recent_tokens` → `return resolve_retain_tokens(threshold)`。
5. `context_budget.py`：`budget_for_window` → `return resolve_inject_budget(window)`；`BUDGET_RATIO/MIN_BUDGET_TOKENS` 保留为模型常量别名。
6. `memory_budget.py`：常量改模型别名；`compute_memory_budget` → `return resolve_memory_budget(...)`。

- [x] **Step 3: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_context_budget_delegation.py backend/tests/unit/chat/test_context_budget_model.py backend/tests/unit/test_context_pipeline.py backend/tests/unit/chat/test_compaction.py backend/tests/unit/chat/test_compaction_plan.py backend/tests/unit/test_history_context.py backend/tests/unit/test_token_meter.py -q`
Expected: PASS

- [x] **Step 4: 提交**

```bash
git add backend/core/legacy/context_first_aid.py backend/chat/history_context.py backend/chat/compaction.py backend/chat/compaction_plan.py backend/chat/context_budget.py backend/chat/memory_budget.py backend/tests/unit/chat/test_context_budget_delegation.py
git commit -m "refactor(context): 六套预算口径统一委托 ContextBudget（行为保持）"
```

---

## Task 3: 回归与收尾

- [x] **Step 1: 全量相关测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/chat/ backend/tests/unit/test_context_pipeline.py \
  backend/tests/unit/test_history_context.py backend/tests/unit/test_token_meter.py \
  backend/tests/unit/test_agent_run_loop.py backend/tests/api/test_session_compact_api.py \
  backend/tests/integration/test_chat_auto_compaction.py -q
```

- [x] **Step 2: 棘轮 + ruff**

```bash
cd /home/fz/project/sage/.worktrees/fix-context-mgmt-p1-5
node scripts/architecture-check.mjs
/home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check \
  backend/chat/context_budget_model.py backend/chat/context_budget.py \
  backend/chat/history_context.py backend/chat/compaction.py \
  backend/chat/compaction_plan.py backend/chat/memory_budget.py \
  backend/core/legacy/context_first_aid.py \
  backend/tests/unit/chat/test_context_budget_model.py \
  backend/tests/unit/chat/test_context_budget_delegation.py
```

- [x] **Step 3: 勾选计划并提交**

```bash
git add docs/plans/2026-12-05_context-mgmt-p1-5-budget.md
git commit -m "docs(plans): 记录上下文预算口径收敛实施进度"
```

---

## 风险评估

| 风险 | 缓解 |
|---|---|
| 行为漂移 | 黄金值测试覆盖 env/0 关闭/floor/legacy 回退；委托测试对比旧公式 |
| 循环依赖 | 模型层零 `backend.*` import；history 仍延迟 import compaction |
| 常量 import 断裂 | 原模块保留同名别名（含下划线私有常量） |
| DB 读取时机变化 | `history_token_budget` 保持"仅无窗口时读 settings" |
| 小阈值保留预算回归 | `resolve_retain_tokens` 沿用 P1 的自适应公式与测试 |
