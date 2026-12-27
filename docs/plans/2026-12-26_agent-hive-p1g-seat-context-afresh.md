# Agent Hive P1-7：座位上下文延续（跨 run）+ afresh 重启语义 + UI each 勾选 实施计划

**Goal:** 补齐 M4c 的确定性简化版并润色前端：
1. **座位上下文延续（跨 run）**：`build_room_task_goal` 注入「座位在本群此前的产出」块 —— 取该座位最近 ≤3 个 done 且有 report.summary 的任务（来自事件投影，天然跨 run/进程），子代理可延续引用（不依赖 dispatcher 内存 `_states`/followup）。
2. **afresh 重启语义**：新事件 kind `afresh`（payload {seat_id, reason}）—— 投影清空该座位 `last_dispatch_id` 并记 `afresh_event`；此后该座位下一次 dispatch 的 goal 注入「【座位重启（afresh）】会话上下文丢失 + 群最近 ≤5 条发言」块重建上下文。`HiveRoomService.afresh(room_id, seat_id, reason="")` + `POST /hive/rooms/{id}/afresh`。
3. **UI each 勾选**：群协作页开群表单加「各想各的（each 模式）」复选框 → `hiveClient.openRoom({..., each})`。

**Files:**
- `backend/orchestration/hive/room_projection.py`：EVENT_KINDS + `afresh` kind；seat 字段 `afresh_event`；fold 清理 `last_dispatch_id`。
- `backend/orchestration/hive/room_service.py`：`afresh()`。
- `backend/tools/hive_dispatch_tool.py`：`build_room_task_goal` 两个新块（座位产出 / afresh 重建）。
- `backend/api/hive_routes.py`：`POST /{room_id}/afresh`。
- `src/pages/HiveRooms.tsx` + `src/entities/hive/hiveRoomStore.ts`（createRoom each 参数）+ `locales/{zh,en}/hive.ts`（`hive.createEach`）。
- 测试：投影（afresh 清 last_dispatch）、service（afresh 校验/语义）、tools（座位产出块、afresh goal 块）、API（afresh 端点）、页面（each 勾选生效）。

**Verify:** backend hive 套件 + `ruff check .` + `architecture-check.mjs` + `silent-exceptions`；frontend hive 两测试 + i18n 测试 + `npm run typecheck`。

- [x] 投影 `afresh` + 测试
- [x] service `afresh` + API 端点 + 测试
- [x] `build_room_task_goal` 座位产出块 + afresh 重建块 + 测试
- [x] UI each 复选框 + store/client 透传 + 测试 + i18n
- [x] 收尾：回归 + lint/类型/棘轮 + commit/push/PR body + 记忆
