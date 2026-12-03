# 智能体编排可观测性增强 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 sage 已有的波次调度、预检四阶段、scout 侦察能力暴露给用户，修掉预检指示条从不渲染的活 bug，并为智能体加稳定视觉身份。

**Architecture:** 后端在既有 `build_waves` / `plan_preflight` 关键路径上加 emit 调用（不改调度语义）；前端新增 `waveProgress` 槽位 + `WaveBar` 组件 + `agentIdentity.ts` 配色工具；预检字段双键兼容（`phase` + `preflight_phase`）。

**Tech Stack:** Python 3.10（后端，py38 安全注解）、TypeScript/React（前端）、Vitest（前端测试）、pytest（后端测试）、Tailwind CSS（token 限白名单）。

**Spec:** `docs/superpowers/specs/2026-12-02-orchestration-observability-enhancement-design.md`

## Global Constraints

- **py38 注解安全**：`scripts/check_py38_compat.py` 拦截函数局部注解中的 PEP 585/604 语法。所有后端新代码必须用 `List[str]`、`Optional[Dict[str, Any]]`，不可用 `list[str]`、`dict | None`。
- **Tailwind token 白名单**：只允许 `text-text` / `text-text-secondary` / `text-text-muted` / `text-text-inverse`，无 `text-text-tertiary`。颜色：`success` / `error` / `warning` / `info` / `faint`，无 `destructive`。
- **架构基线棘轮**：`architecture-baseline.json` 中三个文件需独立 bump：`chat_dispatcher.py: 2418→2430`、`chatStreamStore.ts: 937→950`、`chatAndEventTypes.ts: 963→975`。
- **SubagentLivePanel 互斥约束**：filter `status === 'running' && Boolean(live?.liveStep)` 不可改（与 RunSummaryPanel 互斥）。
- **RunSummaryPanel 空壳测试**：`RunSummaryPanel.test.tsx:184` 断言全空时不渲染；加 roster 后必须在 early-return 加 `roster.length === 0` 守卫。
- **事件字段双键兼容**：后端 4 处 emit 必须同时输出 `phase` 和 `preflight_phase`，前端读 `evt.preflight_phase ?? evt.phase`。
- **sage-backend conda 环境**：后端测试必须用 `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`，不用系统 python。
- **worktree 端口**：本 worktree 使用 8766/1421（已通过 `.env.local` 配置）。

---

## File Structure

### 后端新建

| 文件 | 职责 |
|------|------|
| `backend/orchestration/wave_progress.py` | `wave_started_event()` / `wave_completed_event()` 纯工厂函数，返回 SSE dict |
| `backend/orchestration/scout_facts.py` | `ScoutFact` dataclass + `parse_scout_facts(raw, max_items=20) -> List[ScoutFact]` |
| `backend/orchestration/session_reference.py` | `SessionReference` dataclass + `SessionReferenceResolver` |
| `backend/tests/unit/test_wave_progress.py` | wave 事件工厂单测 |
| `backend/tests/unit/test_scout_facts.py` | 事实解析单测 |
| `backend/tests/unit/test_session_reference.py` | resolver 单测 |

### 后端修改

| 文件 | 变更 |
|------|------|
| `backend/orchestration/plan_preflight.py` | 4 处 emit 加 `preflight_phase` 双键；`_scout` 调用 `parse_scout_facts` 后把结构化结果附到 `research_complete` |
| `backend/orchestration/chat_dispatcher.py` | 波次循环前后调 `wave_started_event` / `wave_completed_event` 并 emit；`_build_planner_context` 调 `SessionReferenceResolver` |
| `backend/orchestration/planner.py` | `_build_decomposition_prompt` 加第三个命名上下文键 `session_references` |
| `backend/tests/unit/test_plan_preflight.py` | 新增断言：每个事件同时含 `phase` 和 `preflight_phase` |
| `architecture-baseline.json` | 三处 bump |

### 前端新建

| 文件 | 职责 |
|------|------|
| `src/shared/lib/agentIdentity.ts` | `agentColorHex(agentId)` + `getStatusLampClass(status)` |
| `src/shared/lib/__tests__/agentIdentity.test.ts` | 单测 |
| `src/widgets/chat/WaveBar.tsx` | 波次进度条组件 |
| `src/widgets/chat/__tests__/WaveBar.test.tsx` | 单测 |

### 前端修改

| 文件 | 变更 |
|------|------|
| `src/shared/api/types/chatAndEventTypes.ts` | state 联合加 `'wave_progress'`；新增 `WaveProgressEvent` 接口；`preflight_phase` 类型加 `'scout_deep'` |
| `src/features/send-message/chatStreamStore.ts` | `SessionStreamSlots` 加 `waveProgress` 槽位；`EMPTY_SLOTS` 加默认值；`setWaveProgress` action |
| `src/features/send-message/orchestrationEvents.ts` | 双键读 `preflight_phase ?? phase`；加 `'wave_progress'` handler |
| `src/widgets/chat/SubagentLivePanel.tsx` | `[task_id · agent_id]` 前缀改为带颜色的 agent dot + `agent_id` |
| `src/widgets/chat/RunSummaryPanel.tsx` | 花名册 + agent dot；early-return 加 `roster.length === 0` |
| `src/pages/chat/PlanApprovalBar.tsx` | scout/scout_deep 文案区分；wave bar 挂载 |
| `src/pages/Chat.tsx` | 挂载 `<WaveBar>` |

---

### Task 1: 后端 — wave_progress 事件工厂

**Files:**
- Create: `backend/orchestration/wave_progress.py`
- Test: `backend/tests/unit/test_wave_progress.py`

**Interfaces:**
- Consumes: 无（纯工厂）
- Produces:
  - `wave_started_event(wave_index: int, total_waves: int, task_ids: List[str]) -> Dict[str, Any]`
  - `wave_completed_event(wave_index: int, total_waves: int, task_ids: List[str]) -> Dict[str, Any]`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_wave_progress.py
from backend.orchestration.wave_progress import (
    wave_started_event,
    wave_completed_event,
)


def test_wave_started_event_shape():
    evt = wave_started_event(wave_index=0, total_waves=3, task_ids=["t1", "t2"])
    assert evt["state"] == "wave_progress"
    assert evt["wave_phase"] == "started"
    assert evt["wave_index"] == 0
    assert evt["total_waves"] == 3
    assert evt["task_ids"] == ["t1", "t2"]


def test_wave_completed_event_shape():
    evt = wave_completed_event(wave_index=2, total_waves=3, task_ids=["t3"])
    assert evt["state"] == "wave_progress"
    assert evt["wave_phase"] == "completed"
    assert evt["wave_index"] == 2
```

- [ ] **Step 2: 跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_wave_progress.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'backend.orchestration.wave_progress'`

- [ ] **Step 3: 写实现**

```python
# backend/orchestration/wave_progress.py
from typing import Any, Dict, List


def wave_started_event(
    wave_index: int, total_waves: int, task_ids: List[str]
) -> Dict[str, Any]:
    return {
        "state": "wave_progress",
        "wave_phase": "started",
        "wave_index": wave_index,
        "total_waves": total_waves,
        "task_ids": list(task_ids),
    }


def wave_completed_event(
    wave_index: int, total_waves: int, task_ids: List[str]
) -> Dict[str, Any]:
    return {
        "state": "wave_progress",
        "wave_phase": "completed",
        "wave_index": wave_index,
        "total_waves": total_waves,
        "task_ids": list(task_ids),
    }
```

- [ ] **Step 4: 跑测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_wave_progress.py -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/orchestration/wave_progress.py \
        backend/tests/unit/test_wave_progress.py
git commit -m "feat(orchestration): add wave_progress event factory"
```

---

### Task 2: 后端 — scout_facts 解析器

**Files:**
- Create: `backend/orchestration/scout_facts.py`
- Test: `backend/tests/unit/test_scout_facts.py`

**Interfaces:**
- Consumes: 无
- Produces:
  - `@dataclass ScoutFact { content: str, confidence: str, source: Optional[str] }`
  - `parse_scout_facts(raw: str, max_items: int = 20) -> List[ScoutFact]`

confidence 取值：`'verified'` / `'likely'` / `'unknown'`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_scout_facts.py
from backend.orchestration.scout_facts import ScoutFact, parse_scout_facts


def test_parse_verified_prefix():
    raw = "1. [verified] sage 已实现 Kahn 拓扑分层（topology.py:52）"
    facts = parse_scout_facts(raw)
    assert len(facts) == 1
    assert facts[0].confidence == "verified"
    assert "Kahn" in facts[0].content


def test_parse_likely_prefix():
    raw = "- [likely] 前端无 wave 相关 state 定义"
    facts = parse_scout_facts(raw)
    assert facts[0].confidence == "likely"


def test_parse_unknown_prefix():
    raw = "* [unknown] 需进一步确认 ZCode 的配色来源"
    facts = parse_scout_facts(raw)
    assert facts[0].confidence == "unknown"


def test_unprefixed_lines_default_to_unknown():
    raw = "1. sage 当前使用纯文本前缀\n2. 另一条事实"
    facts = parse_scout_facts(raw)
    assert len(facts) == 2
    assert all(f.confidence == "unknown" for f in facts)


def test_max_items_caps_output():
    raw = "\n".join(f"- item {i}" for i in range(30))
    facts = parse_scout_facts(raw, max_items=5)
    assert len(facts) == 5


def test_empty_input_returns_empty():
    assert parse_scout_facts("") == []
    assert parse_scout_facts("   ") == []


def test_source_extracted_from_parentheses():
    raw = "- [verified] 事实内容（来源：topology.py:52）"
    facts = parse_scout_facts(raw)
    assert facts[0].source == "topology.py:52"
```

- [ ] **Step 2: 跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_scout_facts.py -v
```

Expected: FAIL

- [ ] **Step 3: 写实现**

```python
# backend/orchestration/scout_facts.py
import re
from dataclasses import dataclass
from typing import List, Optional

_CONFIDENCE_RE = re.compile(
    r"^\s*(?:[\d]+[.)\-]\s*)?\[(verified|likely|unknown)\]\s*",
    re.IGNORECASE,
)
_SOURCE_RE = re.compile(r"[（(]来源[：:]\s*([^）)]+)[）)]\s*$")
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[\d]+[.)\-]|[*\-])\s+")


@dataclass
class ScoutFact:
    content: str
    confidence: str
    source: Optional[str] = None


def parse_scout_facts(raw: str, max_items: int = 20) -> List[ScoutFact]:
    if not raw or not raw.strip():
        return []

    facts: List[ScoutFact] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if len(facts) >= max_items:
            break

        m_conf = _CONFIDENCE_RE.match(stripped)
        if m_conf:
            confidence = m_conf.group(1).lower()
            body = stripped[m_conf.end():]
        else:
            confidence = "unknown"
            body = _LIST_PREFIX_RE.sub("", stripped)

        m_src = _SOURCE_RE.search(body)
        source = m_src.group(1).strip() if m_src else None
        content = _SOURCE_RE.sub("", body).strip()

        if content:
            facts.append(ScoutFact(content=content, confidence=confidence, source=source))

    return facts
```

- [ ] **Step 4: 跑测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_scout_facts.py -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/orchestration/scout_facts.py \
        backend/tests/unit/test_scout_facts.py
git commit -m "feat(orchestration): add scout_facts parser with confidence levels"
```

---

### Task 3: 后端 — session_reference resolver

**Files:**
- Create: `backend/orchestration/session_reference.py`
- Test: `backend/tests/unit/test_session_reference.py`

**Interfaces:**
- Consumes: `backend.data.session_repo.SessionRepository`（通过构造注入）
- Produces:
  - `@dataclass SessionReference { session_id: str, title: str, created_at: str, score: float, snippet: str }`
  - `class SessionReferenceResolver`
    - `__init__(self, repository: Any)`
    - `resolve(self, query: str, limit: int = 3, max_age_days: int = 30) -> List[SessionReference]`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_session_reference.py
from datetime import datetime, timedelta, timezone

from backend.orchestration.session_reference import (
    SessionReference,
    SessionReferenceResolver,
)


class FakeRepo:
    def __init__(self, sessions):
        self._sessions = sessions

    def list(self, limit=50):
        return self._sessions

    def search(self, query, limit=10):
        return [s for s in self._sessions if query.lower() in s.get("title", "").lower()][:limit]


def _session(sid, title, days_ago=0):
    return {
        "session_id": sid,
        "title": title,
        "created_at": (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(),
        "summary": None,
    }


def test_empty_on_empty_repo():
    resolver = SessionReferenceResolver(FakeRepo([]))
    assert resolver.resolve("any query") == []


def test_keyword_overlap_scores_higher():
    repo = FakeRepo([
        _session("s1", "sage 编排波次优化"),
        _session("s2", "前端主题切换"),
    ])
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert results[0].session_id == "s1"


def test_time_decay_penalizes_old_sessions():
    repo = FakeRepo([
        _session("recent", "sage 编排", days_ago=1),
        _session("old", "sage 编排", days_ago=60),
    ])
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排")
    assert results[0].session_id == "recent"


def test_max_age_days_filters_old():
    repo = FakeRepo([
        _session("recent", "sage 编排", days_ago=5),
        _session("old", "sage 编排", days_ago=60),
    ])
    resolver = SessionReferenceResolver(repo)
    results = resolver.resolve("sage 编排", max_age_days=30)
    assert len(results) == 1
    assert results[0].session_id == "recent"


def test_degrades_to_empty_on_error():
    class BrokenRepo:
        def list(self, limit=50):
            raise RuntimeError("db down")
        def search(self, query, limit=10):
            raise RuntimeError("db down")

    resolver = SessionReferenceResolver(BrokenRepo())
    assert resolver.resolve("query") == []
```

- [ ] **Step 2: 跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_session_reference.py -v
```

Expected: FAIL

- [ ] **Step 3: 写实现**

```python
# backend/orchestration/session_reference.py
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, List

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[\w一-鿿]+", re.UNICODE)
_HALF_LIFE_DAYS = 14.0


@dataclass
class SessionReference:
    session_id: str
    title: str
    created_at: str
    score: float
    snippet: str


class SessionReferenceResolver:
    def __init__(self, repository: Any) -> None:
        self._repo = repository

    def resolve(
        self, query: str, limit: int = 3, max_age_days: int = 30
    ) -> List[SessionReference]:
        try:
            return self._resolve_inner(query, limit, max_age_days)
        except Exception:
            logger.warning("SessionReferenceResolver degraded to empty", exc_info=True)
            return []

    def _resolve_inner(
        self, query: str, limit: int, max_age_days: int
    ) -> List[SessionReference]:
        query_tokens = set(_TOKEN_RE.findall(query.lower()))
        if not query_tokens:
            return []

        sessions = self._repo.list(limit=50)
        now = datetime.now(timezone.utc)

        scored: List[SessionReference] = []
        for s in sessions:
            title = s.get("title") or ""
            title_tokens = set(_TOKEN_RE.findall(title.lower()))
            overlap = len(query_tokens & title_tokens)
            if overlap == 0:
                continue

            created_at_str = s.get("created_at") or ""
            try:
                created_at = datetime.fromisoformat(
                    created_at_str.replace("Z", "+00:00")
                )
                age_days = max(0.0, (now - created_at).total_seconds() / 86400)
            except (ValueError, AttributeError):
                age_days = 0.0

            if age_days > max_age_days:
                continue

            decay = math.exp(-0.693 * age_days / _HALF_LIFE_DAYS)
            score = overlap * decay

            scored.append(
                SessionReference(
                    session_id=s.get("session_id", ""),
                    title=title,
                    created_at=created_at_str,
                    score=round(score, 3),
                    snippet=title[:80],
                )
            )

        scored.sort(key=lambda r: r.score, reverse=True)
        return scored[:limit]
```

- [ ] **Step 4: 跑测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_session_reference.py -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/orchestration/session_reference.py \
        backend/tests/unit/test_session_reference.py
git commit -m "feat(orchestration): add session reference resolver for planner context"
```

---

### Task 4: 后端 — 预检双键 emit 修复

**Files:**
- Modify: `backend/orchestration/plan_preflight.py:222,244,338,429`
- Test: `backend/tests/unit/test_plan_preflight.py`（追加断言）

**Interfaces:**
- Consumes: 无（就地改动）
- Produces: 所有 `orch_preflight` 事件同时含 `phase` 和 `preflight_phase` 键，值相同

- [ ] **Step 1: 写失败测试**

在 `backend/tests/unit/test_plan_preflight.py` 追加：

```python
def test_preflight_events_emit_both_phase_keys(monkeypatch):
    """每个 orch_preflight 事件必须同时含 phase 和 preflight_phase，值相同。"""
    # 复用文件中已有的 _enable + FakeLLM + _run_preflight 设施
    ...
    orch_events = [e for e in events if e.get("state") == "orch_preflight"]
    assert orch_events, "expected at least one orch_preflight event"
    for evt in orch_events:
        assert "phase" in evt, f"missing 'phase' key in {evt}"
        assert "preflight_phase" in evt, f"missing 'preflight_phase' key in {evt}"
        assert evt["phase"] == evt["preflight_phase"]
```

- [ ] **Step 2: 跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_plan_preflight.py::test_preflight_events_emit_both_phase_keys -v
```

Expected: FAIL — `AssertionError: missing 'preflight_phase' key`

- [ ] **Step 3: 修复 plan_preflight.py 4 处 emit**

用 Edit 工具，把 4 处 emit 的 dict 各加一个 `preflight_phase` 键：

**位置 1（行 222 附近）**：`complexity_classify` emit

```python
# 修改前
await emit({"state": "orch_preflight", "phase": "complexity_classify", "complexity": ...})
# 修改后
await emit({
    "state": "orch_preflight",
    "phase": "complexity_classify",
    "preflight_phase": "complexity_classify",
    "complexity": ...,
})
```

**位置 2（行 244 附近）**：`scout_deep` emit

```python
await emit({
    "state": "orch_preflight",
    "phase": "scout_deep",
    "preflight_phase": "scout_deep",
})
```

**位置 3（行 338 附近）**：`clarify` emit

```python
await emit({
    "state": "orch_preflight",
    "phase": "clarify",
    "preflight_phase": "clarify",
})
```

**位置 4（行 429 附近）**：`scout` emit

```python
await emit({
    "state": "orch_preflight",
    "phase": "scout",
    "preflight_phase": "scout",
})
```

- [ ] **Step 4: 跑全部 plan_preflight 测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_plan_preflight.py -v
```

Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add backend/orchestration/plan_preflight.py \
        backend/tests/unit/test_plan_preflight.py
git commit -m "fix(orchestration): emit both phase and preflight_phase in preflight events"
```

---

### Task 5: 后端 — chat_dispatcher 接入 wave_progress 事件

**Files:**
- Modify: `backend/orchestration/chat_dispatcher.py:1331-1338`（波次循环）
- Modify: `architecture-baseline.json`（`chat_dispatcher.py: 2418 → 2430`）

**Interfaces:**
- Consumes: `from backend.orchestration.wave_progress import wave_started_event, wave_completed_event`
- Produces: SSE 事件流中出现 `wave_progress` 事件

- [ ] **Step 1: 写失败测试**

在 `backend/tests/unit/test_chat_dispatcher.py` 追加：

```python
def test_dispatcher_emits_wave_progress_events(monkeypatch):
    """两波任务（t1→t2）应发出 wave_started/wave_completed 各两次。"""
    ...
    wave_events = [e for e in events if e.get("state") == "wave_progress"]
    assert len(wave_events) == 4  # 2 waves × (started + completed)
    assert wave_events[0]["wave_phase"] == "started"
    assert wave_events[0]["wave_index"] == 0
    assert wave_events[1]["wave_phase"] == "completed"
    assert wave_events[2]["wave_index"] == 1
```

- [ ] **Step 2: 跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_chat_dispatcher.py::test_dispatcher_emits_wave_progress_events -v
```

Expected: FAIL

- [ ] **Step 3: 在 chat_dispatcher.py 波次循环中 emit**

找到波次循环（行 1331 附近）：

```python
# 修改前
for wave in waves:
    runnable = [by_id[tid] for tid in wave if by_id[tid].status not in ("failed", "cancelled")]
    await asyncio.gather(*(_run_one(s) for s in runnable))
    ...

# 修改后
total_waves = len(waves)
for wave_idx, wave in enumerate(waves):
    await self.entry_queue.put_nowait(
        wave_started_event(wave_idx, total_waves, wave)
    )
    runnable = [by_id[tid] for tid in wave if by_id[tid].status not in ("failed", "cancelled")]
    await asyncio.gather(*(_run_one(s) for s in runnable))
    await self.entry_queue.put_nowait(
        wave_completed_event(wave_idx, total_waves, wave)
    )
    ...
```

文件顶部加 import：

```python
from backend.orchestration.wave_progress import wave_started_event, wave_completed_event
```

- [ ] **Step 4: bump architecture-baseline.json**

```json
"backend/orchestration/chat_dispatcher.py": 2418,
→
"backend/orchestration/chat_dispatcher.py": 2430,
```

- [ ] **Step 5: 跑测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_chat_dispatcher.py -v
```

Expected: PASS

- [ ] **Step 6: 跑 architecture ratchet 确认不红**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_architecture_ratchet.py -v
```

Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add backend/orchestration/chat_dispatcher.py architecture-baseline.json \
        backend/tests/unit/test_chat_dispatcher.py
git commit -m "feat(orchestration): emit wave_progress events at wave boundaries"
```

---

### Task 6: 后端 — planner 注入 session_references

**Files:**
- Modify: `backend/orchestration/chat_dispatcher.py`（`_build_planner_context` 加 session_references）
- Modify: `backend/orchestration/planner.py:482-517`（`_build_decomposition_prompt` 加 `session_references` 渲染段）

**Interfaces:**
- Consumes: `SessionReferenceResolver`（Task 3）
- Produces: planner prompt 中出现 `## 相关历史会话` 段（仅当有结果时）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/unit/test_planner.py` 追加：

```python
def test_build_decomposition_prompt_includes_session_references():
    """当 context 含 session_references 时，prompt 中出现「相关历史会话」段。"""
    from backend.orchestration.planner import Planner
    refs = [
        {"session_id": "s1", "title": "编排优化", "created_at": "2026-12-01T00:00:00Z",
         "score": 1.5, "snippet": "编排优化"},
    ]
    prompt = Planner._build_decomposition_prompt(
        request="优化编排",
        context={"session_references": refs},
    )
    assert "相关历史会话" in prompt
    assert "编排优化" in prompt


def test_build_decomposition_prompt_omits_section_when_empty():
    """session_references 为空列表时，不渲染该段。"""
    from backend.orchestration.planner import Planner
    prompt = Planner._build_decomposition_prompt(
        request="新任务",
        context={"session_references": []},
    )
    assert "相关历史会话" not in prompt
```

- [ ] **Step 2: 跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_planner.py -v -k "session_references"
```

Expected: FAIL

- [ ] **Step 3: 在 planner.py 的 _build_decomposition_prompt 加渲染**

找到 `_build_decomposition_prompt`（行 482 附近），在 `clarifications` / `scout_facts` 段之后加：

```python
session_references = context.get("session_references") if context else None
if session_references:
    lines = ["\n## 相关历史会话\n"]
    for ref in session_references:
        title = ref.get("title", "")
        sid = ref.get("session_id", "")
        lines.append(f"- {title}（会话 {sid}）")
    prompt_parts.append("\n".join(lines))
```

- [ ] **Step 4: 在 chat_dispatcher.py 的 _build_planner_context 注入 session_references**

```python
from backend.orchestration.session_reference import SessionReferenceResolver

try:
    resolver = SessionReferenceResolver(session_repository)
    refs = resolver.resolve(original_request, limit=3)
    context["session_references"] = [
        {"session_id": r.session_id, "title": r.title, "created_at": r.created_at,
         "score": r.score, "snippet": r.snippet}
        for r in refs
    ]
except Exception:
    context["session_references"] = []
```

- [ ] **Step 5: 跑测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_planner.py -v
```

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add backend/orchestration/planner.py \
        backend/orchestration/chat_dispatcher.py \
        backend/tests/unit/test_planner.py
git commit -m "feat(orchestration): inject session references into planner prompt"
```

---

### Task 7: 前端 — agentIdentity 工具

**Files:**
- Create: `src/shared/lib/agentIdentity.ts`
- Test: `src/shared/lib/__tests__/agentIdentity.test.ts`

**Interfaces:**
- Consumes: 无
- Produces:
  - `agentColorHex(agentId: string): string` — 返回固定 9 色 HEX
  - `getStatusLampClass(status: TaskStatusValue): string` — Tailwind class 字符串

- [ ] **Step 1: 写失败测试**

```typescript
// src/shared/lib/__tests__/agentIdentity.test.ts
import { describe, expect, it } from 'vitest';
import { agentColorHex, getStatusLampClass } from '../agentIdentity';

describe('agentColorHex', () => {
  it('returns same color for same agent_id', () => {
    expect(agentColorHex('coder')).toBe(agentColorHex('coder'));
  });

  it('returns different colors for different agent_ids (most cases)', () => {
    const colors = new Set(['coder', 'tester', 'researcher', 'writer'].map(agentColorHex));
    expect(colors.size).toBeGreaterThan(1);
  });

  it('returns valid 7-char HEX', () => {
    expect(agentColorHex('any-agent')).toMatch(/^#[0-9a-f]{6}$/i);
  });
});

describe('getStatusLampClass', () => {
  it('running includes animate-pulse and bg-warning', () => {
    const cls = getStatusLampClass('running');
    expect(cls).toContain('bg-warning');
    expect(cls).toContain('animate-pulse');
  });

  it('done maps to bg-success', () => {
    expect(getStatusLampClass('done')).toContain('bg-success');
  });

  it('failed maps to bg-error', () => {
    expect(getStatusLampClass('failed')).toContain('bg-error');
  });

  it('queued maps to bg-info', () => {
    expect(getStatusLampClass('queued')).toContain('bg-info');
  });

  it('cancelled/skipped map to bg-faint', () => {
    expect(getStatusLampClass('cancelled')).toContain('bg-faint');
    expect(getStatusLampClass('skipped')).toContain('bg-faint');
  });
});
```

- [ ] **Step 2: 跑测试确认失败**

```bash
npx vitest run src/shared/lib/__tests__/agentIdentity.test.ts
```

Expected: FAIL — module not found

- [ ] **Step 3: 写实现**

```typescript
// src/shared/lib/agentIdentity.ts
import type { TaskStatusValue } from '../api/types/chatAndEventTypes';

const AGENT_PALETTE = [
  '#3b82f6', // blue-500
  '#10b981', // emerald-500
  '#f59e0b', // amber-500
  '#8b5cf6', // violet-500
  '#06b6d4', // cyan-500
  '#ec4899', // pink-500
  '#14b8a6', // teal-500
  '#f97316', // orange-500
  '#6366f1', // indigo-500
] as const;

function fnv1a32(str: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

export function agentColorHex(agentId: string): string {
  const idx = fnv1a32(agentId) % AGENT_PALETTE.length;
  return AGENT_PALETTE[idx];
}

export function getStatusLampClass(status: TaskStatusValue): string {
  switch (status) {
    case 'running':
      return 'bg-warning animate-pulse';
    case 'done':
      return 'bg-success';
    case 'failed':
      return 'bg-error';
    case 'queued':
      return 'bg-info';
    case 'cancelled':
    case 'skipped':
      return 'bg-faint';
    default:
      return 'bg-faint';
  }
}
```

- [ ] **Step 4: 跑测试确认通过**

```bash
npx vitest run src/shared/lib/__tests__/agentIdentity.test.ts
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/shared/lib/agentIdentity.ts \
        src/shared/lib/__tests__/agentIdentity.test.ts
git commit -m "feat(ui): add agentIdentity with stable color palette and status lamp"
```

---

### Task 8: 前端 — 类型扩展（chatAndEventTypes.ts）

**Files:**
- Modify: `src/shared/api/types/chatAndEventTypes.ts:409,760`
- Modify: `architecture-baseline.json`（`chatAndEventTypes.ts: 963 → 975`）

**Interfaces:**
- Consumes: 无（类型定义）
- Produces: `WaveProgressEvent` 接口；`AgentEvent.state` 联合加 `'wave_progress'`；`preflight_phase` 类型加 `'scout_deep'`

- [ ] **Step 1: state 联合加 'wave_progress'**

在 state union 中加 `'wave_progress'`：

```typescript
// 修改前：
type AgentEventState = 'idle' | 'orch_preflight' | ... ;
// 修改后：
type AgentEventState = 'idle' | 'orch_preflight' | ... | 'wave_progress';
```

- [ ] **Step 2: 新增 WaveProgressEvent 接口**

在 `TaskStatusEvent` 等接口附近加：

```typescript
export interface WaveProgressEvent {
  state: 'wave_progress';
  wave_phase: 'started' | 'completed';
  wave_index: number;
  total_waves: number;
  task_ids: string[];
}
```

并把 `WaveProgressEvent` 加到 `AgentEvent` 联合类型中。

- [ ] **Step 3: preflight_phase 类型加 'scout_deep'**

找到 `preflight_phase?:` 字段（行 760 附近）：

```typescript
// 修改前：
preflight_phase?: 'clarify' | 'scout' | 'complexity_classify' | 'execution_mode_classify';
// 修改后：
preflight_phase?: 'clarify' | 'scout' | 'scout_deep' | 'complexity_classify' | 'execution_mode_classify';
```

- [ ] **Step 4: bump architecture-baseline.json**

```json
"src/shared/api/types/chatAndEventTypes.ts": 963,
→
"src/shared/api/types/chatAndEventTypes.ts": 975,
```

- [ ] **Step 5: 跑 typecheck 确认通过**

```bash
npx tsc --noEmit
```

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/shared/api/types/chatAndEventTypes.ts architecture-baseline.json
git commit -m "feat(types): add WaveProgressEvent and scout_deep to preflight_phase union"
```

---

### Task 9: 前端 — chatStreamStore 加 waveProgress 槽位

**Files:**
- Modify: `src/features/send-message/chatStreamStore.ts:141,321,396`
- Modify: `architecture-baseline.json`（`chatStreamStore.ts: 937 → 950`）

**Interfaces:**
- Consumes: `WaveProgressEvent`（Task 8）
- Produces:
  - `SessionStreamSlots.waveProgress: WaveProgressState | null`
  - `setWaveProgress(sessionId: string, progress: WaveProgressState | null)` action

- [ ] **Step 1: 新增 WaveProgressState 类型**

```typescript
export interface WaveProgressState {
  waveIndex: number;
  totalWaves: number;
  phase: 'started' | 'completed';
  taskIds: string[];
}
```

- [ ] **Step 2: SessionStreamSlots 加 waveProgress 字段**

```typescript
waveProgress: WaveProgressState | null;
```

- [ ] **Step 3: EMPTY_SLOTS 加默认值**

```typescript
waveProgress: null,
```

- [ ] **Step 4: 加 setWaveProgress action 声明与实现**

声明（行 396 附近）：

```typescript
setWaveProgress: (sessionId: string, progress: WaveProgressState | null) => void;
```

实现（行 685 附近）：

```typescript
setWaveProgress: (sessionId, progress) => {
  set((prev) => ({
    sessions: writeSlots(prev.sessions, sessionId, { waveProgress: progress }),
  }));
},
```

- [ ] **Step 5: bump architecture-baseline.json**

```json
"src/features/send-message/chatStreamStore.ts": 937,
→
"src/features/send-message/chatStreamStore.ts": 950,
```

- [ ] **Step 6: 跑 typecheck 确认通过**

```bash
npx tsc --noEmit
```

Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add src/features/send-message/chatStreamStore.ts architecture-baseline.json
git commit -m "feat(store): add waveProgress slot to session stream slots"
```

---

### Task 10: 前端 — orchestrationEvents 双键修复 + wave handler

**Files:**
- Modify: `src/features/send-message/orchestrationEvents.ts:42-45`
- Test: `src/features/send-message/__tests__/orchestrationEvents.test.ts`（追加）

**Interfaces:**
- Consumes: `WaveProgressEvent`（Task 8）；`setWaveProgress`（Task 9）
- Produces: `orch_preflight` 事件正确写入 preflightPhase；`wave_progress` 事件写入 waveProgress

- [ ] **Step 1: 写失败测试**

```typescript
it('orch_preflight with legacy "phase" key still updates preflightPhase', () => {
  ...
  applyOrchestrationEventToBoard(
    { state: 'orch_preflight', phase: 'clarify' } as any,
    'sess-1',
  );
  // 验证 store 中 preflightPhase 已设为 'clarify'
  ...
});

it('wave_progress event writes to waveProgress slot', () => {
  ...
  applyOrchestrationEventToBoard(
    { state: 'wave_progress', wave_phase: 'started', wave_index: 0,
      total_waves: 3, task_ids: ['t1'] } as any,
    'sess-1',
  );
  // 验证 store 中 waveProgress.waveIndex === 0, phase === 'started'
  ...
});
```

- [ ] **Step 2: 跑测试确认失败**

```bash
npx vitest run src/features/send-message/__tests__/orchestrationEvents.test.ts
```

Expected: FAIL

- [ ] **Step 3: 修复双键读 + 加 wave handler**

```typescript
// 修改前：
if (evt.state === 'orch_preflight' && evt.preflight_phase) {
  board.setPreflightPhase(sid, evt.preflight_phase);
  return true;
}

// 修改后：
if (evt.state === 'orch_preflight') {
  const phase = (evt as any).preflight_phase ?? (evt as any).phase;
  if (phase) {
    board.setPreflightPhase(sid, phase);
    return true;
  }
}
```

加 wave handler：

```typescript
if (evt.state === 'wave_progress') {
  board.setWaveProgress(sid, {
    waveIndex: (evt as any).wave_index,
    totalWaves: (evt as any).total_waves,
    phase: (evt as any).wave_phase,
    taskIds: (evt as any).task_ids ?? [],
  });
  return true;
}
```

- [ ] **Step 4: 跑测试确认通过**

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/features/send-message/orchestrationEvents.ts \
        src/features/send-message/__tests__/orchestrationEvents.test.ts
git commit -m "fix(orchestration): support legacy phase key and handle wave_progress events"
```

---

### Task 11: 前端 — WaveBar 组件

**Files:**
- Create: `src/widgets/chat/WaveBar.tsx`
- Test: `src/widgets/chat/__tests__/WaveBar.test.tsx`

**Interfaces:**
- Consumes: `useChatStreamStore` 的 `waveProgress` 槽位（Task 9）
- Produces: 显示"第 N/M 波 · 进行中/已完成"进度条

- [ ] **Step 1: 写失败测试**

```tsx
// src/widgets/chat/__tests__/WaveBar.test.tsx
// @vitest-environment jsdom
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { WaveBar } from '../WaveBar';

const SESSION = 'sess-1';

beforeEach(() => {
  useChatStreamStore.setState({ sessions: {} } as never);
});

describe('WaveBar', () => {
  it('waveProgress null → 不渲染', () => {
    const { container } = render(<WaveBar sessionId={SESSION} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('显示当前波次与总数', () => {
    useChatStreamStore.getState().setTaskBoard(SESSION, { runId: 'r1', plan: [], statuses: {} });
    useChatStreamStore.getState().setWaveProgress(SESSION, {
      waveIndex: 1, totalWaves: 3, phase: 'started', taskIds: ['t1'],
    });
    render(<WaveBar sessionId={SESSION} />);
    expect(screen.getByTestId('wave-bar')).toHaveTextContent('第 2 / 3 波');
  });

  it('completed 阶段显示「已完成」', () => {
    useChatStreamStore.getState().setTaskBoard(SESSION, { runId: 'r1', plan: [], statuses: {} });
    useChatStreamStore.getState().setWaveProgress(SESSION, {
      waveIndex: 0, totalWaves: 2, phase: 'completed', taskIds: ['t1'],
    });
    render(<WaveBar sessionId={SESSION} />);
    expect(screen.getByTestId('wave-bar')).toHaveTextContent('已完成');
  });
});
```

- [ ] **Step 2: 跑测试确认失败**

Expected: FAIL

- [ ] **Step 3: 写实现**

```tsx
// src/widgets/chat/WaveBar.tsx
import { selectSessionSlots, useChatStreamStore } from '../../features/send-message/chatStreamStore';

interface WaveBarProps {
  sessionId: string | null | undefined;
}

export function WaveBar({ sessionId }: WaveBarProps) {
  const waveProgress = useChatStreamStore((s) => selectSessionSlots(s, sessionId).waveProgress);

  if (!waveProgress) return null;

  const { waveIndex, totalWaves, phase } = waveProgress;
  const label = phase === 'completed' ? '已完成' : '进行中';

  return (
    <div
      data-testid="wave-bar"
      className="mx-auto max-w-3xl mb-1.5 px-3 py-1.5 rounded-radius-sm border border-border bg-bg-subtle text-ui-2xs leading-relaxed flex items-center gap-2"
    >
      <span className="text-text-muted">阶段</span>
      <span className="text-text-secondary font-medium">
        第 {waveIndex + 1} / {totalWaves} 波
      </span>
      <span className={`ml-auto ${phase === 'completed' ? 'text-success' : 'text-warning animate-pulse'}`}>
        {label}
      </span>
    </div>
  );
}
```

- [ ] **Step 4: 跑测试确认通过**

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/widgets/chat/WaveBar.tsx \
        src/widgets/chat/__tests__/WaveBar.test.tsx
git commit -m "feat(ui): add WaveBar component for wave progress visibility"
```

---

### Task 12: 前端 — SubagentLivePanel 加 agent dot

**Files:**
- Modify: `src/widgets/chat/SubagentLivePanel.tsx:60-67`
- Test: `src/widgets/chat/__tests__/SubagentLivePanel.test.tsx`（追加）

**Interfaces:**
- Consumes: `agentColorHex`（Task 7）
- Produces: 每行前缀由 `◐ [task_id · agent_id]` 改为 agent dot + 状态灯 + `agent_id`

- [ ] **Step 1: 写失败测试**

```tsx
it('每行渲染 agent dot，颜色由 agent_id 决定', () => {
  // seed taskBoard 使 rows.length > 0
  ...
  const dots = screen.getAllByTestId('agent-dot');
  expect(dots.length).toBeGreaterThan(0);
});
```

- [ ] **Step 2: 跑测试确认失败**

Expected: FAIL

- [ ] **Step 3: 修改 SubagentLivePanel.tsx**

```tsx
// import 区加：
import { clsx } from 'clsx';
import { agentColorHex, getStatusLampClass } from '../../shared/lib/agentIdentity';

// 行渲染（行 60-67 附近）改为：
{rows.map(({ item, live }) => (
  <li key={item.task_id} className="flex items-center gap-2 min-w-0">
    <span
      data-testid="agent-dot"
      className="w-2 h-2 rounded-full shrink-0"
      style={{ backgroundColor: agentColorHex(item.agent_id) }}
      aria-hidden="true"
    />
    <span
      className={clsx(
        'w-1.5 h-1.5 rounded-full shrink-0',
        getStatusLampClass(taskBoard.statuses[item.task_id]?.status ?? 'queued'),
      )}
      aria-hidden="true"
    />
    <span className="text-text-muted shrink-0">{item.agent_id}</span>
    <span className="text-text-secondary truncate">{live!.liveStep}</span>
  </li>
))}
```

> **注意**：保留原有的 filter（`status === 'running' && Boolean(live?.liveStep)`）不变。

- [ ] **Step 4: 跑测试确认通过**

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/widgets/chat/SubagentLivePanel.tsx \
        src/widgets/chat/__tests__/SubagentLivePanel.test.tsx
git commit -m "feat(ui): add agent dot and status lamp to SubagentLivePanel rows"
```

---

### Task 13: 前端 — RunSummaryPanel 加花名册 + agent dot

**Files:**
- Modify: `src/widgets/chat/RunSummaryPanel.tsx:41-50`
- Modify: `src/widgets/chat/__tests__/RunSummaryPanel.test.tsx:184`（扩展空壳测试）

**Interfaces:**
- Consumes: `agentColorHex`（Task 7）
- Produces: 运行结束后显示所有任务花名册（含 agent dot）；空壳守卫仍然生效

- [ ] **Step 1: 写失败测试**

```tsx
it('终态时列出所有任务（花名册）并附 agent dot', () => {
  seedBoard({
    plan: [
      { task_id: 't1', agent_id: 'coder', goal: '实现登录' },
      { task_id: 't2', agent_id: 'tester', goal: '补充测试' },
    ],
    statuses: {
      t1: { state: 'task_status', run_id: 'r1', task_id: 't1', status: 'done', agent_id: 'coder', goal: '实现登录', error: null, output_preview: null },
      t2: { state: 'task_status', run_id: 'r1', task_id: 't2', status: 'done', agent_id: 'tester', goal: '补充测试', error: null, output_preview: null },
    },
    progress: { total: 2, done: 2, running: 0, queued: 0, failed: 0, cancelled: 0 },
  });
  render(<RunSummaryPanel sessionId={SESSION} />);
  const roster = screen.getByTestId('run-summary-roster');
  expect(roster).toHaveTextContent('coder');
  expect(roster).toHaveTextContent('tester');
  expect(roster.querySelectorAll('[data-testid="agent-dot"]').length).toBe(2);
});

it('三个维度全空且无花名册时不渲染空壳（扩展）', () => {
  seedBoard();  // plan: [], statuses: {}
  const { container } = render(<RunSummaryPanel sessionId={SESSION} />);
  expect(container).toBeEmptyDOMElement();
});
```

- [ ] **Step 2: 跑测试确认失败**

Expected: FAIL

- [ ] **Step 3: 修改 RunSummaryPanel.tsx**

加 roster 计算（在 `fileCount` 之后）：

```tsx
import { clsx } from 'clsx';
import { agentColorHex, getStatusLampClass } from '../../shared/lib/agentIdentity';

const roster = taskBoard.plan.map((item) => ({
  item,
  status: taskBoard.statuses[item.task_id]?.status ?? 'queued',
}));
```

修改 empty guard（行 50 附近）：

```tsx
// 修改前：
if (!progress && failedTasks.length === 0 && fileCount === 0 && !changesError) return null;
// 修改后：
if (!progress && failedTasks.length === 0 && fileCount === 0 && !changesError && roster.length === 0) return null;
```

在 JSX 中 progress 区域下方加花名册：

```tsx
{roster.length > 0 ? (
  <div data-testid="run-summary-roster">
    <div className="mb-0.5 text-text-muted">任务清单</div>
    <ul className="space-y-0.5">
      {roster.map(({ item, status }) => (
        <li key={item.task_id} className="flex items-center gap-1.5">
          <span
            data-testid="agent-dot"
            className="w-2 h-2 rounded-full shrink-0"
            style={{ backgroundColor: agentColorHex(item.agent_id) }}
            aria-hidden="true"
          />
          <span className={clsx('w-1.5 h-1.5 rounded-full shrink-0', getStatusLampClass(status))} aria-hidden="true" />
          <span className="text-text-muted shrink-0">{item.agent_id}</span>
          <span className="text-text-secondary truncate">{item.goal}</span>
        </li>
      ))}
    </ul>
  </div>
) : null}
```

- [ ] **Step 4: 跑测试确认通过**

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/widgets/chat/RunSummaryPanel.tsx \
        src/widgets/chat/__tests__/RunSummaryPanel.test.tsx
git commit -m "feat(ui): add task roster with agent dots to RunSummaryPanel"
```

---

### Task 14: 前端 — PlanApprovalBar scout_deep 文案 + WaveBar 挂载

**Files:**
- Modify: `src/pages/chat/PlanApprovalBar.tsx:310-318`
- Modify: `src/pages/Chat.tsx:721`（WaveBar 挂载位置）

**Interfaces:**
- Consumes: `WaveBar`（Task 11）
- Produces: scout / scout_deep 文案区分；WaveBar 在 taskBoard 存在且运行中时显示

- [ ] **Step 1: 修改 PlanApprovalBar 的 preflight 文案**

找到行 310-318 的文案分支：

```tsx
// 修改前：
{preflightPhase === 'clarify' ? '正在准备澄清问题...'
  : preflightPhase === 'complexity_classify' ? '正在评估任务复杂度...'
  : preflightPhase === 'execution_mode_classify' ? '正在决定执行模式...'
  : '正在侦察收集事实...'}

// 修改后：
{preflightPhase === 'clarify' ? '正在准备澄清问题...'
  : preflightPhase === 'complexity_classify' ? '正在评估任务复杂度...'
  : preflightPhase === 'execution_mode_classify' ? '正在决定执行模式...'
  : preflightPhase === 'scout_deep' ? '正在深度侦察（检索外部来源）...'
  : '正在快速侦察收集事实...'}
```

- [ ] **Step 2: 在 Chat.tsx 挂载 WaveBar**

在 `SubagentLivePanel` 挂载点（行 721 附近）上方加：

```tsx
import { WaveBar } from '../widgets/chat/WaveBar';

// 在 SubagentLivePanel 上方挂载
{taskBoard && <WaveBar sessionId={currentSessionId} />}
```

- [ ] **Step 3: 跑 typecheck + 相关测试**

```bash
npx tsc --noEmit
npx vitest run src/pages/chat/__tests__/PlanApprovalBar.test.tsx
```

Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add src/pages/chat/PlanApprovalBar.tsx src/pages/Chat.tsx
git commit -m "feat(ui): differentiate scout/scout_deep copy and mount WaveBar in Chat"
```

---

### Task 15: 后端 — plan_preflight 接入 scout_facts 结构化

**Files:**
- Modify: `backend/orchestration/plan_preflight.py`（`scout_deep` 分支）

**Interfaces:**
- Consumes: `parse_scout_facts`（Task 2）
- Produces: `research_complete` 事件的 payload 中加 `facts: List[dict]` 字段

- [ ] **Step 1: 写失败测试**

在 `test_plan_preflight.py` 追加：

```python
def test_scout_deep_emits_structured_facts_in_research_complete(monkeypatch):
    """scout_deep 路径的 research_complete 事件应含结构化 facts 列表。"""
    ...
    research_events = [e for e in events if e.get("state") == "research_complete"]
    assert research_events, "expected research_complete event"
    evt = research_events[0]
    assert "facts" in evt
    assert isinstance(evt["facts"], list)
    if evt["facts"]:
        assert "confidence" in evt["facts"][0]
```

- [ ] **Step 2: 跑测试确认失败**

Expected: FAIL

- [ ] **Step 3: 在 scout_deep 分支加 parse**

找到 `scout_deep` 路径中构造 `research_complete` payload 的位置（行 258-320 附近），加：

```python
from backend.orchestration.scout_facts import parse_scout_facts

raw_report = ...  # 原有字符串
facts = parse_scout_facts(raw_report)
payload = {
    "state": "research_complete",
    "research_report": raw_report,
    "facts": [
        {"content": f.content, "confidence": f.confidence, "source": f.source}
        for f in facts
    ],
}
```

- [ ] **Step 4: 跑测试确认通过**

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/orchestration/plan_preflight.py \
        backend/tests/unit/test_plan_preflight.py
git commit -m "feat(orchestration): emit structured facts in research_complete events"
```

---

### Task 16: 全量跑测 + architecture ratchet 验证

**Files:** 无新建，只跑测

- [ ] **Step 1: 后端全量测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_wave_progress.py \
  backend/tests/unit/test_scout_facts.py \
  backend/tests/unit/test_session_reference.py \
  backend/tests/unit/test_plan_preflight.py \
  backend/tests/unit/test_chat_dispatcher.py \
  backend/tests/unit/test_planner.py \
  backend/tests/unit/test_architecture_ratchet.py \
  -v
```

Expected: 全 PASS

- [ ] **Step 2: 跑 py38 兼容性检查**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_py38_compat.py \
  backend/orchestration/wave_progress.py \
  backend/orchestration/scout_facts.py \
  backend/orchestration/session_reference.py
```

Expected: PASS

- [ ] **Step 3: 前端 typecheck**

```bash
npx tsc --noEmit
```

Expected: PASS

- [ ] **Step 4: 前端相关测试**

```bash
npx vitest run \
  src/shared/lib/__tests__/agentIdentity.test.ts \
  src/widgets/chat/__tests__/WaveBar.test.tsx \
  src/widgets/chat/__tests__/SubagentLivePanel.test.tsx \
  src/widgets/chat/__tests__/RunSummaryPanel.test.tsx \
  src/features/send-message/__tests__/orchestrationEvents.test.ts
```

Expected: 全 PASS

- [ ] **Step 5: Commit（如有 fixup）**

如所有测试均通过，无需 commit；如有 fixup，提交后 push。

---

## 实施顺序总览

```
Task 1 (wave_progress.py)        ─┐
Task 2 (scout_facts.py)          ─┤ 后端基础模块，可并行
Task 3 (session_reference.py)    ─┘
                                  ↓
Task 4 (preflight 双键 fix)       ← 无依赖，可独立做
Task 5 (dispatcher wave emit)    ← 依赖 Task 1
Task 6 (planner session refs)    ← 依赖 Task 3
Task 15 (scout_facts 接入)        ← 依赖 Task 2
                                  ↓
Task 7 (agentIdentity.ts)        ─┐
Task 8 (types)                   ─┤ 前端基础，可并行
                                  ↓
Task 9 (store waveProgress)      ← 依赖 Task 8
Task 10 (orchestrationEvents)    ← 依赖 Task 8 + 9
Task 11 (WaveBar)                ← 依赖 Task 9
Task 12 (SubagentLivePanel dot)  ← 依赖 Task 7
Task 13 (RunSummaryPanel roster) ← 依赖 Task 7
Task 14 (PlanApprovalBar + Chat) ← 依赖 Task 11
                                  ↓
Task 16 (全量验证)                ← 全部完成
```
