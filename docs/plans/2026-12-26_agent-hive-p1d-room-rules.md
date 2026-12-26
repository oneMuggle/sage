# Agent Hive P1-4：群协作规则补全（轮次预算 / 整体复核 / 座位会话延续） 实施计划

**Goal:** 补齐 dsh-Go 蜂巢三条核心规则的确定性实现：
1. **轮次预算 60**：每房间 `doing` 变更计一轮（接受态），达 `MAX_ROOM_ROUNDS=60` 且用户未说话 → `round_budget_exhausted`，`suggest_next` 停（对齐 dsh-Go BUDGET=60）；`say(by="user")` 清零。
2. **整体复核收口**：新增 `review` 事件（kind="review"，payload {seat_id, summary}）；`finished` 仅当「全部任务 done **且** 最近一次任务改动之后存在复核」（新任务/任务变更使复核作废）。`finish()` 不满足时返回视图 finished=False（工具/摘要给出提示）。
3. **座位会话延续**：`task(doing)` 事件可带 `dispatch_id`；投影在座位记 `last_dispatch_id`；`hive_room_dispatch_next` 若该座位上一次 dispatch 已完成 → 下一次派发带 `followup_of=<上次 dispatch id>`（继承子代理对话历史，同 run 内有效）。

**Files:**
- `backend/orchestration/hive/room_projection.py`：`MAX_ROOM_ROUNDS`；view 新字段 `rounds/round_budget/round_budget_exhausted/reviews/review_complete/review_event`；seats 条目 `last_dispatch_id`；`review` kind；finished 新门槛。
- `backend/orchestration/hive/room_scheduler.py`：`suggest_next` 在 `round_budget_exhausted` 时 None；新增 `no_offer_reason(view, offered=None, named=None) -> str`（finished/paused/round_budget_exhausted/no_ready_task/no_idle_seat/exhausted）。
- `backend/orchestration/hive/room_service.py`：`review(room_id, seat_id, summary, by=None)`；`change_task(..., dispatch_id=None)`。
- `backend/tools/hive_tools.py`：新增 `HiveRoomReviewTool`（`hive_room_review`，入 `HIVE_ROOM_TOOL_NAMES` 与 `_HIVE_TOOL_CLASSES`）；`next_offer`/`dispatch_next` 无 offer 时带 `reason`；`dispatch_next` 组 `dispatch_id=room-<tid>-<rev>`、座位延续带 `followup_of`；`finish` 未收口时带 `note`；`format_room_summary` 头部加 `轮次 rounds/60[｜已复核]`、预算满追加提示行。
- `backend/api/hive_routes.py`：`POST /{room_id}/review`（body {seat_id, summary}）。
- 测试：投影/调度/服务/工具/API 各自补例并更新既有 finish 相关断言（finish 前先 review）。

**Verify:** `cd backend && pytest tests/unit/orchestration/test_hive_* tests/unit/test_hive_* -q`；`ruff check .`；`architecture-check.mjs`；`check_silent_exceptions.py`。

- [x] 投影（rounds/review/seat last_dispatch）+ 投影测试
- [x] scheduler no_offer_reason + 测试
- [x] service review/dispatch_id + 测试（含 60 轮预算）
- [x] tools（review 工具 / reason / followup / finish note / summary 轮次）+ 测试
- [x] hive_routes review 端点 + API 测试
- [x] 收尾：全套回归 + ruff/棘轮/silent + commit/push/PR body
