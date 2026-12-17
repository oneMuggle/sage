# 主进程统一通知协调器（P2-Z）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（调用展示 · 通知协调）。

## 1. 背景

第五轮四维对标（调用展示缺口 P1）：主进程现有 **4 条各自为政的 OS 通知路径**，
共享策略缺失：

| 路径 | 位置 | 现状 |
|------|------|------|
| outbox 轮询器（定时任务/待办/后台任务/目标/闲时/项目健康/编排 run） | `electron/schedulerNotifications.ts` → `orchNotifications.ts` | 无跨轮去重（ack 失败时 at-least-once 重投会重复弹）；不感知窗口焦点；恒定 `silent:false` |
| 会话完成通知（S8） | renderer `sessionNotify.ts` → `sage:session:notify` | 主进程 3s/会话节流 + 恒定 `silent:false`；父轮次 `done` 时即使后台子代理仍在跑也弹「已完成」 |
| 审批等待通知 | `ApprovalDialog.tsx` → `sage:notify:approval` | 窗口聚焦也弹；无去重键 |
| 管理员反馈回复 | `feedbackSyncer.onRepliesReceived` → main 内联 | 无去重键、不看焦点 |

对标参考：ZCode `desktopNotifications.ts`（`isAnyAppWindowFocused()` 抑制 + 3s
dedupe 窗口 + 按 status/requestId 取 dedupeKey）、OpenCode desktop notifications
（聚焦即不弹、按 tag 替换）、hermes `notification-ipc.ts`（主进程统一去重器
`createEventDeduper`、payload.silent）。

## 2. 目标

把 4 条路径收敛到主进程**单一协调器** `electron/notificationCoordinator.ts`：

1. **dedupeKey**：请求必须带幂等键，TTL 窗口（默认 30s，可按请求覆盖）内同键只
   展示一次 —— 修复 outbox at-least-once 重投重复弹窗，同时取代旧的
   `lastNotifyAtBySession` 3s 节流；
2. **win.isFocused()**：主窗口聚焦时抑制 OS 通知（用户在场，in-app 已可见；
   与 ZCode/OpenCode 一致）；个别请求可 `allowWhenFocused` 显式豁免（S8 会话
   通知保留 renderer 的"非当前会话/窗口不可见"判定语义）；
3. **子代理在跑抑制父完成通知**：`session_done` 请求携带 `activeSubagents`
   （renderer 从实时任务板 + run 目录聚合），>0 时抑制「已完成」通知（后台
   `dispatch_subagents(background=true)` 场景避免误导性完成提醒）；
4. **按 kind 声音档**：`urgent` / `normal` / `silent` 三档，按 kind 映射
   （审批等待/失败=urgent，完成/提醒=normal，摘要 digest/后台型=silent →
   Electron `silent: tier==='silent'`）。

## 3. 技术方案

### 3.1 新模块 `electron/notificationCoordinator.ts`（纯函数 + 注入，可单测）

```ts
export type NotificationSoundTier = 'urgent' | 'normal' | 'silent';

export interface NotificationRequest {
  kind: string;                 // 'session_done' / 'orch_run_awaiting_approval' / ...
  dedupeKey: string;            // 幂等键
  title: string;
  body?: string;
  sound?: NotificationSoundTier;       // 覆盖 kind 默认档
  dedupeWindowMs?: number;             // 覆盖默认 TTL
  activeSubagents?: number;            // session_done: >0 抑制
  allowWhenFocused?: boolean;          // 聚焦时不抑制（S8）
  onClick?: () => void;
}

export interface NotificationCoordinatorDeps {
  isSupported: () => boolean;
  isWindowFocused: () => boolean;
  display: (args: { title; body; silent; onClick? }) => void;
  now?: () => number;
  log?: (event, details?) => void;
}

export interface NotificationCoordinator {
  notify(req: NotificationRequest): { shown: boolean; reason?: 'unsupported' | 'dedupe' | 'focused' | 'subagents-running' };
  reset(): void;
}
```

判定顺序：`unsupported` → `dedupe`（记录/清理 TTL 键，含示例上限防膨胀）→
`subagents-running`（仅 `session_done` 且 `activeSubagents > 0`）→ `focused`
（`isWindowFocused()` 且非 `allowWhenFocused`）→ `display`。

`resolveSoundTier(kind)` 映射表 `KIND_SOUND_TIERS`（未知 kind 回退 `normal`）。

### 3.2 路径收敛（`electron/main.ts`）

- 启动期构造单例协调器（`isSupported: Notification.isSupported`、
  `isWindowFocused: mainWindow 存活且聚焦`、`display` 构造 `Notification` 并挂
  `onClick`）；
- outbox 轮询器 `notify: (item) => showPendingNotification(item, () => mainWindow, coordinator)`；
  `showPendingNotification` 改走协调器：`kind = status==='digest' ? 'digest' : item.kind`、
  `dedupeKey = outbox_id ? 'outbox:'+outbox_id : 'outbox:'+kind+':'+title`、点击深链
  回调原样保留；
- `sage:session:notify`：`kind = 'session_'+payload.kind('done'|'failed'|'approval')`、
  `dedupeKey = 'session:'+sid+':'+label`、`dedupeWindowMs = 3000`（沿用原节流口径）、
  `allowWhenFocused: true`、透传 `activeSubagents`；删除旧 `lastNotifyAtBySession`；
- `sage:notify:approval`：`kind='approval_request'`（urgent）、
  `dedupeKey = 'approval:'+requestId`（缺省回退 title+body）；
- 反馈回复：`kind='feedback_reply'`、`dedupeKey = 'feedback:'+conversationId`。

### 3.3 Renderer 侧（事实供给）

- `sessionNotify.ts`：`SessionNotifyPayload` 增 `kind?: 'done'|'failed'|'approval'`
  与 `activeSubagents?: number`；
- 新 `subagentActivity.ts`：`countRunningSubagents(sessionId)` 聚合
  「chatStreamStore 会话任务板 running/queued」与「run 目录该会话活跃 run 的
  running/queued/paused tasks」，取两者较大值（防双源重复计数）；
- `useChat.ts` `maybeNotify` 传 `kind`，`done` 时附 `activeSubagents`；
- `ApprovalDialog.tsx` 传 `requestId`；
- `electron/preload.ts` + `src/shared/types/electron-api.d.ts` 同步类型。

## 4. 实施步骤

- [x] 步骤 1：`electron/notificationCoordinator.ts` + 单测
- [x] 步骤 2：`orchNotifications.ts` 改走协调器 + 测试更新
- [x] 步骤 3：`main.ts` 四路收敛（含 preload/类型同步）
- [x] 步骤 4：renderer 侧 `subagentActivity` + `sessionNotify`/`useChat`/`ApprovalDialog`
- [x] 步骤 5：技术文档 §232（win7 编号）+ README 索引
- [ ] 步骤 6：全量相关测试 + typecheck + PR + win7 cherry-pick

## 5. 风险与依赖

- 行为变化：outbox 环境类通知在主窗口聚焦时不再弹（in-app 任务中心可见）；
  S8 会话通知经 `allowWhenFocused` 豁免保持不变；
- `win7` 分支同步：纯 Electron 主进程 + renderer TS，无 Python 侧改动，
  cherry-pick 无 py38 适配需求。
