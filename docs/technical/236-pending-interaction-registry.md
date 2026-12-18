# 统一 Pending Interaction 注册表与倒计时（P2-2）

> 2026-12-18 · 第五轮对标（round5）剩余 P2 —— 「统一 pending interaction 注册表 +
> 倒计时（与 wait_reason 对齐）」。借鉴 ZCode `pendingInteractions` +
> `TaskInteractionBadge`、deepseek `SessionPendingInteraction`、OpenCode
> `waitingApproval|waitingAnswer|waitingShell`。

## 1. 背景

挂起交互此前散落在三处前端 store，无可视倒计时：

- `usePermissionState.pendingBySession` —— `permission_request` 审批（有 `created_at`，无到期时间）；
- `useQuestionState.pendingBySession` —— `ask_user_question` 提问（timed 有 `expires_at`，普通阻塞无）；
- `useChatStreamStore` 每会话 `slots.stepConfirm` —— `awaiting_step_confirm` 步骤确认。

`SessionItem` 只有一个脉冲圆点（`session-attention`）表示「有待办」，用户不知道
「在等谁、等多久」；`attentionCenter` 只有计数。

## 2. 实现

### 2.1 后端：审批请求透出 `expires_at`

- `backend/services/permission_gate.py`：`ApprovalRequest` 增可选字段
  `expires_at: Optional[float] = None`（epoch 秒）；`ApprovalRequest.create(...,
  timeout_secs=None)` 计算 `expires_at = created_at + timeout_secs`；`to_dict()`
  仅在该字段非 None 时附键（旧契约不变）。
- `backend/core/legacy/agent.py`：`_build_approval_request` 传 `timeout_secs =
  self.approval_timeout if not None else DEFAULT_APPROVAL_TIMEOUT_S`。
- `backend/remote_mcp/approval.py`：`GateApprover` 的 `ApprovalRequest.create`
  同样传 `timeout_secs=self._timeout`（120s，与真实 gate 超时一致）。
- 前端 `PermissionRequest` 类型增 `expires_at?: number`。

### 2.2 前端纯注册表（`src/features/pending-interaction/pendingInteractionRegistry.ts`）

- `PendingInteraction{kind, id, sessionId, title, toolName?, risk?, createdAt,
  autoResolveAt?, waitReason}`；`kind ∈ approval | question | step_confirm`；
  `waitReason` 对齐后端 `WaitReason`：`approval` / `questionnaire` /
  `plan_confirm`（`pendingInteractionWaitReason(kind)`）。
- 来源映射：`interactionsFromPermissions`（id=request_id，title=message，
  toolName/risk，autoResolveAt=expires_at）、`interactionsFromQuestions`
  （title=question，autoResolveAt=expires_at）、`interactionsFromStepConfirms`
  （id=`${runId ?? sessionId}:${stepId}`，title=goal，createdAt=0 无倒计时）。
- `collectPendingInteractions(sources)`：三类来源汇总，按 kind 优先级
  （审批 > 提问 > 步骤确认）→ createdAt 升序 → id。
- 倒计时：`resolveAutoResolveAtMs`（载荷 `autoResolveAt` 优先；缺省按 kind 默认
  超时 300s 从 `createdAt` 推导；step_confirm / createdAt=0 → null）、
  `interactionRemainingMs(i, nowMs)`（≥0 clamp）、`formatInteractionCountdown(ms)`
  （`m:ss`，向上取整到秒；到零显示 `0:00`，不自动消失 —— 等后端收口）。
- `pendingInteractionKindLabelKey(kind)`（i18n 键）、
  `pendingInteractionCounts(list)`（total / 各 kind 计数）。

### 2.3 订阅层与 UI

- `usePendingInteractions.ts`：`useSessionPendingInteractions(sessionId)` /
  `useAllPendingInteractions()`（只读聚合现有 store，不新增拉取；
  `useStoreWithEqualityFn`（zustand/traditional）+ 自定义相等避免每条流增量重渲染
  与 dev 废弃警告）；`useInteractionNow(active)`（1s 时钟，unmount 清理）——
  inactive / 首次 active 翻转（effect 未跑）/ 计时漂移时直接返回实时 `Date.now()`
  （不闪现陈旧时间）；横幅与徽章只在存在 `remaining > 0` 的项时开启 tick
  （step_confirm / 已到 0:00 不空转重渲染）。
- `src/widgets/chat/PendingInteractionBanner.tsx`：composer 上方横幅（`Chat.tsx`
  在 `<ChatInput>` 前渲染）—— 逐条展示 kind 标签 + 副标题（approval 优先工具名）
  + 倒计时（`剩余 m:ss`）；空则不渲染；`role="status"`。
- `src/widgets/session/SessionAttentionBadge.tsx`：会话行徽章（替换 `SessionItem`
  原纯脉冲圆点，保留 `data-testid="session-attention"`）—— 脉冲点 + 倒计时文本
  （无倒计时时显示 kind 标签）；title 含 kind/倒计时。
- i18n zh/en 补 `pendingInteraction.kind.{approval,question,step_confirm}` /
  `pendingInteraction.countdownPrefix`。

## 3. 契约与常量

| 名称 | 值 |
|---|---|
| `PendingInteractionKind` | `approval` / `question` / `step_confirm` |
| `waitReason`（对齐 `WaitReason`） | `approval` / `questionnaire` / `plan_confirm` |
| `DEFAULT_APPROVAL_TIMEOUT_S` / `DEFAULT_QUESTION_TIMEOUT_S` | 300 / 300（秒，仅回退） |
| `PermissionRequest.expires_at?` | epoch 秒浮点（旧后端缺省 → 前端回退默认超时） |
| `formatInteractionCountdown` | `m:ss`（ceil 到秒；`0:00` 保持显示） |

## 4. 测试

- 后端：`test_permission_gate.py`（create timeouts → expires_at / to_dict 条件键）；
  `test_agent_approval_gate.py`（事件 payload 带 expires_at = created_at + 超时；
  自定义 `approval_timeout` 生效）。
- 前端：`pendingInteractionRegistry.test.ts`（三类映射/排序/waitReason/倒计时
  推导与格式化/计数）；`usePendingInteractions.test.tsx`（useAll 聚合/会话过滤/
  时钟 false→true 新鲜度）；`PendingInteractionBanner.test.tsx`（空不渲染/审批/
  提问/步骤确认无 tick/跨会话隔离/多交互排序/非 timed 回退 5:00/无工具名回退
  message/1s tick/卸载清定时器/挂载后到达用新时钟）；`SessionAttentionBadge.test.tsx`
  （同上 + 主项选择 approval 优先/跨会话 step_confirm 隔离）。

## 5. 风险与后续

- 纯只读聚合 + 可选字段：旧后端/旧 payload 兼容（`expires_at` 缺省回退 300s）。
- 倒计时 tick 仅在该会话存在挂起交互时启动；step_confirm 无 createdAt 不算倒计时。
- 后续（未做）：snooze / 自动处理策略（ZCode `TaskInteractionBadge` snooze）；
  `question` 非 timed 的精确 `expires_at`（当前回退默认 300s）；`useAllPendingInteractions`
  接入侧栏汇总（attentionCenter 计数已覆盖）。
