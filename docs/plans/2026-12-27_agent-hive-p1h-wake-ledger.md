# Agent Hive P1-8：唤醒与未读（wake ledger + @定向唤醒 + 游标回滚） 实施计划

**Goal:** 把 dsh-Go 唤醒语义做成确定性账本并接通派发闭环：
1. **唤醒判定**（纯函数 `room_scheduler.pending_wakes(view, told)`）：座位 `told` 游标之后——
   - `by="user"` 的发言：`to` 非空唤醒 to 中座位；`to` 空唤醒全体座位（cause `user_say`）；
   - 任何人的定向发言（`to` 含该座位且发言人≠该座位）→ cause `mention`（@成员定向叫醒）；
   - Agent 对全员发言（`to` 空、`by != user`）**不叫醒**（并入下次唤醒正文）；
   - 未读 = 游标后对该座位可见（`to` 空或含自己，且非自己发）的消息数；>12 条时唤醒正文标「…省略 N 条」（UNREAD_OMIT_THRESHOLD=12）。
2. **唤醒正文按最新群状态生成**（纯函数 `build_wake_text(view, seat_id, told_event_id)`）：标题/未读计数与省略/最近 ≤12 条发言/该座位当前可认领或指派的任务（ready 且 `for_seat` 空或=该座位）。
3. **游标持久化（v55）**：新表 `hive_seat_cursors(room_id, seat_id, told_event_id, updated_at)`；`HiveRoomService.wakes(room_id)` / `ack_wake(room_id, seat_id)`；API `GET /hive/rooms/{id}/wakes`、`POST /hive/rooms/{id}/wakes/{seat_id}/ack`。
4. **接通派发闭环**：`hive_room_dispatch_next` 成功（done）后自动 `ack_wake(seat)`（唤醒送达→推进游标）；trouble/error/conflict **不推进**（投递失败回滚本批未读）。新增 conductor 工具 `hive_room_wakes`（READ）查看待唤醒与正文。

**Files:**
- `backend/data/migrations/v55_hive_seat_cursors.py` + `runner.py` 注册（55）。
- `backend/orchestration/hive/room_scheduler.py`：`UNREAD_OMIT_THRESHOLD`、`pending_wakes`、`build_wake_text`。
- `backend/orchestration/hive/room_store.py`：`get_wake_cursors` / `set_wake_cursor`。
- `backend/orchestration/hive/room_service.py`：`wakes()` / `ack_wake()`。
- `backend/tools/hive_tools.py`：`HiveRoomWakesTool`（入 `HIVE_ROOM_TOOL_NAMES` / `_HIVE_TOOL_CLASSES`）。
- `backend/tools/hive_dispatch_tool.py`：done 后 ack。
- `backend/api/hive_routes.py`：wakes / ack 端点。
- 测试：scheduler（唤醒判定/省略/正文）、service+store（游标读写/ack）、tools（wakes 工具、dispatch 成功 ack / 失败不 ack）、API、迁移金标（v54→v55 同折行不增行）。

**Verify:** backend hive 套件 + `ruff check .` + `architecture-check.mjs` + `silent-exceptions`。

- [x] v55 迁移 + store 游标读写 + 金标
- [x] scheduler `pending_wakes` / `build_wake_text` + 测试
- [x] service `wakes`/`ack_wake` + API 端点 + 测试
- [x] `hive_room_wakes` 工具 + dispatch 成功 ack/失败回滚 + 测试
- [x] 收尾：回归 + lint/棘轮 + commit/push/PR body + 记忆
