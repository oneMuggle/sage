# 通知聚合与夜间静默 — Phase 2 批次 2d

> 分支：`feat/notification-quiet-digest`（worktree `.worktrees/feat-notification-quiet-digest`，
> 基于 `origin/main c0d479dc7`）
> 上位方案：`docs/plans/2026-12-04_task-system-correctness.md` §后续规划 Phase 2 的
> "通知聚合 / 静默"子集。per-kind 开关已在 Phase 1 批次 2f 完成。**无迁移**。

## 目标

1. **聚合**：同一轮轮询里同一 `kind` 的可见通知 ≥ `AGGREGATE_THRESHOLD=3` 条时，
   合成一条摘要通知（`📬 N 条{类别}通知` + 前 3 条标题），避免一次批量完成
   触发 N 条 OS 通知轰炸。阈值以下保持逐条推送（不改变既有手感）。
2. **夜间静默**：设置页新增「夜间静默（22:00–08:00）」开关（默认关）。
   静默窗口内的通知**不展示也不回执**——留在后端 outbox 里，窗口结束后
   自动补发（at-least-once 语义不变；与 per-kind 关闭的"跳过并回执"区分开）。
3. 轮询器拆两段门控：
   - `shouldDefer(item)`：静默窗口 → 不展示、不 ack（延后补发）；
   - `shouldNotify(item)`：kind 开关 → 不展示、但照常 ack（用户主动关闭）。

## 实施步骤

- [x] T1 `notificationPrefs`：`quietHoursEnabled`（默认 false）+ `isWithinQuietHours`
      （固定 22:00–08:00，可注入 now 便于单测）
- [x] T2 `schedulerNotifications`：`shouldDefer` 门控（延后条目不进 ack 集合）+
      `aggregateNotificationItems`（kind 分组、阈值 3、类别中文名映射）
- [x] T3 `main.ts`：prefs 初始化/读取/IPC 同步补字段；poller 注入
      `shouldDefer: () => isWithinQuietHours(...)`
- [x] T4 preload + `electron-api.d.ts`：get/set 类型补 `quietHoursEnabled`
- [x] T5 设置页：`<SettingRow anchor="notifications_quiet_hours">` 开关 +
      `settingsSearchEntries` 索引 + zh/en i18n
- [x] T6 测试：prefs 默认/解析/静默判定、poller 静默延后不 ack +
      聚合阈值、BasicTab 开关、搜索索引守卫
- [x] T7 验证：vitest 定向、`tsc --noEmit`、eslint、架构基线

## 风险

- 静默窗口内条目每 4s 被重复拉取（不 ack），后端 GET 始终返回同一批——
  属预期；窗口结束后一次投递并回执。
- 聚合只作用于 OS 通知展示；webhook/Slack 与 OS 通知共用同一"可见集合"
  （聚合后投递摘要，减少外部通道刷屏）。
- 聚合阈值 3 是单一常量，未做用户配置（YAGNI，后续有需求再加）。
- 无迁移、无依赖变更；win7 同款 frontend/electron 代码可直接 cherry-pick。
