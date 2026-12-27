# 主进程统一通知协调器（P2-Z）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（调用展示 · 通知协调）。

## 1. 背景

主进程此前有 **4 条各自为政的 OS 通知路径**，共享策略缺失：

| 路径 | 原位置 | 旧缺陷 |
|------|--------|--------|
| outbox 轮询器（定时任务/待办/后台任务/目标/闲时/项目健康/编排 run） | `schedulerNotifications.ts` → `orchNotifications.ts` | at-least-once 重投重复弹窗；不看窗口聚焦；恒定 `silent:false` |
| 会话完成通知（S8） | `sessionNotify.ts` → `sage:session:notify` | 仅 3s/会话节流；后台子代理仍在跑时也弹父「已完成」 |
| 审批等待通知 | `ApprovalDialog.tsx` → `sage:notify:approval` | 窗口聚焦也弹；无幂等键 |
| 管理员反馈回复 | `feedbackSyncer.onRepliesReceived` 内联 | 无幂等键、不看焦点 |

对标参考：ZCode `desktopNotifications.ts`（`isAnyAppWindowFocused()` 抑制 +
dedupe 窗口 + 按 status/requestId 取键）、OpenCode desktop notifications
（聚焦即不弹）、hermes `notification-ipc.ts`（主进程统一去重器
`createEventDeduper`）。

## 2. 协调器模块（`electron/notificationCoordinator.ts`）

纯函数 + 注入（`isSupported` / `isWindowFocused` / `display` / `now` /
`log`），不 import electron，可单测。`createNotificationCoordinator(deps)`
返回 `{ notify(req), reset() }`。

请求字段（`NotificationRequest`）：`kind`、`dedupeKey`、`title`、`body`、
`sound?`、`dedupeWindowMs?`、`activeSubagents?`、`allowWhenFocused?`、
`onClick?`。

**判定顺序**（返回 `{shown, reason?}`，reason ∈ `unsupported` / `dedupe` /
`subagents-running` / `focused`）：

1. `unsupported`：平台不支持 → 直接跳过（不占用去重键）；
2. `dedupe`：`dedupeKey` 在 TTL 窗口内已见过 → 抑制。默认 30s
   （`DEFAULT_DEDUPE_WINDOW_MS`），可 `dedupeWindowMs` 覆盖；记忆自清理 +
   上限 `MAX_DEDUPE_KEYS=200` 驱逐最旧键。**键在聚焦/子代理抑制之前占用** ——
   被抑制的事件同样不会在下一轮轮询里反复判定；
3. `subagents-running`：`SUBAGENT_SUPPRESSED_KINDS`（仅 `session_done`）且
   `activeSubagents > 0` → 抑制父完成通知（后台
   `dispatch_subagents(background=true)` 尚未收敛，弹「已完成」会误导）；
4. `focused`：`isWindowFocused()` 且未 `allowWhenFocused` → 抑制（用户在场，
   in-app 已可见；urgent 档同样抑制 —— 审批对话框为 in-app 全局模态）；
5. 展示：声音档 `sound ?? resolveSoundTier(kind)` → `silent = tier==='silent'`。

**声音档映射**（`KIND_SOUND_TIERS`，未知 kind 回退 `normal`）：

| 档位 | kind |
|------|------|
| urgent | `approval_request` / `orch_run_awaiting_approval` / `orch_run_failed` / `session_failed` |
| normal | `session_done` / `session_approval` / `orch_run_completed` / `orch_run_cancelled` / `scheduled_task` / `todo_reminder` / `goal` / `feedback_reply` |
| silent | `digest` / `background_task` / `off_peak_task` / `project_health` / `orch_run_updated` / `evolution_task` |

## 3. 四路收敛（`electron/main.ts`）

- 模块级单例 `notificationCoordinator`：`isWindowFocused` 取 `mainWindow`
  存活且聚焦；`display` 构造 `new Notification({title, body, silent})` 并挂
  `onClick`；`log` 走 `logger.warn`。
- **outbox 轮询器**：`notify: (item) => showPendingNotification(item, () => mainWindow, coordinator)`。
  `orchNotifications.ts` 只做"条目 → 请求"翻译：
  `resolveOutboxNotificationKind`（`status==='digest'` → `digest`，否则
  `item.kind ?? 'unknown'`）、`resolveOutboxDedupeKey`（有 `outbox_id` 用
  `outbox:<id>`，否则 `outbox:<kind>:<title>`）；带 `run_id` 的通知把点击深链
  （聚焦窗口 + 回发 `sage:event:orch-notify-click`）装进 `onClick`。
- **会话通知 `sage:session:notify`**：载荷增可选 `kind`（`done|failed|approval`）
  与 `activeSubagents`。`kind = session_<label>`、`dedupeKey =
  session:<sid>:<label>`、`dedupeWindowMs = 3000`（沿用旧节流口径）、
  `allowWhenFocused: true`（S8 语义：renderer 已按"非当前会话/窗口不可见"
  判定，主进程不重复聚焦抑制）；删除旧 `lastNotifyAtBySession` map。
- **审批通知 `sage:notify:approval`**：载荷增可选 `requestId`；
  `kind='approval_request'`（urgent）、`dedupeKey = approval:<requestId>`
  （缺省回退 title+body 拼接）。
- **反馈回复**：`kind='feedback_reply'`、`dedupeKey = feedback:<conversationId>`。

## 4. Renderer 事实供给

- `src/features/send-message/subagentActivity.ts`：
  `countRunningSubagents(sessionId)` 双源取较大值（防重复计数）—— ①
  `chatStreamStore` 本会话 `taskBoard.statuses` 中 `running/queued` 计数
  （流内实时）；② `runDirectoryStore` 该会话活跃 run 的
  `running/queued/paused` 任务数（跨会话兜底）。
- `useChat.ts` `maybeNotify`：传 `kind`；`done` 时附
  `activeSubagents: countRunningSubagents(sid)`。
- `ApprovalDialog.tsx`：`notifyApproval` 载荷带 `requestId:
  currentRequest.request_id`。
- `sessionNotify.ts` / `electron/preload.ts` /
  `src/shared/types/electron-api.d.ts` 同步可选字段（向后兼容旧载荷）。

## 5. 行为变化与测试

- outbox 环境类通知在主窗口聚焦时不再弹（in-app 任务中心/横幅可见；条目仍
  照常 ack）；outbox 重投在 30s 窗口内不重复弹。
- `session_done` 在会话仍有在跑子代理时被抑制；`session_failed` 等不受影响。
- S8 会话通知行为不变（`allowWhenFocused` 豁免）。
- 单测：`electron/__tests__/notificationCoordinator.test.ts`（18）、
  `electron/__tests__/orchNotifications.test.ts`（11，改走真实协调器）、
  `src/features/send-message/__tests__/subagentActivity.test.ts`（4）；
  `ApprovalDialog.notify.test.tsx` 断言补 `requestId`。
