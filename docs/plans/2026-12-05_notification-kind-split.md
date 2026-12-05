# 通知按 kind 拆分（off_peak 独立开关）— Phase 1 批次 2f

> 分支：`feat/notification-kind-split`（worktree `.worktrees/feat-notification-kind-split`，基于 `origin/main 0e05b641a`）
> 上位方案：任务系统优化建议 Phase 1 的"通知按 kind 拆分"收尾项。无迁移。

## 目标

`/scheduled/notifications/pending` 此前把 `off_peak_task` 混入 `background_tasks` 桶，用户无法单独静音闲时任务通知。本批次：

1. **后端**：drain 响应新增 `off_peak_tasks` 桶；`background_tasks` 不再包含 `off_peak_task`。
2. **Electron 偏好**：`NotificationPrefs` 增加 `offPeakTasks`（默认 true，缺失按开）——prefs JSON / 主进程内存态 / IPC get/set / 渲染层类型全链路。
3. **轮询门控**：`startSchedulerNotificationPoller` 新增逐项 `shouldNotify`；`off_peak_task` 走 `offPeakTasks` 开关，其余沿用 `backgroundTasks`；被跳过的条目仍回执（at-least-once 不回退）。
4. **设置页**：桌面通知卡片新增「闲时任务通知」开关（总开关关闭时禁用）。
5. **i18n**：zh/en 新增 label/desc。

## 实施步骤

- [x] T1 后端桶拆分 + 路由测试（`test_pending_notifications_splits_off_peak_tasks`）
- [x] T2 notificationPrefs 字段/默认值/读写
- [x] T3 main.ts 初始化/IPC/轮询 isEnabled + shouldNotify
- [x] T4 preload + electron-api 类型
- [x] T5 BasicTab 开关 + zh/en i18n
- [x] T6 测试：prefs 往返、七路收集、shouldNotify 跳过但回执、BasicTab 回归
- [x] T7 tsc/eslint/ruff/architecture 基线（main.ts 3830）

## 风险

- 旧版 prefs JSON 缺 `offPeakTasks` → 默认开启，不会静默静音。
- 全局 `enabled=false` 仍静音一切；后台与闲时开关可独立。
- 无迁移、无依赖变更；win7 直接 cherry-pick。
