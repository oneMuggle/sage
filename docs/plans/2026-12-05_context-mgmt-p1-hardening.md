# 上下文管理 P1 加固 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 P0 接线之上补齐压缩的保真与鲁棒性：确定性压缩底座 + fail-open、token 预算切点与锚点保护、会话自动压缩的前缀复用与失败降级。

**Architecture:** 新增两个纯函数模块（`compaction_floor.py` 负责 model-free 关键信息提取；`compaction_plan.py` 负责切点规划与保留预算推导），`compaction.py` 只做薄集成；`_maybe_auto_compact_session` 改为"前缀复用 → 字符串摘要 → 确定性底座"三级 fail-open 链路，手动压缩仍保持严格失败。

**Tech Stack:** Python（main dev 3.10，代码保持 py3.8 typing）、pytest、FastAPI。

**Spec:** 本文件 + `docs/plans/2026-12-05_context-mgmt-p0-wiring.md`（P0 已完成）+ 对标调研记忆 `sage-context-mgmt-agent-projects-survey.md`。

## Global Constraints

- 后端命令一律用 `/home/fz/anaconda3/envs/sage-backend/bin/python`。
- py3.8 兼容：`Optional / List / Tuple / Dict` typing，无 PEP 585 注解、无 `datetime.UTC`。
- 架构棘轮：`backend/chat/compaction.py` baseline 934 行（当前 875）——新增逻辑优先放入新模块，若确需增长则按协议更新 `architecture-baseline.json` 中该文件条目。
- 自动压缩 fail-open：任何 LLM/前缀复用失败都必须降级到确定性底座并落盘，绝不阻塞聊天；手动压缩接口保持严格报错。
- 前缀复用仅当 `llm_config` 可用且输入估算 ≤ `SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS`（默认 60000）时启用；否则走字符串摘要。
- 中文 docstring；ruff 双引号；避免注释式中文散文（ERA001）。

---

## Task 1: 确定性压缩底座 + fail-open 降级（P1-1 / P1-3）

**Files:**
- Create: `backend/chat/compaction_floor.py`
- Modify: `backend/chat/compaction.py`（`build_summary_message` 附加 floor；`compact_with_fallback` 改用 floor 降级）
- Modify: `backend/api/chat_session_lifecycle.py`（自动压缩捕获失败 → floor 落盘）
- Test: `backend/tests/unit/chat/test_compaction_floor.py`（新建）

**Interfaces:**
- Produces: `build_compaction_floor(messages, *, user_budget_chars=1200, max_users=3, identifier_budget_chars=600, assistant_budget_chars=400) -> str`；`compact_floor_only(messages, keep_recent=DEFAULT_KEEP_RECENT, keep_recent_tokens=None) -> Tuple[List[MessageLike], int]`；`build_summary_message(..., include_floor: bool = True)`。

- [x] **Step 1: 写失败测试**

```python
"""确定性压缩底座（P1）：不依赖模型保留用户原话/标识符/最近回复。"""

from __future__ import annotations

from backend.chat.compaction_floor import build_compaction_floor


def _msgs():
    return [
        {"role": "user", "content": "修复 PR #3501 里的 spill://abc/def.txt 问题"},
        {"role": "assistant", "content": "稍等，我先读 backend/chat/spill.py"},
        {"role": "tool", "tool_call_id": "c1", "content": "FileNotFoundError: spill 缺失"},
        {"role": "user", "content": "改完后跑 pytest backend/tests/unit/chat"},
        {"role": "assistant", "content": "已修改完成"},
    ]


def test_floor_keeps_recent_user_messages_verbatim():
    floor = build_compaction_floor(_msgs())
    assert "改完后跑 pytest" in floor
    assert "修复 PR #3501" in floor


def test_floor_extracts_identifiers():
    floor = build_compaction_floor(_msgs())
    assert "#3501" in floor
    assert "spill://abc/def.txt" in floor
    assert "backend/chat/spill.py" in floor
    assert "FileNotFoundError" in floor


def test_floor_respects_budgets():
    messages = [
        {"role": "user", "content": "x" * 5000},
        {"role": "user", "content": "y" * 5000},
    ]
    floor = build_compaction_floor(messages, user_budget_chars=600)
    assert len(floor) <= 1500
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_floor.py -q`
Expected: FAIL（模块不存在）

- [x] **Step 3: 新建 `backend/chat/compaction_floor.py`**

```python
"""确定性压缩底座（P1）。

对标 openclaw ``compaction-floor.ts`` / hermes ``_build_static_fallback_summary``：
从被压缩段提取不依赖模型的关键信息 —— 最近用户消息原文、关键标识符
（spill locator / URL / 路径 / PR / SHA / 错误行）、最近 assistant 回复。
成功摘要后可作为附录提升保真；摘要失败时直接充当降级摘要正文。
"""

from __future__ import annotations

import re
from typing import List, Sequence

from backend.chat.compaction_support import (
    MessageLike,
    append_file_operations,
    msg_content,
    msg_role,
)

_FLOOR_OPEN = "<compaction-floor>"
_FLOOR_CLOSE = "</compaction-floor>"
_CONTINUATION_PREFIX = "[上下文已压缩]"

_IDENTIFIER_PATTERNS = (
    r"spill://[^\s)>\"']+",
    r"https?://[^\s)>\"']+",
    r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+",
    r"#[0-9]{2,6}\b",
    r"\b[0-9a-f]{7,40}\b",
    r"[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):[^\n]{0,120}",
)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _recent_user_lines(messages: Sequence[MessageLike], max_users: int, budget: int) -> List[str]:
    lines: List[str] = []
    used = 0
    for msg in reversed(messages):
        if msg_role(msg) != "user":
            continue
        content = msg_content(msg).strip()
        if not content or content.startswith(_CONTINUATION_PREFIX):
            continue
        line = "- " + _clip(content.replace("\n", " "), 400)
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
        if len(lines) >= max_users:
            break
    return list(reversed(lines))


def _identifier_lines(messages: Sequence[MessageLike], budget: int) -> List[str]:
    found: List[str] = []
    seen = set()
    for msg in messages:
        content = msg_content(msg)
        for pattern in _IDENTIFIER_PATTERNS:
            for match in re.findall(pattern, content):
                token = match.strip().rstrip(".,;:)")
                if not token or token in seen:
                    continue
                seen.add(token)
                found.append(token)
    lines: List[str] = []
    used = 0
    for token in found:
        line = "- " + token
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
    return lines


def _recent_assistant_lines(messages: Sequence[MessageLike], budget: int) -> List[str]:
    lines: List[str] = []
    used = 0
    for msg in reversed(messages):
        if msg_role(msg) != "assistant":
            continue
        content = msg_content(msg).strip()
        if not content or content.startswith(_CONTINUATION_PREFIX):
            continue
        line = "- " + _clip(content.replace("\n", " "), 200)
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
        if len(lines) >= 2:
            break
    return list(reversed(lines))


def build_compaction_floor(
    messages: Sequence[MessageLike],
    *,
    user_budget_chars: int = 1200,
    max_users: int = 3,
    identifier_budget_chars: int = 600,
    assistant_budget_chars: int = 400,
) -> str:
    """返回 ``<compaction-floor>`` 块；无内容时返回空串。"""
    sections: List[str] = []
    users = _recent_user_lines(messages, max_users, user_budget_chars)
    if users:
        sections.append("## 最近用户请求（逐字）\n" + "\n".join(users))
    identifiers = _identifier_lines(messages, identifier_budget_chars)
    if identifiers:
        sections.append("## 关键标识符\n" + "\n".join(identifiers))
    assistant = _recent_assistant_lines(messages, assistant_budget_chars)
    if assistant:
        sections.append("## 最近回复\n" + "\n".join(assistant))
    if not sections:
        return ""
    return _FLOOR_OPEN + "\n" + "\n".join(sections) + "\n" + _FLOOR_CLOSE


def floor_summary_content(messages: Sequence[MessageLike]) -> str:
    """降级摘要正文：续接前缀 + floor + 文件操作清单。"""
    body = "[上下文已压缩（摘要模型不可用，以下为确定性保留信息）]"
    floor = build_compaction_floor(messages)
    if floor:
        body = body + "\n\n" + floor
    return append_file_operations(body, messages)


__all__ = ["build_compaction_floor", "floor_summary_content"]
```

- [x] **Step 4: 修改 `compaction.py`**

1. import：`from backend.chat.compaction_floor import build_compaction_floor, floor_summary_content`。
2. `build_summary_message(digest, shadowed_messages, include_floor: bool = True)`：
   - 先构造 `summary_content`（原逻辑）并 `_validate_summary_smaller(summary_content, shadowed_messages)`；
   - `include_floor=True` 时 `floor = build_compaction_floor(shadowed_messages)`，`candidate = summary_content + "\n\n" + floor`；仅当 `_validate_summary_smaller(candidate, ...)` 通过时采用 candidate，否则保留原摘要（floor 是增强，不因它放弃压缩）。
3. 新增 `compact_floor_only(messages, keep_recent=DEFAULT_KEEP_RECENT, keep_recent_tokens=None)`：
   - `to_summarize, kept = split_for_compaction(messages, keep_recent, keep_recent_tokens)`；
   - 空则抛 `CompactionError("nothing to compact")`；
   - `content = floor_summary_content(to_summarize)`；`new_messages = [{"role": "assistant", "content": content}] + kept`；
   - `post_compaction_validate` 不健康则退回 `mechanical_compact(messages, retain_count=keep_recent)`。
4. `compact_with_fallback(..., keep_recent_tokens: Optional[int] = None)`：LLM 失败时改调 `compact_floor_only`（替代 `mechanical_compact`）。

- [x] **Step 5: 接线自动压缩 fail-open（`chat_session_lifecycle.py`）**

`_maybe_auto_compact_session` 的 `try` 内：

```python
        if spliced is not None:
            new_messages, removed_count, used_llm = spliced[0], spliced[1], True
        else:
            try:
                new_messages, removed_count = await compact_messages(
                    messages, llm_complete, focus_topic=focus_topic,
                    keep_recent_tokens=keep_recent_tokens,
                )
                used_llm = True
            except CompactionError as exc:
                logger.warning(
                    "[M8] session=%s LLM 摘要失败，降级确定性底座: %s",
                    _safe_log_field(session_id), exc,
                )
                new_messages, removed_count = compact_floor_only(
                    messages, keep_recent_tokens=keep_recent_tokens
                )
                used_llm = False
```

telemetry：`kind = SUMMARY if used_llm else MECHANICAL`，`layers = ("prepared_splice",)` / `("llm_compact",)` / `("floor_fallback",)`。手动压缩路由不变。

- [x] **Step 6: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_floor.py backend/tests/unit/chat/test_compaction.py -q`
Expected: PASS

- [x] **Step 7: 提交**

```bash
git add backend/chat/compaction_floor.py backend/chat/compaction.py backend/api/chat_session_lifecycle.py backend/tests/unit/chat/test_compaction_floor.py
git commit -m "feat(context): 确定性压缩底座 + 自动压缩 fail-open 降级"
```

---

## Task 2: Token 预算切点 + 锚点保护（P1-2）

**Files:**
- Create: `backend/chat/compaction_plan.py`
- Modify: `backend/chat/compaction.py`（`split_for_compaction` 新参数）
- Modify: `backend/chat/prepared_compaction.py`（透传 `keep_recent_tokens`）
- Test: `backend/tests/unit/chat/test_compaction_plan.py`（新建）

**Interfaces:**
- Produces: `plan_compaction_cut(messages, keep_recent, keep_recent_tokens=None) -> int`；`resolve_keep_recent_tokens(threshold=None) -> int`；`split_for_compaction(messages, keep_recent, keep_recent_tokens=None)`。

- [x] **Step 1: 写失败测试**

```python
"""切点规划（P1）：token 保留预算 + 最近 user/assistant 锚点。"""

from __future__ import annotations

from backend.chat.compaction_plan import plan_compaction_cut, resolve_keep_recent_tokens
from backend.chat.token_estimator import estimate_messages_tokens


def _conversation(rounds: int, size: int = 400):
    msgs = []
    for i in range(rounds):
        msgs.append({"role": "user", "content": f"u{i} " + "x" * size})
        msgs.append({"role": "assistant", "content": f"a{i} " + "y" * size})
    return msgs


def test_token_budget_keeps_recent_suffix():
    msgs = _conversation(10)
    cut = plan_compaction_cut(msgs, keep_recent=2, keep_recent_tokens=1200)
    kept_tokens = estimate_messages_tokens(msgs[cut:])
    assert kept_tokens <= 1600  # 单条消息粒度，允许一条溢出


def test_last_user_message_is_never_summarized():
    msgs = _conversation(10) + [{"role": "user", "content": "最新指令"}]
    cut = plan_compaction_cut(msgs, keep_recent=1, keep_recent_tokens=None)
    assert cut <= len(msgs) - 1
    assert any(m["content"] == "最新指令" for m in msgs[cut:])


def test_keep_recent_messages_floor_still_applies():
    msgs = _conversation(3)
    cut = plan_compaction_cut(msgs, keep_recent=4, keep_recent_tokens=10)
    assert len(msgs[cut:]) >= 4


def test_resolve_keep_recent_tokens_bounds():
    assert resolve_keep_recent_tokens(100_000) <= 20_000
    assert resolve_keep_recent_tokens(10_000) >= 2_000
    assert resolve_keep_recent_tokens(None) > 0
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_plan.py -q`
Expected: FAIL（模块不存在）

- [x] **Step 3: 新建 `backend/chat/compaction_plan.py`**

```python
"""压缩切点规划（P1）。

把"保留最近 N 条"升级为"保留最近 N 条 + token 预算 + 锚点"：
- token 预算：从尾部向前累计估算，找到保留区起点；
- 锚点：最近一条 user / assistant 消息永远留在保留段，避免摘要吃掉
  当前活跃指令；
- ``keep_recent`` 仍是消息条数地板（预算允许时至少保留这么多条）。
"""

from __future__ import annotations

import os
from typing import Optional, Sequence

from backend.chat.compaction_support import MessageLike, msg_role
from backend.chat.token_estimator import estimate_messages_tokens

DEFAULT_KEEP_RECENT_TOKENS = 12_000
MIN_KEEP_RECENT_TOKENS = 2_000
MAX_KEEP_RECENT_TOKENS = 20_000
ENV_KEEP_RECENT_TOKENS = "SAGE_COMPACT_KEEP_RECENT_TOKENS"


def resolve_keep_recent_tokens(threshold: Optional[int] = None) -> int:
    """保留预算：env > 阈值/5（夹在 [2k, 20k]）> 默认 12k。"""
    raw = os.environ.get(ENV_KEEP_RECENT_TOKENS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    if threshold and threshold > 0:
        return max(MIN_KEEP_RECENT_TOKENS, min(threshold // 5, MAX_KEEP_RECENT_TOKENS))
    return DEFAULT_KEEP_RECENT_TOKENS


def _tail_token_cut(messages: Sequence[MessageLike], keep_tokens: int) -> int:
    used = 0
    index = len(messages)
    for i in range(len(messages) - 1, -1, -1):
        used += estimate_messages_tokens([messages[i]])
        if used > keep_tokens:
            break
        index = i
    return index


def _last_role_index(messages: Sequence[MessageLike], role: str) -> Optional[int]:
    for i in range(len(messages) - 1, -1, -1):
        if msg_role(messages[i]) == role:
            return i
    return None


def plan_compaction_cut(
    messages: Sequence[MessageLike],
    keep_recent: int,
    keep_recent_tokens: Optional[int] = None,
) -> int:
    """返回期望切点下标（未做 tool-pairing 平衡），0 表示不压缩。"""
    total = len(messages)
    if total <= 0:
        return 0
    cut = total - max(0, int(keep_recent))
    if keep_recent_tokens and keep_recent_tokens > 0:
        cut = min(cut, _tail_token_cut(messages, int(keep_recent_tokens)))
    for role in ("user", "assistant"):
        anchor = _last_role_index(messages, role)
        if anchor is not None and cut > anchor:
            cut = anchor
    return max(0, min(cut, total))


__all__ = [
    "DEFAULT_KEEP_RECENT_TOKENS",
    "ENV_KEEP_RECENT_TOKENS",
    "plan_compaction_cut",
    "resolve_keep_recent_tokens",
]
```

注意：`test_last_user_message_is_never_summarized` 中 `keep_recent=1` 时 `cut = total-1`，最后一条 user 恰好在保留段；锚点保证 `cut <= last_user_index`。

- [x] **Step 4: 修改 `compaction.py`**

```python
from backend.chat.compaction_plan import plan_compaction_cut

def split_for_compaction(messages, keep_recent, keep_recent_tokens=None):
    total = len(messages)
    naive_cut = plan_compaction_cut(messages, keep_recent, keep_recent_tokens)
    cut = find_balanced_cut(list(messages), naive_cut) if naive_cut > 0 else 0
    if cut <= 0:
        cut = naive_cut
    return list(messages[:cut]), list(messages[cut:])
```

`compact_messages` / `compact_messages_with_prefix` / `compact_with_fallback` / `compact_floor_only` 增加 `keep_recent_tokens: Optional[int] = None` 并透传；切出空前缀时抛 `CompactionError("nothing to compact")`。

- [x] **Step 5: 透传 `prepared_compaction.py`**

`maybe_start_background_pass(..., keep_recent_tokens: Optional[int] = None)`：
`split_for_compaction(messages, keep_recent, keep_recent_tokens)`（预计算切点必须与真实压缩完全一致，否则指纹永不命中）。

- [x] **Step 6: 会话自动压缩传入保留预算**

`_maybe_auto_compact_session`：`keep_recent_tokens = resolve_keep_recent_tokens(threshold)`，传给 `prepared maybe_start_background_pass` 与真实压缩调用。

- [x] **Step 7: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_plan.py backend/tests/unit/chat/test_compaction.py backend/tests/unit/chat/test_compaction_v5.py backend/tests/unit/chat/test_compaction_m6.py -q`
Expected: PASS

- [x] **Step 8: 提交**

```bash
git add backend/chat/compaction_plan.py backend/chat/compaction.py backend/chat/prepared_compaction.py backend/api/chat_session_lifecycle.py backend/tests/unit/chat/test_compaction_plan.py
git commit -m "feat(context): 压缩切点升级为 token 预算 + user/assistant 锚点保护"
```

---

## Task 3: 会话自动压缩前缀复用（P1-4）

**Files:**
- Modify: `backend/chat/compaction.py`（`resolve_prefix_compact_max_input_tokens`）
- Modify: `backend/api/chat_session_lifecycle.py`（三级 fail-open：prefix → string → floor）
- Test: `backend/tests/unit/chat/test_auto_compaction_prefix.py`（新建）

**Interfaces:**
- Produces: `resolve_prefix_compact_max_input_tokens() -> int`；`_compact_session_messages(messages, llm_complete, prefix_client, keep_recent_tokens, focus_topic) -> Tuple[List[Any], int, str]`（第三项为 `"prefix" | "string" | "floor"`）。

- [x] **Step 1: 写失败测试**

```python
"""自动压缩前缀复用与三级降级（P1）。"""

from __future__ import annotations

import pytest

from backend.api.chat_session_lifecycle import _compact_session_messages
from backend.chat.compaction import CompactionError
from backend.core.legacy.llm_client import LLMResponse


def _messages(n=14):
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i} " + "x" * 200}
        for i in range(n)
    ]


class _OkClient:
    async def chat(self, messages):  # noqa: A002 — 与 LLMClient 接口一致
        return LLMResponse(content="## 目标\nok\n## 决策\n无\n## 关键事实\n无\n## 待办事项\n无")


class _BadClient:
    async def chat(self, messages):
        raise CompactionError("prefix boom")


@pytest.mark.asyncio()
async def test_prefix_path_used_when_client_available():
    msgs = _messages()
    out, removed, mode = await _compact_session_messages(
        msgs, llm_complete=None, prefix_client=_OkClient(),
        keep_recent_tokens=2000, focus_topic=None,
    )
    assert mode == "prefix"
    assert removed > 0
    assert out[0]["role"] == "assistant"


@pytest.mark.asyncio()
async def test_prefix_failure_falls_back_to_string_path():
    async def _complete(prompt: str) -> str:
        return "## 目标\nok\n## 决策\n无\n## 关键事实\n无\n## 待办事项\n无"

    out, removed, mode = await _compact_session_messages(
        _messages(), llm_complete=_complete, prefix_client=_BadClient(),
        keep_recent_tokens=2000, focus_topic=None,
    )
    assert mode == "string"
    assert removed > 0


@pytest.mark.asyncio()
async def test_all_llm_paths_failure_falls_back_to_floor():
    async def _boom(prompt: str) -> str:
        raise CompactionError("llm boom")

    out, removed, mode = await _compact_session_messages(
        _messages(), llm_complete=_boom, prefix_client=None,
        keep_recent_tokens=2000, focus_topic=None,
    )
    assert mode == "floor"
    assert "<compaction-floor>" in out[0]["content"]
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_auto_compaction_prefix.py -q`
Expected: FAIL（`_compact_session_messages` 不存在）

- [x] **Step 3: 在 `compaction.py` 增加上限解析**

```python
DEFAULT_PREFIX_COMPACT_MAX_INPUT_TOKENS = 60_000
ENV_PREFIX_COMPACT_MAX_INPUT_TOKENS = "SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS"

def resolve_prefix_compact_max_input_tokens() -> int:
    raw = os.environ.get(ENV_PREFIX_COMPACT_MAX_INPUT_TOKENS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_PREFIX_COMPACT_MAX_INPUT_TOKENS
```

- [x] **Step 4: 在 `chat_session_lifecycle.py` 增加三级链路**

```python
async def _compact_session_messages(
    messages: List[DbMessage],
    llm_complete: Optional[Callable[[str], Awaitable[str]]],
    prefix_client: Any,
    keep_recent_tokens: int,
    focus_topic: Optional[str],
) -> Tuple[List[Any], int, str]:
    """prefix 复用 → 字符串摘要 → 确定性底座，永不抛错。"""
    if (
        prefix_client is not None
        and estimate_messages_tokens(messages)
        <= resolve_prefix_compact_max_input_tokens()
    ):
        try:
            result, removed = await compact_messages_with_prefix(
                messages, prefix_client,
                keep_recent_tokens=keep_recent_tokens, focus_topic=focus_topic,
            )
            return result, removed, "prefix"
        except CompactionError as exc:
            logger.warning("[M8] 前缀复用压缩失败，回退字符串摘要: %s", exc)
    if llm_complete is not None:
        try:
            result, removed = await compact_messages(
                messages, llm_complete,
                keep_recent_tokens=keep_recent_tokens, focus_topic=focus_topic,
            )
            return result, removed, "string"
        except CompactionError as exc:
            logger.warning("[M8] LLM 摘要失败，降级确定性底座: %s", exc)
    result, removed = compact_floor_only(
        messages, keep_recent_tokens=keep_recent_tokens
    )
    return result, removed, "floor"
```

`_maybe_auto_compact_session` 中：
- `compaction_client`（llm_config 分支）保留引用作为 `prefix_client`；无 llm_config 时为 None。
- 未命中 prepared 时调用 `_compact_session_messages(...)`，按 mode 记录 `layers` 与 `kind`（`prefix/string → SUMMARY`，`floor → MECHANICAL`）。
- 移除外层的"失败即 raise"路径（手动压缩路由不受影响）。

- [x] **Step 5: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_auto_compaction_prefix.py backend/tests/api/test_session_compact_api.py backend/tests/unit/chat/test_compaction_m6.py -q`
Expected: PASS

- [x] **Step 6: 提交**

```bash
git add backend/chat/compaction.py backend/api/chat_session_lifecycle.py backend/tests/unit/chat/test_auto_compaction_prefix.py
git commit -m "feat(context): 会话自动压缩接入前缀复用与三级 fail-open"
```

---

## Task 4: 回归验证与收尾

- [x] **Step 1: 全量相关测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/chat/ backend/tests/unit/test_context_pipeline.py \
  backend/tests/unit/test_token_meter.py backend/tests/unit/test_agent_run_loop.py \
  backend/tests/api/test_session_compact_api.py backend/tests/unit/test_agent_post_tool_observe.py \
  -q
```

- [x] **Step 2: 架构棘轮 + ruff**

```bash
cd /home/fz/project/sage/.worktrees/fix-context-mgmt-p1
node scripts/architecture-check.mjs
/home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check \
  backend/chat/compaction_floor.py backend/chat/compaction_plan.py \
  backend/chat/compaction.py backend/chat/prepared_compaction.py \
  backend/api/chat_session_lifecycle.py \
  backend/tests/unit/chat/test_compaction_floor.py \
  backend/tests/unit/chat/test_compaction_plan.py \
  backend/tests/unit/chat/test_auto_compaction_prefix.py
```

- [x] **Step 3: 勾选计划并提交**

```bash
git add docs/plans/2026-12-05_context-mgmt-p1-hardening.md
git commit -m "docs(plans): 记录上下文管理 P1 加固实施进度"
```

---

## 范围说明（P1-5 后置）

预算口径收敛（把 run_loop / 历史截断 / 记忆 / 压缩阈值统一为单一 `ContextBudget`）需要跨模块行为审计，单独开 PR 做，不在本轮强行重构。

## 风险评估与依赖

| 风险 | 缓解 |
|---|---|
| floor 附录让摘要变大触发 P1-3 校验 | floor 仅在校验通过时附加；校验失败保留原摘要 |
| token 预算与 prepared 预计算切点不一致 | 两者共用 `plan_compaction_cut`，参数同步透传 |
| prefix 复用请求自身超窗 | 输入估算超过 env 上限时退回字符串采样路径 |
| 自动压缩失败阻塞对话 | 三级链路最后一级为确定性底座（零 LLM），永不抛错 |
| 手动压缩行为变化 | 手动路由保持严格报错，不接入 fail-open |
