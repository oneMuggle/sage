# 上下文管理 v7 · P0 批次实施计划

> **执行方式**：本会话内联执行（executing-plans），每个任务按 TDD 循环推进。
> 基线：main `692c25965`，worktree `feat/context-mgmt-v7-p0`。

**Goal:** 消除上下文管理的四个 P0 级结构性缺口：摘要请求自身无界、工具结果截断后不可恢复、Token 计量漏算工具 schema 与媒体、溢出识别不完整；并为 v6 缺失的测试补齐覆盖。

**Architecture:** 在既有 5 层压缩管线外围做"计量补全 + 可恢复性 + 恢复路径扩展"，不改变管线层的顺序与语义。新增一个纯函数模块 `tool_result_cap.py` 承载工具结果截断/落盘逻辑，`agent.py` 只做委托；摘要 prompt 构造增加分层采样上界；溢出恢复增加媒体剥离重试与 usage 后验检测。

**Tech Stack:** Python 3.10（main）/ 3.8（win7 兼容），pytest（asyncio_mode=auto），SQLite。

**Spec:** `docs/technical/185-context-management-optimization.md`（v1–v5 能力基线）+ 本轮调研结论（hermes-agent / deepseek-harness / ZCode / pi / opencode / openclaw / claw-code / minimax-code 对照）。

## Global Constraints

- Python 3.8 兼容：禁用 PEP 604 `X | Y`、`list[str]` 运行期注解；`from __future__ import annotations` 不豁免 dataclass 字段/局部注解的严格检查（win7 `check_py38_compat.py`）。
- 不新增第三方依赖；`tiktoken` 仍为可选。
- 所有后端命令用 `/home/fz/anaconda3/envs/sage-backend/bin/python`。
- 遥测/落盘/侧写路径失败必须降级，绝不阻塞聊天主流程。
- 新测试覆盖率 ≥ 80%；`node scripts/architecture-check.mjs` 必须通过，`architecture-baseline.json` 按实际行数更新。
- 文档与注释用中文；函数 < 50 行，文件 < 800 行。

---

## 文件结构

| 文件 | 动作 | 职责 |
|---|---|---|
| `backend/chat/token_estimator.py` | 修改 | 媒体块 token 估算 + `estimate_tools_tokens()` |
| `backend/core/legacy/context_first_aid.py` | 修改 | `run_ctx_budget_tokens(overhead_tokens=)` |
| `backend/core/legacy/agent.py` | 修改 | 预算计入工具 schema、静默溢出 usage 传递、媒体剥离重试、委托 `tool_result_cap` |
| `backend/chat/compaction.py` | 修改 | 摘要输入上界 + 分层采样 |
| `backend/chat/tool_result_cap.py` | 新建 | 工具结果截断/溢出的纯函数封装 |
| `backend/chat/tail_demotion.py` | 修改 | 恢复提示指向 `session_search` |
| `backend/chat/overflow_recovery.py` | 修改 | 媒体剥离 + usage 提取 |
| `backend/core/legacy/llm_client.py` | 修改 | 溢出特征串扩充 |
| `backend/tests/unit/chat/test_token_estimation_v7.py` | 新建 | Task 1/2 测试 |
| `backend/tests/unit/chat/test_compaction_summary_budget.py` | 新建 | Task 3 测试 |
| `backend/tests/unit/chat/test_tool_result_cap.py` | 新建 | Task 4 测试 |
| `backend/tests/unit/chat/test_overflow_recovery_v3.py` | 新建 | Task 5 测试 |
| `backend/tests/unit/chat/test_prepared_compaction.py` | 新建 | Task 6 测试 |
| `backend/tests/unit/chat/test_tail_demotion.py` | 新建 | Task 6 测试 |
| `backend/tests/unit/chat/test_compaction_events.py` | 新建 | Task 6 测试 |
| `docs/technical/185-context-management-optimization.md` | 修改 | v6 补记 + v7 P0 归档 |
| `architecture-baseline.json` | 修改 | agent.py / llm_client.py 行数上限 |

---

### Task 1: Token 估算补全（媒体块 + 工具 schema）

**Files:**
- Modify: `backend/chat/token_estimator.py`
- Test: `backend/tests/unit/chat/test_token_estimation_v7.py`

**Interfaces:**
- Produces: `estimate_tools_tokens(tools: Optional[Sequence[Any]]) -> int`；模块常量 `MEDIA_PART_TOKENS = 1000`。
- `estimate_messages_tokens` 对含媒体块的消息自动加算（无需调用方改动）。

- [x] **Step 1: 写失败测试**

```python
from backend.chat.token_estimator import (
    MEDIA_PART_TOKENS,
    estimate_messages_tokens,
    estimate_tools_tokens,
)


def _msg_with_image():
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "看看这张图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    }


def test_image_block_adds_fixed_tokens():
    text_only = {"role": "user", "content": [{"type": "text", "text": "看看这张图"}]}
    with_image = _msg_with_image()
    assert estimate_messages_tokens([with_image]) - estimate_messages_tokens(
        [text_only]
    ) >= MEDIA_PART_TOKENS


def test_tools_tokens_scales_with_schema_size():
    small = [{"type": "function", "function": {"name": "a", "parameters": {"type": "object"}}}]
    big = [
        {
            "type": "function",
            "function": {
                "name": "a",
                "description": "x" * 2000,
                "parameters": {"type": "object", "properties": {"p": {"type": "string"}}},
            },
        }
    ]
    assert estimate_tools_tokens(small) > 0
    assert estimate_tools_tokens(big) > estimate_tools_tokens(small)


def test_tools_tokens_empty_is_zero():
    assert estimate_tools_tokens(None) == 0
    assert estimate_tools_tokens([]) == 0
```

- [x] **Step 2: 运行确认失败**：`pytest backend/tests/unit/chat/test_token_estimation_v7.py -q` → ImportError。
- [x] **Step 3: 实现**

```python
MEDIA_PART_TOKENS = 1000  # 单张图片/视频块固定估算（与 context_breakdown 口径一致）

def _media_tokens(msg) -> int:
    content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
    if not isinstance(content, list):
        return 0
    count = 0
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") in ("image", "image_url", "input_image", "video"):
            count += 1
    return count * MEDIA_PART_TOKENS

def estimate_tools_tokens(tools) -> int:
    if not tools:
        return 0
    import json
    return estimate_tokens(json.dumps(list(tools), ensure_ascii=False, default=str))
```

在 `estimate_messages_tokens` 循环里加 `total += _media_tokens(msg)`；更新 `__all__`。

- [x] **Step 4: 测试通过**。
- [x] **Step 5: 提交**：`git add ... && git commit -m "feat(context): token 估算计入媒体块与工具 schema（v7 P0-3）"`。

---

### Task 2: run_loop 预算计入工具 schema + 静默溢出

**Files:**
- Modify: `backend/core/legacy/context_first_aid.py`（`run_ctx_budget_tokens`）
- Modify: `backend/core/legacy/agent.py`（`_compact_if_over_budget` 与 run_loop 调用点）

**Interfaces:**
- `run_ctx_budget_tokens(context_window=None, max_output_tokens=None, overhead_tokens=0) -> int`（净预算，`max(0, base - overhead)`）。
- `Agent._compact_if_over_budget(messages, iteration, failures, *, provider_prompt_tokens=0)`。
- Consumes Task 1 的 `estimate_tools_tokens`。

- [x] **Step 1: 测试**（加入 `test_token_estimation_v7.py`）

```python
def test_run_ctx_budget_subtracts_overhead(monkeypatch):
    from backend.core.legacy import context_first_aid

    monkeypatch.setenv(context_first_aid.ENV_RUN_CTX_BUDGET, "100000")
    assert context_first_aid.run_ctx_budget_tokens(overhead_tokens=30000) == 70000
    clear = context_first_aid.run_ctx_budget_tokens()
    assert clear == 100000
```

- [x] **Step 2: 确认失败**。
- [x] **Step 3: 实现**

```python
def run_ctx_budget_tokens(context_window=None, max_output_tokens=None, overhead_tokens=0):
    base = <现有逻辑算出的值>
    return max(0, base - max(0, int(overhead_tokens)))
```

agent.py：
```python
def _compact_if_over_budget(self, messages, iteration, failures, *, provider_prompt_tokens=0):
    from backend.chat.token_estimator import estimate_tools_tokens
    tools_tokens = estimate_tools_tokens(self.get_available_tools())
    budget = run_ctx_budget_tokens(..., overhead_tokens=tools_tokens)
    ...
    before = estimate_messages_tokens(messages)
    usage_before = max(before, int(provider_prompt_tokens or 0))
    if usage_before <= budget:
        return 0
    ...
    messages[:], report = pipeline.prepare(
        messages,
        preserve_structure=True,
        provider_usage={"prompt_tokens": provider_prompt_tokens} if provider_prompt_tokens else None,
    )
```

run_loop 中：循环前 `_last_prompt_tokens = 0`；每次 LLM 成功返回后更新 `_last_prompt_tokens = int((response.usage or {}).get("prompt_tokens") or 0)`；下一次 `_compact_if_over_budget(..., provider_prompt_tokens=_last_prompt_tokens)`。**注意**：`provider_usage` 只在 > 0 时传，避免把 0 当实报。

- [x] **Step 4: 相关测试通过**：`pytest backend/tests/unit/chat/test_token_estimation_v7.py backend/tests/unit/test_context_first_aid.py -q`（若文件名不同，先 `ls` 确认）。
- [x] **Step 5: 提交**。

---

### Task 3: 摘要输入有界化（分层采样）

**Files:**
- Modify: `backend/chat/compaction.py`
- Test: `backend/tests/unit/chat/test_compaction_summary_budget.py`

**Interfaces:**
- Produces: `sample_messages_for_summary(messages, max_chars=DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS) -> Tuple[List[str], int]`（渲染后的行 + 省略条数），以及常量 `DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS = 160_000`。
- `build_compaction_prompt(..., max_transcript_chars=...)` 使用采样结果。

- [x] **Step 1: 失败测试**

```python
from backend.chat.compaction import (
    DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS,
    sample_messages_for_summary,
)


def _mk(i, role="user", size=200):
    return {"role": role, "content": f"msg-{i}-" + "x" * size}


def test_short_history_is_unchanged():
    msgs = [_mk(i) for i in range(5)]
    lines, omitted = sample_messages_for_summary(msgs, max_chars=10_000)
    assert omitted == 0
    assert len(lines) == 5


def test_long_history_is_bounded_and_keeps_tail():
    msgs = [_mk(i, role="user" if i % 2 == 0 else "assistant") for i in range(2000)]
    lines, omitted = sample_messages_for_summary(msgs, max_chars=50_000)
    text = "\n".join(lines)
    assert omitted > 0
    assert sum(len(line) for line in lines) <= 50_000 + 4_000  # 省略标记余量
    assert "msg-1999-" in text  # 最新消息必须在
    assert "msg-0-" in text     # 最旧消息必须在
    assert "已省略" in text


def test_sampling_is_deterministic():
    msgs = [_mk(i) for i in range(500)]
    a = sample_messages_for_summary(msgs, max_chars=20_000)
    b = sample_messages_for_summary(msgs, max_chars=20_000)
    assert a == b


def test_default_cap_constant_used():
    assert DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS >= 100_000
```

- [x] **Step 2: 确认失败**。
- [x] **Step 3: 实现**（要点）

```python
DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS = 160_000
_SUMMARY_RECENT_SHARE = 0.50
_SUMMARY_OLDEST_SHARE = 0.10
_SUMMARY_MIDDLE_SHARE = 0.25
_OMISSION_MARK = "[... 已省略 {count} 条历史消息 ...]"

def _render_summary_line(msg) -> str:  # 现有 800 字符截断逻辑抽成函数
    ...

def sample_messages_for_summary(messages, max_chars=DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS):
    lines = [_render_summary_line(m) for m in messages]
    total = sum(len(x) for x in lines)
    if total <= max_chars:
        return lines, 0
    n = len(lines); keep = [False] * n; used = 0
    # 1) 最新 50%
    for i in range(n - 1, -1, -1):
        cost = len(lines[i])
        if keep.count(True) >= 1 and used + cost > int(max_chars * _SUMMARY_RECENT_SHARE):
            break
        keep[i] = True; used += cost
    # 2) 最旧 10%
    oldest_budget = int(max_chars * _SUMMARY_OLDEST_SHARE)
    oldest_used = 0
    for i in range(n):
        if keep[i]:
            continue
        if oldest_used + len(lines[i]) > oldest_budget:
            break
        keep[i] = True; used += len(lines[i]); oldest_used += len(lines[i])
    # 3) 中部：先 user 消息，再等距采样（预算 25%）
    middle_budget = int(max_chars * _SUMMARY_MIDDLE_SHARE)
    middle_used = 0
    for i in range(n - 1, -1, -1):
        if keep[i] or msg_role(messages[i]) != "user":
            continue
        if middle_used + len(lines[i]) > middle_budget:
            break
        keep[i] = True; used += len(lines[i]); middle_used += len(lines[i])
    remaining = max_chars - used
    if remaining > 0:
        gap = max(1, n // 32)
        for i in range(n - 1 - gap, 0, -gap):
            if keep[i]:
                continue
            if remaining - len(lines[i]) < 0:
                break
            keep[i] = True; remaining -= len(lines[i])
    # 4) 重建：连续未保留段折叠成一条省略标记
    out, omitted, run = [], 0, 0
    for i, line in enumerate(lines):
        if keep[i]:
            if run:
                out.append(_OMISSION_MARK.format(count=run)); omitted += run; run = 0
            out.append(line)
        else:
            run += 1
    if run:
        out.append(_OMISSION_MARK.format(count=run)); omitted += run
    return out, omitted
```

`build_compaction_prompt` 改为 `transcript_lines, _ = sample_messages_for_summary(messages, max_transcript_chars)`，随后 `"\n".join(...)`。

- [x] **Step 4: 测试通过** + 既有 compaction 套件回归：`pytest backend/tests/unit/chat/test_compaction*.py -q`。
- [x] **Step 5: 提交**。

---

### Task 4: Spill 接线（工具结果可恢复）

**Files:**
- Create: `backend/chat/tool_result_cap.py`
- Modify: `backend/core/legacy/agent.py`（`cap_result_for_context` 委托）
- Modify: `backend/chat/tail_demotion.py`（恢复提示）
- Test: `backend/tests/unit/chat/test_tool_result_cap.py`

**Interfaces:**
- Produces:
```python
SKIP_SPILL_TOOLS = frozenset({"read_spill"})

def cap_tool_result_for_context(
    content: str,
    *,
    session_id: Optional[str],
    tool_name: str = "",
    cap_chars: int = 102_400,
    remaining_budget: int = 512_000,
    preview_chars: int = 2000,
    spill_store: Optional[SpillStore] = None,
    spill_enabled: Optional[bool] = None,
) -> Tuple[str, int]:  # (进入上下文的文本, 计入预算的字符数)
```

- [x] **Step 1: 失败测试**

```python
from backend.chat.spill import SpillStore
from backend.chat.tool_result_cap import cap_tool_result_for_context


def test_small_result_passes_through():
    text, charged = cap_tool_result_for_context(
        "hello", session_id="s1", cap_chars=100, remaining_budget=1000
    )
    assert text == "hello" and charged == 5


def test_large_result_spills_and_is_retrievable(tmp_path):
    store = SpillStore(base_dir=tmp_path / "spills")
    big = "A" * 5000
    text, charged = cap_tool_result_for_context(
        big, session_id="s1", tool_name="run_shell",
        cap_chars=1000, remaining_budget=10_000, spill_store=store,
    )
    assert len(text) < len(big)
    assert "spill://" in text and "read_spill" in text
    locator = text.split("spill://")[1].split("]")[0]
    page = store.load("spill://" + locator)
    assert page.content == big


def test_spill_disabled_falls_back_to_hard_truncation(monkeypatch):
    monkeypatch.setenv("SAGE_TOOL_RESULT_SPILL", "0")
    text, charged = cap_tool_result_for_context(
        "B" * 5000, session_id="s1", cap_chars=1000, remaining_budget=10_000
    )
    assert "spill://" not in text
    assert text.startswith("B" * 1000)
    assert charged == 1000


def test_spill_save_failure_falls_back(tmp_path, monkeypatch):
    store = SpillStore(base_dir=tmp_path / "spills")
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(store, "save", boom)
    text, _ = cap_tool_result_for_context(
        "C" * 5000, session_id="s1", cap_chars=1000,
        remaining_budget=10_000, spill_store=store,
    )
    assert "spill://" not in text and text.startswith("C" * 1000)


def test_read_spill_output_is_never_respilled(tmp_path):
    store = SpillStore(base_dir=tmp_path / "spills")
    text, _ = cap_tool_result_for_context(
        "D" * 5000, session_id="s1", tool_name="read_spill",
        cap_chars=1000, remaining_budget=10_000, spill_store=store,
    )
    assert "spill://" not in text
```

- [x] **Step 2: 确认失败（模块不存在）**。
- [x] **Step 3: 实现 `tool_result_cap.py`**（要点：开关解析 `os.environ.get("SAGE_TOOL_RESULT_SPILL","1") != "0"`；`remaining_budget <= 0` 且 spill 不可用时返回"未注入"提示；spill 成功时返回 `head(preview_chars) + ref.to_notice()`，`charged=len(result)`；异常时 `logger.warning` 并走旧截断）。
- [x] **Step 4: agent.py 委托**（保留 `_pending_tool_image_feedback` 旁路赋值；闭包改为调用新函数并扣减 `remaining_budget`；若调用点能拿到工具名则传入，拿不到则默认空串）。
- [x] **Step 5: tail_demotion**：`DEFAULT_RECOVERY_HINT = "[工具输出已折叠，完整内容在会话历史中（可用 session_search 检索）]"`，同步 docstring 示例。
- [x] **Step 6: 测试通过** + `pytest backend/tests/unit/chat/test_tool_result_cap.py -q`。
- [x] **Step 7: 提交**。

---

### Task 5: 溢出恢复扩展（媒体剥离 + 特征串）

**Files:**
- Modify: `backend/chat/overflow_recovery.py`
- Modify: `backend/core/legacy/llm_client.py`（`_CONTEXT_OVERFLOW_MARKERS`）
- Modify: `backend/core/legacy/agent.py`（溢出重试环）
- Test: `backend/tests/unit/chat/test_overflow_recovery_v3.py`

**Interfaces:**
- Produces: `strip_media_for_retry(messages) -> Tuple[List[Dict[str, Any]], int]`；`usage_prompt_tokens(usage: Optional[Dict[str, Any]]) -> int`。

- [x] **Step 1: 失败测试**

```python
from backend.chat.overflow_recovery import strip_media_for_retry, usage_prompt_tokens
from backend.core.legacy.llm_client import _is_context_overflow_text


def test_strip_media_replaces_image_parts_keeps_text():
    msgs = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}},
        ],
    }]
    out, count = strip_media_for_retry(msgs)
    assert count == 1
    assert out[0]["content"][0] == {"type": "text", "text": "看图"}
    assert out[0]["content"][1]["type"] == "text"
    assert msgs[0]["content"][1]["type"] == "image_url"  # 原对象不动


def test_strip_media_noop_without_media():
    msgs = [{"role": "user", "content": "hi"}]
    out, count = strip_media_for_retry(msgs)
    assert count == 0 and out == msgs


def test_usage_prompt_tokens_variants():
    assert usage_prompt_tokens({"prompt_tokens": 123}) == 123
    assert usage_prompt_tokens({"input_tokens": 100, "cache_read_input_tokens": 50}) == 150
    assert usage_prompt_tokens(None) == 0
    assert usage_prompt_tokens({}) == 0


def test_new_overflow_markers_detected():
    assert _is_context_overflow_text("request too large (413)")
    assert _is_context_overflow_text("payload_too_large")
    assert _is_context_overflow_text("request entity too large")
```

- [x] **Step 2: 确认失败**。
- [x] **Step 3: 实现**（overflow_recovery：替换媒体块为 `{"type":"text","text":"[图片已省略以缩小请求体]"}`，返回新列表与新 dict；usage 提取按 prompt_tokens → input_tokens + cache_read_input_tokens / prompt_cache_hit_tokens 口径，与 `extract_cached_tokens` 对齐）。
- [x] **Step 4: 接入 agent 溢出重试环**：在 `except LLMError` 内、first_aid 之前增加 `_media_strip_attempts`（上限 1）；命中计数 + `strip_media_for_retry(messages)` 有改动则 `continue` 重试。
- [x] **Step 5: llm_client 特征串扩充**：`"request too large", "request_too_large", "payload too large", "payload_too_large", "request entity too large", "input is too large", "content too large"`。
- [x] **Step 6: 测试通过** + `pytest backend/tests/unit/chat/test_overflow_recovery*.py backend/tests/unit/chat/test_native_compaction_client.py -q`。
- [x] **Step 7: 提交**。

---

### Task 6: 补齐 v6 模块测试

**Files:**
- Create: `backend/tests/unit/chat/test_prepared_compaction.py`
- Create: `backend/tests/unit/chat/test_tail_demotion.py`
- Create: `backend/tests/unit/chat/test_compaction_events.py`

**前置**：`pytest.ini` 已配置 `asyncio_mode = auto`；DB 测试使用 conftest 的 `setup_test_db` fixture。

- [x] **Step 1: prepared_compaction 测试**（要点）

```python
import asyncio
from backend.chat.prepared_compaction import (
    PreparedCompaction, message_identity,
)


def _msgs(n=10):
    return [{"role": "user" if i % 2 == 0 else "assistant",
             "content": f"m{i}"} for i in range(n)]


async def _digest():
    return "OK"


def test_identity_stable_and_content_sensitive():
    a = {"role": "user", "content": "x"}
    b = {"role": "user", "content": "x"}
    c = {"role": "user", "content": "y"}
    assert message_identity(a) == message_identity(b)
    assert message_identity(a) != message_identity(c)


def test_durable_id_dominates_content():
    m1 = {"role": "user", "id": "42", "content": "x"}
    m2 = {"role": "user", "id": "42", "content": "changed"}
    assert message_identity(m1) == message_identity(m2)


def test_prepare_band_and_should_prepare():
    pc = PreparedCompaction("s1")
    assert pc.in_prepare_band(90, 100)
    assert not pc.in_prepare_band(80, 100)


async def test_background_pass_hit_and_single_use():
    pc = PreparedCompaction("s1")
    msgs = _msgs(20)
    started = await pc.maybe_start_background_pass(msgs, lambda p: _digest())
    assert started
    await asyncio.sleep(0)  # 让后台任务推进
    await pc._task
    assert pc.has_candidate
    hit = pc.take(msgs)
    assert hit is not None and hit.digest == "OK"
    assert pc.take(msgs) is None  # 单次使用
```

（另加：take 指纹失配返回 None；空摘要进入退避；`_acquire_slot/_release_slot` 计数不越界。）

- [x] **Step 2: tail_demotion 测试**（要点：构造 8+ 轮消息，验证 6 轮前的旧 tool 结果被折叠、近轮保留、assistant tool_calls 不动、dict 不被修改、`saved_tokens > 0`）。
- [x] **Step 3: compaction_events 测试**（要点：`tokens_saved` 非负；record + stats roundtrip；`safe_record` 在 monkeypatch 抛 `sqlite3.Error` 时返回 False）。DB 用例：

```python
def test_record_and_stats_roundtrip(setup_test_db):
    from backend.chat.compaction_events import (
        CompactionEvent, CompactionEventKind, CompactionOutcome,
        CompactionTrigger, get_compaction_stats, record_compaction_event,
    )
    record_compaction_event(CompactionEvent(
        kind=CompactionEventKind.SUMMARY,
        trigger=CompactionTrigger.TURN_THRESHOLD,
        outcome=CompactionOutcome.COMMITTED,
        tokens_before=1000, tokens_after=400, session_id="s1",
    ))
    stats = get_compaction_stats(session_id="s1", days=7)
    assert stats["total_events"] == 1
    assert stats["avg_tokens_saved"] == 600
    assert stats["success_rate"] == 1.0
```

- [x] **Step 4: 运行**：`pytest backend/tests/unit/chat/test_prepared_compaction.py backend/tests/unit/chat/test_tail_demotion.py backend/tests/unit/chat/test_compaction_events.py -q`。
- [x] **Step 5: 提交**。

---

### Task 7: 文档归档与架构棘轮

**Files:**
- Modify: `docs/technical/185-context-management-optimization.md`（追加 §13：v6 补记 + v7 P0）
- Modify: `architecture-baseline.json`（agent.py / llm_client.py 实际行数）
- Modify: 本计划文件（实施步骤全部勾选）

- [x] **Step 1: 技术文档**：写 v7 P0 五项能力、关键文件、测试套件、已知限制（媒体估算为固定 1000 token；摘要采样为确定性分层采样）。
- [x] **Step 2: 棘轮**：`node scripts/architecture-check.mjs`，按输出更新 `architecture-baseline.json` 中增长文件的值（agent.py、llm_client.py 等；其余不新增条目）。
- [x] **Step 3: 全量验证**：
  - `pytest backend/tests/unit/chat/ -q`
  - `pytest backend/tests/unit/test_context_first_aid.py backend/tests/unit/test_context_microcompact.py -q`（文件名按实际存在为准）
  - py38 严格检查：`python scripts/check_py38_compat.py`（以仓库实际脚本名为准）
  - `node scripts/architecture-check.mjs`
- [x] **Step 4: 提交**：`docs: 归档上下文管理 v7 P0 到 §185 + 棘轮基线`。
- [x] **Step 5: 实施完成后**：把计划文件中的 `[ ]` 全部改为 `[x]`；功能合并后再按文档规范删除计划文件（不在本 PR 删除）。

---

## 验收标准

1. 摘要 prompt 不再随历史无限增长：`sample_messages_for_summary` 对 2000 条消息仍返回 ≤ cap 的文本且保留首尾。
2. 超限工具结果可在 `~/.sage/spills`（或测试临时目录）找回，模型侧可见 `spill://` 定位符；落盘失败/关闭时行为与旧版一致。
3. run_loop 的压缩预算扣除工具 schema token；含图片消息的估算不再为 0。
4. CONTEXT_OVERFLOW 重试链新增"媒体剥离一次"；"request too large / payload too large" 等文案归入溢出；provider usage 超窗口时触发压缩而非盲目下一轮。
5. v6 三个模块各有独立测试文件并通过；全套 `backend/tests/unit/chat/` 回归通过；架构棘轮绿。
