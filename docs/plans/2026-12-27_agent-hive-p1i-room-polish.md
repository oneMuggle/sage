# Agent Hive P1-9：群协作体验收口（增量 events 端点 + 自动刷新 + 总览统计） 实施计划

**Goal:**
1. **增量 events API**：`GET /hive/rooms/{room_id}/events?after_event_id=eN` → `{"room_id","events","count"}`（feed 读口，after 之后增量）。
2. **群协作页自动刷新**：选中群后每 5s `refreshCurrent()`（`HIVE_ROOM_POLL_MS`，卸载/换群清理定时器）—— 盯 conductor 驱动中的群实时推进。
3. **总览统计条**：群列表上方「总览：进行中 N · 已暂停 N · 已收口 N」（由 rooms 列表计算）；行内 each 徽记。

**Files:** `room_service.events()` + `hive_routes` GET events；`HiveRooms.tsx` 轮询 effect + stats；`locales/{zh,en}/hive.ts` `hive.stats`；测试 API + 页面。

- [x] service `events` + API 端点 + 测试
- [x] 页面自动刷新 + 总览统计条 + i18n + 测试
- [x] 回归 + 门禁 + commit/push
