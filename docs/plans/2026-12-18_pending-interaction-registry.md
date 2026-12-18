# 统一 Pending Interaction 注册表与倒计时（P2-2）

> 2026-12-18 · 第五轮对标（round5）剩余 P2 —— 「统一 pending interaction 注册表 + 倒计时」。
> 借鉴 ZCode `pendingInteractions` + `TaskInteractionBadge`（倒计时）、deepseek
> `SessionPendingInteraction`（approval/plan-review/question）、OpenCode
> `waitingApproval|waitingAnswer|waitingShell`；对齐后端 `WaitReason` 枚举。

## 背景与目标

现状：挂起交互散落在三处前端 store，且无可视倒计时：

- `usePermissionState.pendingBySession` —— `permission_request` 审批（有 `created_at`，无到期时间）；
- `useQuestionState.pendingBySession` —— `ask_user_question` 提问（timed 有 `expires_at`，普通阻塞无）；
- `useChatStreamStore` 每会话 `slots.stepConfirm` —— `awaiting_step_confirm` 步骤确认。

侧栏 `SessionItem` 只有一个脉冲圆点（`session-attention`）表示「有待办」，用户
不知道**在等谁、等多久**；`attentionCenter` 只有计数。

目标：新增前端纯模块把三类挂起归一为
`PendingInteraction{kind, id, sessionId, title, toolName?, risk?, createdAt,
autoResolveAt?, waitReason}`（`waitReason` 对齐后端 `WaitReason`：
approval / questionnaire / plan_confirm），提供倒计时与摘要；在**会话行徽章**
与 **composer 上方横幅**展示「数量 + 等待原因 + 倒计时」；后端
`ApprovalRequest.to_dict()` 透出 `expires_at`（created_at + timeout）供精确倒计时
（旧后端缺省时前端按 kind 默认 300s 回退）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/services/permission_gate.py` | `ApprovalRequest` 增 `expires_at: Optional[float] = None`；`create(..., timeout_secs=None)` 计算 `expires_at=created_at+timeout_secs`；`to_dict` 条件附 `expires_at` |
| `backend/core/legacy/agent.py` | `_build_approval_request` 传 `timeout_secs = self.approval_timeout if not None else DEFAULT_APPROVAL_TIMEOUT_S` |
| `src/shared/api/types/chatAndEventTypes.ts` | `PermissionRequest` 增 `expires_at?: number` |
| `src/features/pending-interaction/pendingInteractionRegistry.ts`（新） | 纯逻辑：`PendingInteraction` 类型；`interactionsFromPermissions` / `interactionsFromQuestions` / `interactionsFromStepConfirms` / `collectPendingInteractions`（排序）；`pendingInteractionWaitReason`（kind→WaitReason）；`resolveAutoResolveAtMs` / `interactionRemainingMs` / `formatInteractionCountdown`；`pendingInteractionSummary` |
| `src/features/pending-interaction/usePendingInteractions.ts`（新） | `useAllPendingInteractions()` / `useSessionPendingInteractions(sessionId)`（zustand 选择器 + memo，不新增拉取） |
| `src/widgets/chat/PendingInteractionBanner.tsx`（新） | composer 上方横幅：按 session 列出挂起交互（kind 标签 + 标题/工具名 + 倒计时，1s tick）；空则不渲染 |
| `src/widgets/session/SessionAttentionBadge.tsx`（新） | 会话行徽章：kind 图标/标签 + 倒计时文本；替换 SessionItem 现有纯圆点（保留 `session-attention` testid） |
| `src/widgets/session/SessionItem.tsx` | 注意力点改用 `SessionAttentionBadge` |
| `src/pages/Chat.tsx` | 在 `<ChatInput>` 上方渲染 `<PendingInteractionBanner sessionId={currentSessionId} />` |
| `src/shared/lib/i18n/locales/{zh,en}/workspaceAndTools.ts` | `pendingInteraction.*` 文案（kind 标签/摘要/倒计时前缀） |
| `docs/technical/236-pending-interaction-registry.md` + README | 技术章节（main §236；win7 按合并时现状顺延） |
| `architecture-baseline.json` | 新增长文件（如超阈值）与 agent.py 实值 |

## 数据与契约

- `PendingInteractionKind`：`approval` / `question` / `step_confirm`；
  `waitReason` 对齐后端 `WaitReason`：`approval` / `questionnaire` / `plan_confirm`。
- 倒计时：`autoResolveAt`（epoch 秒）优先；缺省按 kind 默认超时
  （approval 300s / question 300s）从 `createdAt` 推导；`step_confirm` 无
  createdAt（仅展示等待原因、无倒计时）。`formatInteractionCountdown(ms)` →
  `m:ss`（到零显示 `0:00`，不自动消失，等后端收口）。
- `PermissionRequest.expires_at?: number`（epoch 秒浮点；旧后端缺省 → 回退）。
- 不改事件面/后端 REST 契约（`ApprovalRequest.to_dict` 仅新增可选键）。

## 实施步骤

- [x] 步骤 1：后端 `ApprovalRequest.expires_at` + agent 传 `timeout_secs` + 单测。
- [x] 步骤 2：前端纯注册表模块 `pendingInteractionRegistry.ts` + 单测（三类来源归一 /
  排序 / waitReason / 倒计时推导与格式化 / 摘要）。
- [x] 步骤 3：`usePendingInteractions` hook + `PendingInteractionBanner` +
  `SessionAttentionBadge` + `Chat.tsx`/`SessionItem.tsx` 接线 + i18n + 组件测试。
- [ ] 步骤 4：文档 §236 + README + baseline；全量门禁（ruff / import-linter /
  py38 / tsc / eslint / prettier / vitest 定向 / architecture）；独立 subagent
  code review 并按发现修复。
- [ ] 步骤 5：main PR → CI 绿 → squash merge → win7 cherry-pick → CI 绿 → merge
  → 计划删除 docs PR 双分支 → 清理 → 更新记忆。

## 风险评估与依赖

- **兼容性**：`ApprovalRequest.expires_at` 可选默认 None（旧调用方/序列化不变）；
  前端 `PermissionRequest.expires_at?` 可选；三类 store 既有语义不变（不动
  `resolve` / `resolveOnStreamEnd`）。本改动只读 store 聚合，不新增网络请求。
- **性能**：倒计时 tick 仅在该会话存在挂起交互时启动（1s timer，unmount 清理）；
  selector 返回稳定引用（`pendingBySession` 对象 + memo）。
- **架构棘轮**：`agent.py` 与 `chatAndEventTypes.ts` 可能 +1~2 行（更新实值）；
  新组件/纯模块小文件。
- **py38**：后端仅增可选字段/参数。
- 依赖：无新表/无迁移。
