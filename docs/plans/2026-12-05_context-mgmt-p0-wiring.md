# 上下文管理 P0 接线与缺陷修复 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 sage 上下文管理中"已实现但未接线/有缺陷"的 5 个 P0 问题，让 provider usage 锚定、Spill 落盘、压缩熔断恢复、tail 降级轮次、摘要工具上下文在运行时真正生效。

**Architecture:** 最小侵入接线。熔断器抽取到独立模块并加"冷却半开"；tail demotion 改为按"距最新轮次"计算年龄；新增 `UsageAnchor` 用 provider 实报 `prompt_tokens` 锚定完整请求 token 数；新增 `tool_result_cap` 模块在截断前写 Spill；摘要 transcript 增加 `tool_calls` 与工具结果并按条封顶。

**Tech Stack:** Python（主分支 dev 为 3.10，代码保持 py3.8 兼容 typing）、pytest、FastAPI。

**Spec:** 本文件 + 记忆 `sage-context-mgmt-agent-projects-survey.md`（2026-12-04 对标调研）。

## Global Constraints

- 所有后端命令必须用 `/home/fz/anaconda3/envs/sage-backend/bin/python`，禁止系统 python。
- py3.8 兼容：typing 用 `Optional / List / Tuple / Dict`，不用 `X | None`、PEP 585 泛型注解（win7 cherry-pick 前置要求）。
- 架构棘轮：`backend/chat/compaction.py` 当前 781 行，非 baseline 文件上限 800 行 → 熔断器必须抽走让其不越线；`backend/core/legacy/agent.py` baseline 4456 行（当前 4455），改后若增长必须同步更新 `architecture-baseline.json`。
- 公开导入路径不变：`backend.chat.compaction.circuit_breaker` / `CompactionCircuitBreaker` 继续可用（compaction.py 重导出）。
- 生产路径 fail-open：Spill 写失败降级为纯截断；压缩失败不得阻塞对话。
- 中文 docstring；ruff 双引号；避免注释式中文散文（ERA001）。

---

## Task 1: 熔断器冷却半开（P0-3）

**Files:**
- Create: `backend/chat/compaction_breaker.py`
- Modify: `backend/chat/compaction.py:124-171`（删除类与单例，改为导入重导出）
- Test: `backend/tests/unit/chat/test_compaction_v4.py`（追加用例）

**Interfaces:**
- Produces: `CompactionCircuitBreaker(cooldown_seconds: float = 300.0)`，方法 `record_failure(now: Optional[float] = None) -> None`、`record_success() -> None`、`is_open(now: Optional[float] = None) -> bool`、属性 `failure_count: int`、`reset() -> None`；模块级单例 `circuit_breaker`。

- [x] **Step 1: 写失败测试**（追加到 `test_compaction_v4.py`）

```python
def test_circuit_breaker_half_open_after_cooldown():
    breaker = CompactionCircuitBreaker(cooldown_seconds=60.0)
    for _ in range(3):
        breaker.record_failure(now=100.0)
    assert breaker.is_open(now=130.0) is True
    # 冷却期满：半开放行一次，计数器清零
    assert breaker.is_open(now=161.0) is False
    assert breaker.failure_count == 0
    breaker.record_failure(now=200.0)
    assert breaker.is_open(now=200.0) is False
    assert breaker.failure_count == 1


def test_circuit_breaker_success_clears_open_state():
    breaker = CompactionCircuitBreaker(cooldown_seconds=60.0)
    for _ in range(3):
        breaker.record_failure(now=10.0)
    assert breaker.is_open(now=20.0) is True
    breaker.record_success()
    assert breaker.is_open(now=20.0) is False
    assert breaker.failure_count == 0
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_v4.py -k half_open -q`
Expected: FAIL（`record_failure` 不接受 `now` / `cooldown_seconds` 不存在）

- [x] **Step 3: 新建 `backend/chat/compaction_breaker.py`**

```python
"""压缩熔断器（H3，P0 冷却半开修复）。

借鉴 ZCode compact/policy.ts MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES = 3。
连续 N 次 LLM 压缩失败后熔断、跳过 LLM 调用；冷却窗口结束后半开放行
一次探测，避免进程内永久熔断（修复前一旦打开直到重启都无法恢复）。
"""

from __future__ import annotations

import time
from typing import Optional


class CompactionCircuitBreaker:
    """连续失败计数器，达到上限后熔断，冷却期满后半开放行一次。"""

    MAX_FAILURES: int = 3
    DEFAULT_COOLDOWN_SECONDS: float = 300.0

    def __init__(self, cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS) -> None:
        self.cooldown_seconds = cooldown_seconds
        self._consecutive_failures: int = 0
        self._opened_at: Optional[float] = None

    def record_failure(self, now: Optional[float] = None) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.MAX_FAILURES and self._opened_at is None:
            self._opened_at = time.monotonic() if now is None else now

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None

    def is_open(self, now: Optional[float] = None) -> bool:
        """True 表示熔断中（应跳过 LLM）。冷却期满返回 False 并半开。"""
        if self._consecutive_failures < self.MAX_FAILURES:
            return False
        current = time.monotonic() if now is None else now
        opened_at = self._opened_at if self._opened_at is not None else current
        if current - opened_at < self.cooldown_seconds:
            return True
        # 冷却期满：放行一次探测；若再失败需重新累计 MAX_FAILURES 次
        self._consecutive_failures = 0
        self._opened_at = None
        return False

    @property
    def failure_count(self) -> int:
        return self._consecutive_failures

    def reset(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None


#: 模块级单例（per-process）。所有压缩调用共享同一熔断状态。
circuit_breaker = CompactionCircuitBreaker()


__all__ = ["CompactionCircuitBreaker", "circuit_breaker"]
```

- [x] **Step 4: 修改 `backend/chat/compaction.py`**

删除第 124-171 行的类定义与单例，在模块 import 区加入：

```python
from backend.chat.compaction_breaker import CompactionCircuitBreaker, circuit_breaker
```

`__all__` 保持不变（导入的名字仍可导出）。确认 `compaction.py` 行数 ≤ 800。

- [x] **Step 5: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_v4.py backend/tests/unit/chat/test_compaction.py -q`
Expected: PASS

- [x] **Step 6: 提交**

```bash
git add backend/chat/compaction_breaker.py backend/chat/compaction.py backend/tests/unit/chat/test_compaction_v4.py
git commit -m "fix(context): 压缩熔断器加冷却半开，修复进程内永久熔断"
```

---

## Task 2: Tail demotion 轮次语义修复（P0-4）

**Files:**
- Modify: `backend/chat/tail_demotion.py:125-180`
- Modify: `backend/chat/context_pipeline.py:294-313`
- Test: `backend/tests/unit/chat/test_tail_demotion.py`（新建）

**Interfaces:**
- Produces: `demote_stale_tail_tools(messages, tail_start, config=None) -> Tuple[List[MessageLike], int]`（删除 `current_round` 参数；年龄 = 距最新 assistant 的轮数）。

- [x] **Step 1: 写失败测试**（新建文件）

```python
"""Tail demotion 轮次语义（P0-4）：年龄 = 距最新 assistant 的轮数。"""

from __future__ import annotations

from backend.chat.tail_demotion import demote_stale_tail_tools


def _round_messages(rounds: int):
    msgs = [{"role": "user", "content": "start"}]
    for r in range(rounds):
        msgs.append(
            {
                "role": "assistant",
                "content": f"assistant {r}",
                "tool_calls": [
                    {
                        "id": f"call_{r}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            }
        )
        msgs.append(
            {
                "role": "tool",
                "tool_call_id": f"call_{r}",
                "content": f"tool output {r} " + "x" * 500,
            }
        )
    return msgs


def test_recent_tool_results_are_not_demoted():
    msgs = _round_messages(4)
    out, saved = demote_stale_tail_tools(msgs, tail_start=0)
    assert saved == 0
    assert out == msgs


def test_only_tools_older_than_threshold_are_demoted():
    msgs = _round_messages(10)
    out, saved = demote_stale_tail_tools(msgs, tail_start=0)
    assert saved > 0
    tools = [m for m in out if m.get("role") == "tool"]
    # 10 轮中最近 6 轮保留原文，前 4 轮被折叠
    assert sum("输出已折叠" in m["content"] for m in tools) == 4
    assert "x" * 500 in tools[-1]["content"]
    # assistant tool_calls 不动（保持 tool pairing）
    assistants = [m for m in out if m.get("role") == "assistant"]
    assert all(m.get("tool_calls") for m in assistants)
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_tail_demotion.py -q`
Expected: FAIL（调用签名不匹配 / 年龄计算错误导致近期结果也被折叠）

- [x] **Step 3: 修改 `tail_demotion.py`**

```python
def demote_stale_tail_tools(
    messages: Sequence[MessageLike],
    tail_start: int,
    config: Optional[DemotionConfig] = None,
) -> Tuple[List[MessageLike], int]:
```

函数体内年龄计算改为：

```python
        msg_round = rounds[i]
        age = msg_round
        if age <= config.stale_rounds_threshold:
            continue
```

同步更新 docstring（删除 `current_round` 参数说明，写明"年龄 = 距最新 assistant 的轮数，0 = 最新一轮"）。

- [x] **Step 4: 修改 `context_pipeline.py` 的 `_layer_tail_demotion`**

```python
        tail_start = max(0, len(messages) - self.keep_recent)

        before_tokens = estimate_messages_tokens(messages)
        demoted, _saved = demote_stale_tail_tools(messages, tail_start)
```

- [x] **Step 5: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_tail_demotion.py -q`
Expected: PASS

- [x] **Step 6: 提交**

```bash
git add backend/chat/tail_demotion.py backend/chat/context_pipeline.py backend/tests/unit/chat/test_tail_demotion.py
git commit -m "fix(context): 修正 tail demotion 轮次语义，避免近期工具结果被误降级"
```

---

## Task 3: Provider usage 锚定接线（P0-1）

**Files:**
- Modify: `backend/chat/token_meter.py:1-161`（新增 `UsageAnchor`）
- Modify: `backend/core/legacy/agent.py`（`_compact_if_over_budget` 签名与 gate；run_loop 捕获 usage）
- Test: `backend/tests/unit/chat/test_usage_anchor.py`（新建）
- Modify: `architecture-baseline.json`（若 agent.py 增长）

**Interfaces:**
- Produces: `UsageAnchor.capture(messages, provider_usage) -> None`；`UsageAnchor.total_request_tokens(messages) -> Optional[int]`；`UsageAnchor.reset() -> None`。

- [x] **Step 1: 写失败测试**（新建文件）

```python
"""UsageAnchor：以 provider 实报 prompt_tokens 锚定完整请求 token 数。"""

from __future__ import annotations

from backend.chat.token_estimator import estimate_messages_tokens
from backend.chat.token_meter import UsageAnchor


def test_anchor_returns_provider_tokens_for_same_messages():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200})
    assert anchor.total_request_tokens(msgs) == 1200


def test_anchor_adds_tail_estimate():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200})
    extended = msgs + [{"role": "assistant", "content": "x" * 350}]
    expected = 1200 + estimate_messages_tokens(extended[1:])
    assert anchor.total_request_tokens(extended) == expected


def test_anchor_returns_none_when_prefix_rewritten():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200})
    rewritten = [{"role": "user", "content": "compacted summary"}]
    assert anchor.total_request_tokens(rewritten) is None


def test_anchor_ignores_invalid_usage():
    anchor = UsageAnchor()
    anchor.capture([{"role": "user", "content": "hi"}], {"prompt_tokens": 0})
    assert anchor.total_request_tokens([{"role": "user", "content": "hi"}]) is None
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_usage_anchor.py -q`
Expected: FAIL（`ImportError: UsageAnchor`）

- [x] **Step 3: 在 `token_meter.py` 实现**

在 import 区补 `import hashlib`，并从 `backend.chat.compaction_support` 导入 `msg_content, msg_field, msg_role`。新增：

```python
def _message_fingerprint(message: Any) -> str:
    """消息内容指纹（role + content + tool_call_id），用于锚点前缀校验。"""
    digest = hashlib.sha256()
    digest.update(str(msg_role(message)).encode("utf-8"))
    digest.update(b"\x00")
    digest.update(str(msg_content(message)).encode("utf-8"))
    digest.update(b"\x00")
    digest.update(str(msg_field(message, "tool_call_id") or "").encode("utf-8"))
    return digest.hexdigest()


class UsageAnchor:
    """P0: provider usage 锚点。

    记录上次成功请求的 ``prompt_tokens`` 与请求末条消息的指纹。下次估算
    时若该消息仍在当前列表中（前缀未被压缩改写），则以 provider 实报的
    完整请求 token 为基准，只对之后新增的消息做估算。
    """

    def __init__(self) -> None:
        self._prompt_tokens: Optional[int] = None
        self._fingerprint: Optional[str] = None
        self._valid = False

    def capture(
        self,
        messages: List[Dict[str, Any]],
        provider_usage: Optional[Dict[str, Any]],
    ) -> None:
        if not provider_usage or not messages:
            return
        prompt_tokens = provider_usage.get("prompt_tokens")
        if not isinstance(prompt_tokens, int) or prompt_tokens <= 0:
            return
        self._prompt_tokens = prompt_tokens
        self._fingerprint = _message_fingerprint(messages[-1])
        self._valid = True

    def total_request_tokens(
        self, messages: List[Dict[str, Any]]
    ) -> Optional[int]:
        if not self._valid or self._prompt_tokens is None or not messages:
            return None
        anchor_index: Optional[int] = None
        for index in range(len(messages) - 1, -1, -1):
            if _message_fingerprint(messages[index]) == self._fingerprint:
                anchor_index = index
                break
        if anchor_index is None:
            return None
        return self._prompt_tokens + estimate_messages_tokens(
            messages[anchor_index + 1 :]
        )

    def reset(self) -> None:
        self._prompt_tokens = None
        self._fingerprint = None
        self._valid = False
```

`__all__` 追加 `"UsageAnchor"`。

- [x] **Step 4: 接线 `agent.py`**

1. import 区加入 `from backend.chat.token_meter import UsageAnchor`，并把 `BUFFER_TOKENS` 加入既有 `context_first_aid` 导入块。
2. `_compact_if_over_budget` 签名加 `usage_anchor: Optional[UsageAnchor] = None`，函数体改为：

```python
        budget = run_ctx_budget_tokens(
            context_window=getattr(self.llm_config, "context_window", None),
            max_output_tokens=getattr(self.llm_config, "max_tokens", None),
        )
        if budget <= 0:
            return 0

        estimated_now = estimate_messages_tokens(messages)
        anchored = (
            usage_anchor.total_request_tokens(messages)
            if usage_anchor is not None
            else None
        )
        # 锚点是完整请求口径（含 system/tools）；预算在无锚点时已扣除
        # BUFFER_TOKENS 缓冲，有锚点时加回来，避免重复扣减。
        before = anchored if anchored is not None else estimated_now
        gate_budget = budget + (BUFFER_TOKENS if anchored is not None else 0)
        if before <= gate_budget:
            return 0
```

3. pipeline 构造改为 `budget_tokens=gate_budget`；`prepare` 调用改为：

```python
        messages[:], report = pipeline.prepare(
            messages,
            preserve_structure=True,
            provider_usage=({"prompt_tokens": before} if anchored is not None else None),
        )
```

4. `if after > budget` 改为 `if after > gate_budget`。
5. run_loop：for 循环前加 `_usage_anchor = UsageAnchor()`；调用改为 `self._compact_if_over_budget(messages, i, _compact_failures, _usage_anchor)`；成功响应 `break` 之后加：

```python
                if response is not None:
                    _usage_anchor.capture(messages, response.usage)
```

- [x] **Step 5: 运行测试 + 棘轮**

Run:
```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_usage_anchor.py backend/tests/unit/chat/test_token_meter_v4.py -q
cd /home/fz/project/sage/.worktrees/fix-context-mgmt-p0-wiring && node scripts/architecture-check.mjs
```
若 agent.py 超 baseline，更新 `architecture-baseline.json` 中 `"backend/core/legacy/agent.py"` 为新行数。

- [x] **Step 6: 提交**

```bash
git add backend/chat/token_meter.py backend/core/legacy/agent.py backend/tests/unit/chat/test_usage_anchor.py architecture-baseline.json
git commit -m "feat(context): provider usage 锚定接入 run_loop 压缩门控"
```

---

## Task 4: 工具结果 Spill 接线（P0-2）

**Files:**
- Create: `backend/chat/tool_result_cap.py`
- Modify: `backend/core/legacy/agent.py`（cap 闭包与 4 个调用点）
- Test: `backend/tests/unit/chat/test_tool_result_cap.py`（新建）

**Interfaces:**
- Produces: `cap_tool_result_for_context(content, *, tool_cap_chars, remaining_budget, session_id, tool_name="", spill_store=None) -> Tuple[str, int]`，返回 `(进上下文的文本, 新 remaining_budget)`。

- [x] **Step 1: 写失败测试**（新建文件）

```python
"""工具结果封顶 + Spill 落盘（P0-2）。"""

from __future__ import annotations

from backend.chat.spill import SpillStore
from backend.chat.tool_result_cap import cap_tool_result_for_context


def _cap(content, tmp_path, remaining=512000, cap=102400):
    store = SpillStore(base_dir=tmp_path)
    return cap_tool_result_for_context(
        content,
        tool_cap_chars=cap,
        remaining_budget=remaining,
        session_id="s1",
        tool_name="read_file",
        spill_store=store,
    )


def test_small_result_passes_through(tmp_path):
    text, remaining = _cap("hello", tmp_path)
    assert text == "hello"
    assert remaining == 512000 - 5


def test_oversized_result_is_spilled_before_truncation(tmp_path):
    content = "HEAD" + "x" * 5000
    text, remaining = _cap(content, tmp_path, cap=1000)
    assert text.startswith("HEAD")
    assert "[已截断" in text
    assert "spill://" in text
    locator = text.split("spill://", 1)[1].split("]")[0]
    page = SpillStore(base_dir=tmp_path).load("spill://" + locator, limit=5000)
    assert page.content == content
    assert remaining == 512000 - 1000


def test_spill_failure_falls_back_to_plain_truncation(tmp_path, monkeypatch):
    store = SpillStore(base_dir=tmp_path)

    def _boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", _boom)
    text, _ = cap_tool_result_for_context(
        "x" * 5000,
        tool_cap_chars=1000,
        remaining_budget=512000,
        session_id="s1",
        spill_store=store,
    )
    assert "[已截断" in text
    assert "spill://" not in text


def test_exhausted_budget_notice_keeps_spill_locator(tmp_path):
    text, remaining = _cap("x" * 5000, tmp_path, remaining=0, cap=1000)
    assert "本次未注入上下文" in text
    assert "spill://" in text
    assert remaining == 0
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_tool_result_cap.py -q`
Expected: FAIL（模块不存在）

- [x] **Step 3: 新建 `backend/chat/tool_result_cap.py`**

```python
"""工具结果上下文封顶 + Spill 落盘（P0-2 接线）。

截断前先把完整内容写入 Spill 文件，模型侧收到"头段 + 截断说明 +
spill locator"，需要时用 ``read_spill`` 分页读回。写盘失败降级为
纯截断（不伪造 locator）。
"""

from __future__ import annotations

import logging
from typing import Optional, Tuple

from backend.chat.spill import SpillRef, SpillStore

logger = logging.getLogger(__name__)


def cap_tool_result_for_context(
    content: str,
    *,
    tool_cap_chars: int,
    remaining_budget: int,
    session_id: str,
    tool_name: str = "",
    spill_store: Optional[SpillStore] = None,
) -> Tuple[str, int]:
    """返回 ``(进上下文的文本, 更新后的 run 级剩余预算)``。"""
    if len(content) <= tool_cap_chars and len(content) <= remaining_budget:
        return content, remaining_budget - len(content)

    allowed = min(tool_cap_chars, remaining_budget)
    spill_ref: Optional[SpillRef] = None
    if allowed < len(content) and spill_store is not None:
        try:
            spill_ref = spill_store.save(session_id, content, suggested_name=tool_name)
        except OSError as exc:
            logger.warning("工具结果 spill 写入失败（降级为纯截断）: %s", exc)

    if allowed <= 0:
        notice = (
            f"[已截断] 工具结果超出 run 内上下文预算, "
            f"原始长度 {len(content)} 字符, 本次未注入上下文。"
        )
        if spill_ref is not None:
            notice += spill_ref.to_notice()
        return notice, remaining_budget

    text = (
        content[:allowed]
        + f"\n[已截断: 原始长度 {len(content)} 字符, 保留前 {allowed} 字符, "
        f"如需其余部分请用更精确的查询/offset 重试]"
    )
    if spill_ref is not None:
        text += spill_ref.to_notice()
    return text, remaining_budget - allowed


__all__ = ["cap_tool_result_for_context"]
```

- [x] **Step 4: 接线 `agent.py`**

1. import 区加入 `from backend.chat.spill import SpillStore` 与 `from backend.chat.tool_result_cap import cap_tool_result_for_context`。
2. cap 闭包替换为：

```python
        spill_store = SpillStore()

        def cap_result_for_context(content: str, tool_name: str = "") -> str:
            """按单结果上限 + run 级累计预算截断，截断前先写 Spill。"""
            nonlocal remaining_budget
            self._pending_tool_image_feedback = _tool_image_payload_from_content(content)
            text, remaining_budget = cap_tool_result_for_context(
                content,
                tool_cap_chars=tool_cap_chars,
                remaining_budget=remaining_budget,
                session_id=session_id or "unassigned",
                tool_name=tool_name,
                spill_store=spill_store,
            )
            return text
```

3. 调用点补工具名：`cap_result_for_context(content_p, tc_p.name)`、`cap_result_for_context(content_a, tc_a.name)`、`_post_tool_observe` 内 `cap_fn(result_content, tc.name)`。

- [x] **Step 5: 运行测试 + 棘轮**

Run:
```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_tool_result_cap.py -q
node scripts/architecture-check.mjs
```
按需更新 baseline。

- [x] **Step 6: 提交**

```bash
git add backend/chat/tool_result_cap.py backend/core/legacy/agent.py backend/tests/unit/chat/test_tool_result_cap.py architecture-baseline.json
git commit -m "feat(context): 工具结果截断前落盘 Spill，支持 read_spill 回读"
```

---

## Task 5: 摘要输入包含工具往返（P0-5）

**Files:**
- Modify: `backend/chat/compaction_support.py`（新增 transcript 渲染与类型化消息转换）
- Modify: `backend/chat/compaction.py`（`build_compaction_prompt` 与 `compact_messages_with_prefix` 使用新 helper）
- Test: `backend/tests/unit/chat/test_compaction_tool_context.py`（新建）

**Interfaces:**
- Produces: `render_summary_transcript(messages) -> str`；`summary_messages_for_compaction(messages) -> List[Dict[str, Any]]`；常量 `SUMMARY_MESSAGE_CAP_CHARS=800`、`SUMMARY_TOOL_ARGS_CAP_CHARS=300`、`SUMMARY_TOOL_RESULT_CAP_CHARS=400`。

- [x] **Step 1: 写失败测试**（新建文件）

```python
"""摘要 transcript 包含工具往返（P0-5）。"""

from __future__ import annotations

from backend.chat.compaction import build_compaction_prompt
from backend.chat.compaction_support import summary_messages_for_compaction


def _tool_messages():
    return [
        {"role": "user", "content": "read the file"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path": "src/app.py"}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "def main():\n    pass"},
    ]


def test_prompt_includes_tool_call_and_result_context():
    prompt = build_compaction_prompt(_tool_messages())
    assert "[tool_call:read_file]" in prompt
    assert "src/app.py" in prompt
    assert "[tool]: def main" in prompt


def test_prompt_caps_long_tool_results():
    messages = [{"role": "tool", "tool_call_id": "c1", "content": "A" * 5000}]
    prompt = build_compaction_prompt(messages)
    assert "A" * 5000 not in prompt
    assert "truncated" in prompt


def test_prefix_summary_messages_preserve_tool_pairing():
    rendered = summary_messages_for_compaction(_tool_messages())
    assert rendered[1]["tool_calls"][0]["id"] == "c1"
    assert rendered[2]["tool_call_id"] == "c1"
    assert rendered[2]["role"] == "tool"
```

- [x] **Step 2: 运行确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_tool_context.py -q`
Expected: FAIL（prompt 中没有 `[tool_call:` / `ImportError`）

- [x] **Step 3: 在 `compaction_support.py` 新增**

```python
SUMMARY_MESSAGE_CAP_CHARS = 800
SUMMARY_MESSAGE_HEAD_CHARS = 500
SUMMARY_MESSAGE_TAIL_CHARS = 200
SUMMARY_TOOL_ARGS_CAP_CHARS = 300
SUMMARY_TOOL_RESULT_CAP_CHARS = 400


def _truncate_summary_text(text: str, cap: int, head: int, tail: int) -> str:
    if len(text) <= cap:
        return text
    return text[:head] + "\n...[truncated]...\n" + (text[-tail:] if tail else "")


def render_summary_transcript(messages: Sequence[MessageLike]) -> str:
    """渲染摘要用 transcript：包含 assistant tool_calls 与 tool 结果（封顶）。"""
    lines: List[str] = []
    for msg in messages:
        role = msg_role(msg)
        content = _truncate_summary_text(
            msg_content(msg),
            SUMMARY_MESSAGE_CAP_CHARS,
            SUMMARY_MESSAGE_HEAD_CHARS,
            SUMMARY_MESSAGE_TAIL_CHARS,
        )
        if role == "assistant":
            for call in msg_field(msg, "tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function")
                if not isinstance(function, dict):
                    continue
                name = str(function.get("name") or "tool")
                args = str(function.get("arguments") or "")
                if len(args) > SUMMARY_TOOL_ARGS_CAP_CHARS:
                    args = args[:SUMMARY_TOOL_ARGS_CAP_CHARS] + "..."
                lines.append(f"[tool_call:{name}]: {args}")
        elif role == "tool" and len(content) > SUMMARY_TOOL_RESULT_CAP_CHARS:
            content = content[:SUMMARY_TOOL_RESULT_CAP_CHARS] + "...[truncated]"
        lines.append(f"[{role}]: {content}")
    return "\n".join(lines)


def summary_messages_for_compaction(
    messages: Sequence[MessageLike],
) -> List[Dict[str, Any]]:
    """把消息转成带 tool_calls / tool_call_id 的摘要请求消息。"""
    rendered: List[Dict[str, Any]] = []
    for msg in messages:
        item: Dict[str, Any] = {"role": msg_role(msg), "content": msg_content(msg)}
        tool_calls = msg_field(msg, "tool_calls")
        if tool_calls:
            item["tool_calls"] = tool_calls
        tool_call_id = msg_field(msg, "tool_call_id")
        if tool_call_id:
            item["tool_call_id"] = tool_call_id
        rendered.append(item)
    return rendered
```

`__all__` 追加新名字（`render_summary_transcript`、`summary_messages_for_compaction` 及三个常量）。

- [x] **Step 4: 修改 `compaction.py`**

`build_compaction_prompt` 中删除逐条渲染循环，改为：

```python
    transcript = render_summary_transcript(messages)
```

`compact_messages_with_prefix` 中把 `summary_messages` 构造改为：

```python
    summary_messages = summary_messages_for_compaction(to_summarize) + [instruction_msg]
```

从 `backend.chat.compaction_support` 导入这两个 helper。

- [x] **Step 5: 运行测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/chat/test_compaction_tool_context.py backend/tests/unit/chat/test_compaction.py backend/tests/unit/chat/test_compaction_v5.py backend/tests/unit/chat/test_compaction_m6.py backend/tests/unit/chat/test_compaction_p1_validation.py -q`
Expected: PASS

- [x] **Step 6: 提交**

```bash
git add backend/chat/compaction_support.py backend/chat/compaction.py backend/tests/unit/chat/test_compaction_tool_context.py
git commit -m "feat(context): 压缩摘要输入纳入工具调用与工具结果"
```

---

## Task 6: 回归验证与计划收尾

- [x] **Step 1: 全量相关测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/chat/ \
  backend/tests/unit/core/legacy/ \
  -q
```

- [x] **Step 2: 架构棘轮 + 静态检查**

```bash
cd /home/fz/project/sage/.worktrees/fix-context-mgmt-p0-wiring
node scripts/architecture-check.mjs
/home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check \
  backend/chat/compaction_breaker.py backend/chat/tool_result_cap.py \
  backend/chat/compaction.py backend/chat/compaction_support.py \
  backend/chat/token_meter.py backend/chat/tail_demotion.py \
  backend/chat/context_pipeline.py backend/core/legacy/agent.py
```

- [x] **Step 3: 勾选本计划所有已完成步骤并提交**

```bash
git add docs/plans/2026-12-05_context-mgmt-p0-wiring.md
git commit -m "docs(plans): 记录上下文管理 P0 接线实施进度"
```

---

## 风险评估与依赖

| 风险 | 缓解 |
|---|---|
| usage 锚点是"完整请求"口径，与消息估算混用会错压 | gate 预算加回 `BUFFER_TOKENS`；锚点失效（前缀被压缩改写）时自动回退纯估算 |
| Spill 写盘延迟/磁盘失败 | 只在大结果超限时写；`OSError` 降级纯截断，不阻塞 |
| 摘要 prompt 因工具内容变长 | 工具参数 300 字符、工具结果 400 字符、单消息 800 字符三重封顶，P1-3 shrink 校验仍生效 |
| 架构棘轮失败 | 熔断器已抽出；agent.py 若增长同步更新 `architecture-baseline.json` |
| win7 py38 兼容 | 全程 `Optional/List/Tuple/Dict` typing，无 PEP 585 注解、无 `datetime.UTC` |
| 并发会话 worktree 冲突 | 本工作仅在 `fix/context-mgmt-p0-wiring` worktree 内进行，不触动其他 worktree |

**依赖顺序：** Task 1 / 2 / 5 相互独立；Task 3 与 Task 4 都改 `agent.py`，需在 Task 1/2 之后按顺序实施以避免合并冲突；Task 6 依赖全部任务完成。
