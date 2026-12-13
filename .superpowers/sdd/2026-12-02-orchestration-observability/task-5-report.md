# Task 5 Report: emit wave_progress events at wave boundaries

## Status: DONE

## What changed

### `backend/orchestration/chat_dispatcher.py`
1. Added import: `from backend.orchestration.wave_progress import wave_completed_event, wave_started_event`
2. Added private method `_emit_wave(event)` — mirrors `_emit_task_status` best-effort enqueue pattern (no `await`, silent degradation on queue full/closed).
3. Modified wave loop:
   - Added `total_waves = len(waves)` before the loop
   - Changed `for wave in waves:` to `for wave_idx, wave in enumerate(waves):`
   - Emit `wave_started_event` before `asyncio.gather`
   - Emit `wave_completed_event` after `asyncio.gather`

### `backend/tests/unit/test_chat_dispatcher.py`
1. Added helpers: `_drain_events`, `_collect_task_status_events`, `_inject_plan`
2. Updated 3 existing tests (`test_dispatch_parallel_runs_and_pushes_statuses`, `test_dispatch_retry_exhausted_isolated`, `test_dispatch_lane_mirrored_with_retry_count`) to use `_collect_task_status_events(queue)` instead of `_collect_events(queue, N)`.
3. Added `test_dispatcher_emits_wave_progress_events` — drives a two-wave dispatch (t1 -> t2 dependency via `_inject_plan`) and asserts 4 wave events with correct phase/index sequence.

### `architecture-baseline.json`
- `backend/orchestration/chat_dispatcher.py`: 2418 -> 2432 (matches `scripts/architecture-check.mjs` `split('\n').length` counting)
- `backend/tests/unit/test_chat_dispatcher.py`: 1065 -> 1128

## RED -> GREEN evidence

**RED** (before implementation):
```
FAILED test_dispatcher_emits_wave_progress_events
AssertionError: expected 4 wave events, got 0
```

**GREEN** (after implementation):
```
44 passed, 61 warnings in 31.76s
```

## Verification results

| Check | Result |
|-------|--------|
| `pytest test_chat_dispatcher.py -q` | 44 passed |
| `node scripts/architecture-check.mjs` | All files within limits |
| `python scripts/check_py38_compat.py` (2 files) | 0 violations |

## Exact line counts

- `wc -l chat_dispatcher.py`: 2431 (architecture-check.mjs uses `split('\n').length` = 2432)
- `wc -l test_chat_dispatcher.py`: 1127 (architecture-check.mjs = 1128)
- Baseline updated to match the script's counting method (2432 / 1128).

## Concerns

1. **Topology test file (`test_chat_dispatcher_topology.py`) may break.** It uses `_collect_events(queue, 6)` and reads `e["status"]` — wave events lack `status`/`task_id` keys, causing `KeyError`. This file was not in the controller's Ruling A scope and the task constraints prohibit touching it. The controller's verification step only runs `test_chat_dispatcher.py`, not the topology test. **This test likely needs the same `_collect_task_status_events` treatment in a follow-up.**

---

## Fix round 1: extend wave-event filter to topology and timeout tests

The concern flagged above was confirmed load-bearing. The wave events interleaved into the queue broke tests in files beyond the original Ruling A scope.

### Files modified (commit 2)

1. **`backend/tests/unit/test_chat_dispatcher_topology.py`** — 4 tests fixed:
   - `test_dependent_task_starts_after_upstream_done`: replaced `_collect_events(queue, 6)` with `_collect_task_status_events(queue)`
   - `test_upstream_failure_cascades_without_running_downstream`: replaced `_drain_events(queue)` with `_collect_task_status_events(queue)`
   - `test_transitive_cascade_attributes_direct_upstream`: replaced `_drain_events(queue)` with `_collect_task_status_events(queue)`
   - `test_no_deps_batch_backward_compatible`: replaced `_collect_events(queue, 6)` with `_collect_task_status_events(queue)`
   - Removed unused `_collect_events` import.

2. **`backend/tests/unit/test_chat_dispatcher_timeout.py`** — 2 tests fixed:
   - `test_task_timeout_marks_failed`: replaced `_collect_events(queue, 3)` with `_collect_task_status_events(queue)`
   - `test_task_timeout_disabled_when_zero`: replaced `_collect_events(queue, 3)` with `_collect_task_status_events(queue)`
   - Import: swapped `_collect_events` → `_collect_task_status_events`.

### RED → GREEN evidence

**RED** (before fix, topology file only):
```
4 failed, 2 passed
KeyError: 'task_id'
```

**RED** (timeout file):
```
assert 'running' == 'failed'
(events list includes wave_progress at index 1)
```

**GREEN** (full sweep — 10 test files):
```
90 passed, 61 warnings in 81.57s
```

### Verification results (commit 2)

| Check | Result |
|-------|--------|
| `pytest` (10 files, 90 tests) | 90 passed |
| `node scripts/architecture-check.mjs` | All files within limits |
| `python scripts/check_py38_compat.py` (topology + timeout) | 0 violations |
