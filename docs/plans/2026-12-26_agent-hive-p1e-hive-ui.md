# Agent Hive P1-5：群协作页（/hive）前端 MVP 实施计划

**Goal:** 在桌面端提供「群协作」页：群列表 + 开群表单 + 群视图板（成员 / 任务板开始-完成-放回 / 发言 / 复核 / 收口 / 派活建议），经 IPC 调 `/api/v1/hive/rooms/*`。

**Files:**
- `electron/commandRoutes/hive.ts`（11 条 `hive_room_*` 命令）+ `electron/commandRoutes/index.ts` 聚合 + `electron/ipc-manifest.json` 再生（560 条）。
- `src/shared/api/hiveClient.ts`（类型 + `invoke` 封装）。
- `src/entities/hive/hiveRoomStore.ts`（Zustand 列表+详情+动作；`parseHiveSeats`）。
- `src/widgets/hive/HiveRoomBoard.tsx`（视图板纯展示组件）。
- `src/pages/HiveRooms.tsx` + `src/App.tsx` lazy/路由 `/hive` + `src/widgets/layout/Sidebar.tsx` 高级导航「群协作」（Hexagon 图标）。
- i18n：`locales/{zh,en}/hive.ts` 新词典（聚合进 `zh.ts`/`en.ts`）+ `chatAndSider` 的 `sidebar.nav.hive`（基线行数 +1 按棘轮协议更新 `architecture-baseline.json` 两条）。
- 测试：`src/entities/hive/__tests__/hiveRoomStore.test.ts`（7）、`src/pages/__tests__/HiveRooms.test.tsx`（5，含 parseHiveSeats）；顺修 `orchEventStream.test.ts` 的 `as const` 类型。

**Verify:** `npx vitest run`（hive 两测试 + navLabels.i18n + noNativeDialogs + tailwindPalette/tailwindBgTokens 守卫 + electron ipc-contract + i18n 套件）；`npm run typecheck`；`npx eslint` 新文件；`node scripts/architecture-check.mjs`。

- [x] IPC 命令路由 + manifest 再生（ipc-contract 通过）
- [x] hiveClient + hiveRoomStore + parseHiveSeats
- [x] HiveRoomBoard + HiveRooms 页 + App 路由 + Sidebar 导航
- [x] i18n zh/en 词典 + sidebar.nav.hive（navLabels 守卫通过）
- [x] 单测（store 7 例 + 页面 5 例）与守卫/类型检查通过
- [x] 收尾 commit/push/PR body
