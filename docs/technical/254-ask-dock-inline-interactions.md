# 提问 Dock 与问答内联交互（QuestionDock / 问答留痕 / 超时泛化 / 总结收口）

> 2026-12-26 新增。对标 `/home/fz/project/agent`（deepseek-harness 的
> QuestionComposer + QuestionReplyView、opencode 的 SessionQuestionDock、
> openclaw 的 question dock、hermes 的时间线内联澄清卡、ZCode 的弹窗 +
> ask-question 专用渲染器）对 Sage 编排提问/总结交互的评估与优化落地。
> 分支 `feat/ask-dock-inline-summary`。

## 一、背景：现状四个缺口

| 现象                                                                                | 根因                                                                                            |
| ----------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| LLM 提问弹出全屏强模态（`fixed inset-0` 遮罩 + 抢焦点），遮住计划/任务/工具输出     | `QuestionDialog` 挂在 `App.tsx` 根部，任何页面都弹；思考「怎么答」所需的上下文全被盖住          |
| 对话流里 `ask_user_question` 走通用工具卡，**回答不留痕**（回放看不到当时选了什么） | 未注册专用渲染器；`agentStateToText('ask_user_question')` 返回 null（注释明说占位由模态框承载） |
| 子代理提问不显示来源；澄清预检 ≤3 题串行弹窗无进度                                  | `user_question.subagent` 已随事件下发但 UI 不渲染；`_clarify` 逐题发事件无批次信息              |
| 非 timed 提问超时（300s）后**没有**迟到回答通道；`final_summary` 落库但 UI 无展示   | late-answer handler 仅在 `req.timed` 时登记；`DirectoryRun.final_summary` 只进 OS 通知截 120 字 |

## 二、提问呈现分层（前端）

三个组件按职责分层，同一提问**只渲染一处**：

| 组件                                      | 位置                                                                     | 形态                                                   | 何时显示                                             |
| ----------------------------------------- | ------------------------------------------------------------------------ | ------------------------------------------------------ | ---------------------------------------------------- |
| `src/widgets/question/QuestionDock.tsx`   | Chat 页 composer 上方（`Chat.tsx` 挂在 `PendingInteractionBanner` 之前） | 非模态内嵌面板；可折叠为 slim 行                       | 当前会话有挂起提问（`pendingBySession[会话]`）       |
| `src/widgets/question/QuestionDialog.tsx` | 全局（`App.tsx` 挂载）                                                   | 右下角**非模态浮动卡**（无遮罩、不抢焦点）             | 有挂起提问且未被本会话 Dock 接管（非 Chat 页面兜底） |
| `src/widgets/question/QuestionForm.tsx`   | 两者共用                                                                 | 表单主体（选项/自定义/倒计时/过期 banner/快捷键/提交） | —                                                    |

- **数据源**：`useQuestionState.pendingBySession[sessionId]`（`questionForSession` 辅助函数），并发会话互不干扰。
- **Dock 登记**：`questionState.dockSessionId`（`setDockSession`，Dock 挂载/卸载时登记/清空）—— 全局 `QuestionDialog` 与 `PendingInteractionBanner` 都据此对「Dock 已接管的会话的 question」让位（`PendingInteractionBanner` 仍显示 approval / step_confirm）。
- **Escape 语义**：Dock 内 = 收起（折叠为 `question-dock-collapsed` slim 行，**不提交**）；浮动卡内 = 空提交（= 超时语义，旧行为保留）。新提问到达自动重新展开。
- **不再抢焦点**：旧模态的 `overlayRef.focus()` 已移除；非模态面板只有用户点击后才持有键盘焦点（1-9 / Enter / Esc 随之生效）。
- 提交语义不变：`invoke('questions_answer', {requestId, answers, custom})` → 无论成败 `resolveRequest(requestId)` 精确关闭（不波及并发会话/新到达提问）。

## 三、问答留痕：`AskQuestionRenderer`

`src/widgets/chat/toolRenderers/AskQuestionRenderer.tsx`，注册到 `resolveToolRenderer` 注册面（`REGISTRY['ask_user_question']`）：

- `parseAskAnswerResult(result)` 五态解析（对齐 `backend/tools/ask_user_tool.py::render_answer_result` 的文本契约）：
  - `result == null` → `pending`（等待回答）
  - `'用户已回答:'` 开头（`- <label>` 行 + 可选 `补充说明: ` 行）→ `answered`
  - 含 `用户未回答` → `unanswered`（按默认继续）
  - 含 `用户暂未回答` → `timed_out`（已转后台等待）
  - 其他 → `unknown`
- 行摘要给 verdict（`data-testid="ask-question-status"`）；展开为只读问答记录（`ask-question-record`，已选项高亮 `ask-answer-chosen-{i}` + 补充说明）。
- 数据只来自已落库的 `ToolCall`（args / result），**无新协议** —— 刷新/回放后问答记录仍在。

## 四、子代理来源 + 批量澄清进度

- **契约**（可选附加，旧载荷逐字不变）：
  - `QuestionRequest.batch_index / batch_total`（`question_gate.py`；`create()` 同名 kwargs；`to_dict()` 仅两者皆非 None 时附加）；前端 `UserQuestion` 类型镜像。
  - `user_question.subagent`（`subagent_events._on_question` 已下发 `{run_id, task_id, agent_id, goal}`）—— 前端类型补 `subagent?`。
- **呈现**（QuestionForm）：
  - `question-batch-progress` chip：`第 n/N 题`（仅 `batch_total > 1`）。
  - `question-subagent` 行：`来自子任务 {task_id} · {agent_id} — {goal}`。
- **接线**：`plan_preflight._clarify` 逐题带 `batch_index=idx, batch_total=len(batch)`。

## 五、超时 / 迟到回答泛化（所有提问）

- **后端**：
  - `UserQuestionGate.request` 超时分支：`if late_handler is not None:` 即登记迟到表（不再要求 `req.timed`）。非 timed 超时 `answered_by="timeout"` / 软结果 `UNANSWERED_RESULT_TEXT` 不变，但此后提交的答案走 late 分支 → `agent_deliveries` 账本（`kind=late_answer`，幂等键 `late-answer-{request_id}`）+ steering 注入 / 下轮补达。
  - `agent._await_question_answer`：对所有提问透传 `late_handler`（签名探测走原子路径；窄签名桩回退条件扩为 `answered_by in ("timed_out", "timeout")`）。
- **前端**：
  - `questionState.isKeptForLateAnswer`：timed 用载荷 `expires_at/late_expires_at`；非 timed 按 `created_at + DEFAULT_QUESTION_TIMEOUT_S(300)` 推导超时点、`+DEFAULT_LATE_WINDOW_S(300)` 迟到窗口（常量与 `question_gate` 对齐）。
  - `QuestionForm`：倒计时 / 过期 banner / 迟到窗口自动关闭对**所有**提问生效（`expires_at ?? created_at + 300`）。

## 六、运行总结收口

- `src/widgets/chat/RunSummaryPanel.tsx`：按 `taskBoard.runId` 从 `useRunDirectoryStore`（canonical `GET /api/v1/orch/runs/directory`，TaskCenterRuntimeHost 每 3s 轮询）取 `DirectoryRun.final_summary`，展开区顶部渲染「运行总结」段（`data-testid="run-summary-final"`）；空内容守卫纳入 `finalSummary`（仅有总结也渲染面板）。

## 七、常量速查

| 常量                                          | 值           | 位置                                                                                            |
| --------------------------------------------- | ------------ | ----------------------------------------------------------------------------------------------- |
| `DEFAULT_QUESTION_TIMEOUT_S`                  | 300          | `question_gate.py` / `src/entities/question/questionState.ts` / `pendingInteractionRegistry.ts` |
| `LATE_ANSWER_TTL_S` / `DEFAULT_LATE_WINDOW_S` | 300          | `question_gate.py` / `questionState.ts`                                                         |
| `DEFAULT_TIMED_ASK_TIMEOUT_S`                 | 120（5–600） | `ask_user_tool.py`（P2-X，未变）                                                                |
| `MAX_LATE_ENTRIES`                            | 64           | `question_gate.py`（未变）                                                                      |

## 八、边界与后续里程碑

- 审批/步骤确认 Dock 化见 §九；多题一次问卷面板见 §十；回答写回持久用户气泡见 §十一；隐藏宽限 + snooze 见 §十二（全部后续项均已落地）。
- **棘轮**：`architecture-baseline.json` 已按协议 bump `src/pages/Chat.tsx`(924)、`src/shared/api/types/chatAndEventTypes.ts`(1306)、`backend/orchestration/plan_preflight.py`(964)；`agent.py` 净缩 1 行。
- **测试**：`QuestionDock.test.tsx`（7）、`AskQuestionRenderer.test.tsx`（10）、`QuestionDialog.test.tsx`（37，含 6 新）、`questionState.test.ts`（+4）、`PendingInteractionBanner.test.tsx`（+2）、`RunSummaryPanel.test.tsx`（+3）、后端 `test_timed_ask.py`（26，含 3 新）、`test_plan_preflight_clarify_batch.py`（1）。

## 九、审批 / 步骤确认 Dock 化（2026-12-26 续）

承接二~五节的提问内联化，把剩余两类挂起交互也移出模态：

| 交互     | 旧形态                                         | 现形态                                                                                     |
| -------- | ---------------------------------------------- | ------------------------------------------------------------------------------------------ |
| 工具审批 | 全局全屏模态 `ApprovalDialog`（遮罩 + 抢焦点） | Chat 页 composer 上方 `ApprovalDock`（非模态）；全局 `ApprovalDialog` 降级右下角浮动兜底卡 |
| 步骤确认 | `StepConfirmDialog` fixed 全屏遮罩             | Chat 页 composer 上方内联面板（去遮罩，`step-confirm-dialog` testid 不变）                 |

- **ApprovalForm 抽取**（`src/widgets/permission/ApprovalForm.tsx`）：双宿主共用；`escapeBehavior` 参数 —— 浮动卡 `'deny'`（旧语义：Esc=拒绝）、Dock `'ignore'`（**Esc 不决定**，审批是安全决定，误按不应替用户拒绝）；Ctrl/Cmd+Enter=允许不变；去掉抢焦点与 `data-autofocus-overlay`。
- **dockSessionId 防双显**（`permissionState`，同 questionState 模式）：`ApprovalDock` 挂载登记会话，全局 `ApprovalDialog` 本会话让位；`permissionForSession` 按会话取数。
- **OS 通知**（`notifyApproval`）保留在全局 `ApprovalDialog` effect（Dock 不重复发；让位时照常触发）。
- **testid 兼容**：Dock 与浮动卡的内层卡片都带 `permission-approval-dialog`（E2E `permission.spec.ts` 选择器不变）；Dock 外层 `approval-dock`。
- **PendingInteractionBanner 不改**：审批行保留（提供「剩余 m:ss」倒计时 —— ApprovalForm 无倒计时）。
- **Chat.tsx** 挂载顺序 `ApprovalDock` → `QuestionDock` → `PendingInteractionBanner`（审批 > 提问优先级）；棘轮 bump `src/pages/Chat.tsx` 924→926。
- 测试：`ApprovalDock.test.tsx`（8）、`ApprovalDialog.test.tsx` +2（让位）、`permissionState.test.ts` +3、`StepConfirmDialog.test.tsx` +1。

## 十、多题一次问卷面板（2026-12-26 续）

澄清预检（`plan_preflight._clarify`）从「发一题 → 等一题 → 再发下一题」改为**一次问卷**：

- **后端**：`_clarify` 创建全部 `QuestionRequest`（带 `batch_index/batch_total`）→ 逐条 emit `ask_user_question` → `asyncio.gather(gate.request(req, timeout))` 并发等待（每请求独立超时 fail-open；entry 归类逻辑不变；兼容 py38 —— 不用 `zip(strict=)`）。
- **前端 store**：`questionState.batchBySession`（`batchForSession` 取值）—— 仅 `batch_total>1` 的载荷按 `request_id` 去重、按 `batch_index` 排序积累；`resolve`/`resolveOnStreamEnd`/`resolveRequest` 同步清理批次（既有单题路径零改动）。
- **新组件 `QuestionnairePanel`**（`src/widgets/question/QuestionnairePanel.tsx`）：单面板 stepper —— 第 n/N 题 + 进度点、上一题/下一题、草稿按题保留（selected/custom）、末题「提交全部」；提交对每题调一次既有 `questions_answer`（未作答题空答案 = skipped 语义，与单题 Escape 一致），全部 invoke 完成后统一 `resolveRequest`。
- **宿主**：`QuestionDock`（`batch` 长度 >1 → `question-questionnaire`，不做 slim 折叠）；浮动 `QuestionDialog` 同分支（`question-dialog`）。
- **测试**：后端 `test_clarify_emits_all_questions_before_awaiting_answers`（waiter 仅在两条事件均已发射且 gate 同时挂起 ≥2 时应答 —— 旧串行实现必超时失败）；前端 `QuestionnairePanel.test.tsx`（3）、`questionState.test.ts` +5、`QuestionDock` +1、`QuestionDialog` +1。
- **棘轮 bump**：`backend/orchestration/plan_preflight.py` 964→973。

## 十一、回答写回持久用户气泡（2026-12-27 续）

用户对 `ask_user_question` 的作答除工具卡内只读记录（§三 AskQuestionRenderer）外，再在对话流呈现一条右对齐「用户回复」气泡（对齐 deepseek-harness `QuestionReplyView`）：

- **前端派生、零后端改动**：数据源是已落库的 `ToolCall`（`args.question` + `result` 文本，复用 `parseAskAnswerResult`）—— 刷新/回放自然持久；**不**在后端 messages 表插入 user message（消息表即 LLM 历史，插入会重复注入答案）。
- **`QuestionReplyBubbles`**（`src/widgets/chat/QuestionReplyBubble.tsx`）：过滤 `ask_user_question` 且 `status === 'answered'` 的调用；每条渲染 `question-reply-bubble`（头行 `回复提问` + 问题 truncate/title 全文；`question-reply-answers` 已选（`、` 连接）；`question-reply-custom` 补充）。未答/超时/转后台不渲染（走工具卡 verdict）。
- **挂载**：`Message.tsx` 工具卡区块之后、正文气泡之前；棘轮 bump `Message.tsx` 1006→1010。
- **i18n**：`question.reply.label/selected/custom`（zh/en）。
- **测试**：`QuestionReplyBubble.test.tsx`（6：单选+补充 / 多选保序 / 仅自定义 / pending·未答·超时不渲染 / 非 ask 忽略 / 多条）+ `Message.questionReply.test.tsx`（3 集成）。

## 十二、隐藏宽限 + snooze（2026-12-27 续，ZCode 模式）

提问到达后的自动继续从「立即可见倒计时 → 300s 收口」升级为 ZCode 语义：`0–60s 隐藏宽限（仅静态提示）→ 60–300s 可见倒计时 → ≥300s 自动收口`；**用户首次有效操作 → snooze（暂缓自动超时）**。

- **后端**（`question_gate.py` + `question_routes.py`）：
  - `UserQuestionGate.request` 改 `asyncio.wait` 循环（不取消 future，超时醒来重判）；`_snoozed: Set[str]` + `snooze(request_id) -> bool`（仅对挂起请求生效）
  - snooze 后跳过剩余超时继续等应答；**`SNOOZE_HARD_CAP_S=1800` 硬上限**（防「点了一下就走开」挂死，到上限按原超时语义收口 fail-open）；py38 兼容（`asyncio.wait` 传 future 集合）
  - `POST /api/v1/questions/{request_id}/snooze`（无 body；HTTP 恒 200 + ok；`unknown_or_expired` / `question_gate_not_initialized`）
- **Electron**：`questions_snooze` command route（POST + url-encode requestId，无 body）+ `electron/ipc-manifest.json` 重生成（561 命令）+ demo handler。
- **前端**：
  - `questionState`：`QUESTION_HIDDEN_GRACE_S=60` 常量；`snoozedIds: Record<string,true>` + `markSnoozed`（幂等；resolve/resolveRequest/resolveOnStreamEnd 清理）
  - `pendingInteractionRegistry.displayRemainingMs(interaction, nowMs, snoozedIds)`：question 项在宽限期内或已 snooze → null（不显示倒计时）；Banner（含 ticking）与 `SessionAttentionBadge` 统一用之（宽限期徽章只显示静态 kind 标签）
  - `QuestionForm`：宽限内隐藏倒计时；外层 `onMouseDown` / `onKeyDown` → `maybeSnooze()`（乐观 markSnoozed 去重 + `invoke('questions_snooze', {requestId})` 失败静默）；snoozed 后隐藏过期 banner、不再按迟到窗口自动关闭
- **测试**：后端 +6（snooze 延后超时直到 answer / 未知返回 False / 硬上限 0.2s 收口 / 路由 ok·unknown·未初始化）；前端新增宽限隐藏/过期显示/首次交互 snooze 且去重/banner 宽限与 snoozed/attention badge/store 清理用例，并适配既有倒计时断言（`created_at` 调至 now-61、键事断言放宽为「不得 questions_answer」、beforeEach 补 snoozedIds 重置）；bump `electron/__tests__/commands.test.ts` 1527 / `demoOfficeAndSystemHandlers.ts` 857。
