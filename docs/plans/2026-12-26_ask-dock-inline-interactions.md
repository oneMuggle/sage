# 编排提问/总结交互内联化（QuestionDock + 问答留痕 + 超时泛化 + 总结收口）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 Sage 编排中的 LLM 提问从「全局强模态框」改为「composer 上方非模态 Dock（对话流不打断）」，为问答补上对话流留痕，把超时/迟到回答机制泛化到所有提问，并把运行总结（final_summary）落到运行摘要面板。

**Architecture:** 前端把 `QuestionDialog` 的表单主体抽成 `QuestionForm`，在 Chat 页由 `QuestionDock` 内嵌在 composer 上方渲染（Escape=收起不提交）；全局 `QuestionDialog` 降级为右下角非模态浮动卡（仅展示未被 Chat Dock 接管的提问），`PendingInteractionBanner` 对已由 Dock 接管的 question 让位避免双显。新增 `AskQuestionRenderer` 注册到既有 `resolveToolRenderer` 注册面，让 `ask_user_question` 在对话流里持久展示问答记录（数据来自已落库的 args/result，无新协议）。后端把 P2-X 的 late-answer handler 从「仅 timed」泛化为所有提问超时都登记（迟到回答统一走已有账本+steering 通道），并给澄清预检的连环提问加 `batch_index/batch_total` 进度字段。`RunSummaryPanel` 增加 `final_summary` 展示（数据来自 `useRunDirectoryStore` 的 `DirectoryRun.final_summary`）。

**Tech Stack:** React + zustand + vitest（前端）；FastAPI + asyncio + pytest（后端，conda 环境 `sage-backend`）。

**Spec（背景与方案摘要，源自 2026-12-26 对标调研）：**

- 对标 `/home/fz/project/agent` 下 deepseek-harness / opencode / openclaw（composer Dock / 接管，非模态，回答留痕）、ZCode（模态 + 自动继续）、hermes（时间线内联澄清卡）。
- 现状问题：① `QuestionDialog` 是 `App.tsx` 挂载的全屏强模态（抢焦点、遮上下文）；② 对话流里 `ask_user_question` 无专用渲染（回答不留痕，回放看不到选了什么）；③ 子代理提问不显示来源；④ 澄清多题串行无进度；⑤ 非 timed 提问超时（300s）后**没有**迟到回答通道；⑥ `final_summary` 落库但 UI 无展示。
- 本次不做（后续里程碑）：审批/步骤确认 Dock 化（ApprovalDialog/StepConfirmDialog 保持模态）、多题一次问卷面板、回答写回为持久用户气泡、ZCode 式隐藏宽限 + snooze。

## Global Constraints

- 后端任何 Python 运行/测试必须用 `/home/fz/anaconda3/envs/sage-backend/bin/python`（在 worktree 目录下执行）。
- **架构棘轮**（`scripts/architecture-check.mjs`）：`architecture-baseline.json` 中已登记的文件**只能持平或缩小行数**（除非同步 bump 该文件自己的基线条目）。涉及：`src/pages/Chat.tsx`(921)、`src/shared/api/types/chatAndEventTypes.ts`(1296)、`backend/orchestration/plan_preflight.py`(961)、`backend/core/legacy/agent.py`(5331)、`src/widgets/chat/Message.tsx`(1006，本计划不改)。新文件 ≤800 行。
- 后端 Python 3.8 兼容（release/win7 分支共用）：用 `isinstance(x, (int, float))` 元组形式（带 `# noqa: UP038`），不用 `X | Y` 联合类型注解。
- 前端 snake_case 字段（`batch_index` / `subagent` 等）与后端 `to_dict()` 契约逐字一致；i18n 词条 zh/en 同步（`src/shared/lib/i18n/locales/{zh,en}/settingsAndModels.ts` 的 `question.*` 段）。
- 不新增后端 REST 端点、不改 `question_routes` 契约；`QuestionRequest.to_dict()` 新增字段全部是**可选附加**（旧载荷逐字不变）。
- 前端测试：`npx vitest run <file>`；类型检查 `npx tsc --noEmit`。后端测试：`/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/<file> -x -q`。
- 每个 Task 完成即 commit（conventional commits，无 attribution 尾注）。

---

### Task 1: QuestionDock（composer 非模态提问面板）+ QuestionForm 抽取

**Files:**

- Create: `src/widgets/question/QuestionForm.tsx`
- Create: `src/widgets/question/QuestionDock.tsx`
- Create: `src/widgets/question/__tests__/QuestionDock.test.tsx`
- Modify: `src/widgets/question/QuestionDialog.tsx`（降级为右下角非模态浮动卡，复用 QuestionForm）
- Modify: `src/entities/question/questionState.ts`（新增 `dockSessionId` / `setDockSession` / `questionForSession`；删除 L91-92 重复不可达 `return`）
- Modify: `src/entities/question/__tests__/questionState.test.ts`（补 dockSession 测试）
- Modify: `src/pages/Chat.tsx`（`<QuestionDock sessionId={currentSessionId} />` 挂在 `<PendingInteractionBanner>` 之前，+1 行 → bump `architecture-baseline.json` 中 Chat.tsx 条目）
- Modify: `src/widgets/chat/PendingInteractionBanner.tsx`（Dock 已接管当前会话的 question 时过滤掉该问项，避免双显）
- Modify: `src/widgets/question/index.ts`（导出 QuestionDock / QuestionForm）
- Modify: `src/shared/lib/i18n/locales/{zh,en}/settingsAndModels.ts`（`question.dock.*` 词条）

**Interfaces:**

- `questionState` 新增：
  ```ts
  dockSessionId: string | null;
  setDockSession: (sessionId: string | null) => void;
  export function questionForSession(
    state: Pick<QuestionState, 'pendingBySession'>,
    sessionId: string | null | undefined,
  ): PendingUserQuestion | null; // pendingBySession[sessionId ?? '__global__'] ?? null
  ```
- `QuestionForm` props：
  ```ts
  interface QuestionFormProps {
    question: PendingUserQuestion;
    /** Escape 行为：'skip'=空提交超时语义（浮动卡/旧行为，默认）；'collapse'=收起不提交（Dock 用） */
    escapeBehavior?: 'skip' | 'collapse';
    onCollapse?: () => void;
    /** 外层定位容器 class（浮动卡 fixed 定位 / Dock 空串） */
    outerClassName?: string;
    /** 内层卡片 class */
    cardClassName?: string;
    /** 内层卡片 testid，默认 'question-dialog' */
    testId?: string;
    /** 内层卡片 role，默认 'dialog' */
    role?: 'dialog' | 'region';
    /** 标题行右侧附加按钮（Dock 传收起按钮） */
    headerActions?: React.ReactNode;
  }
  ```
  两层 DOM：`<div className={outerClassName} onKeyDown={onKeyDown}>`（外层持有 keydown，兼容既有测试对 `question-dialog` 及其 parentElement 触发键盘事件的写法）→ `<div role data-testid aria-label={t('question.title')} className={cardClassName}>…原对话框全部内容…</div>`。
- `QuestionDock`：`({ sessionId }: { sessionId: string | null | undefined })`；挂载时 `setDockSession(sessionId)`、卸载清 null；无该会话提问 → null；折叠态渲染 slim 行（`question-dock-collapsed`，含问题文本 + `question-dock-expand` 按钮）；展开态 `<QuestionForm … escapeBehavior="collapse" testId="question-dock" role="region" headerActions={收起按钮 data-testid="question-dock-collapse"}>`。
- `QuestionDialog`：保持导出 `QuestionDialog` / `formatQuestionDialogMarkdown` / `formatQuestionDialogJson` / `QuestionDialogSnapshot`；`currentQuestion` 为空或 `dockSessionId != null && currentQuestion.session_id === dockSessionId`（已被本会话 Dock 接管）时返回 null；否则渲染右下角浮动 `QuestionForm`（`fixed bottom-4 right-4 z-50 w-full max-w-sm`，无遮罩、**不抢焦点**、`escapeBehavior='skip'`）。
- `PendingInteractionBanner`：`const dockSessionId = useQuestionState((s) => s.dockSessionId);`，对 `interactions` 过滤 `!(item.kind === 'question' && dockSessionId != null && (item.sessionId ?? null) === (sessionId ?? null))`。

**行为变化（有意）：** 新提问到达不再自动弹模态、不再抢焦点；表单仅显示在 composer 上方 Dock，用户点击后键盘快捷键才生效。Escape 语义：Dock 内 = 收起（不提交）；浮动卡内 = 跳过（空提交，旧语义，测试兼容）。

- [x] Step 1: 在 `questionState.ts` 加 `dockSessionId` + `setDockSession` + `questionForSession`，删重复 return；在 `questionState.test.ts` 补测试（默认 null / set 后可读 / 与 pendingBySession 互不影响）。
- [x] Step 2: 创建 `QuestionForm.tsx`（把 QuestionDialog 的 selected/custom/submitting/倒计时/过期/迟到窗口/键盘/提交逻辑整体搬入；重置逻辑按 request_id；**去掉** `overlayRef.focus()` 抢焦点）。
- [x] Step 3: 重写 `QuestionDialog.tsx` 为浮动卡（复用 QuestionForm）；保持既有 30 个测试全绿。
- [x] Step 4: 创建 `QuestionDock.tsx` + `QuestionDock.test.tsx`（展开渲染表单 / 提交调用 questions_answer / 收起为 slim 行且 Escape 不提交 / 会话无提问不渲染 / dockSessionId 注册与清理）。
- [x] Step 5: `PendingInteractionBanner` 过滤逻辑 + 补一条测试（dockSessionId === session 时 question 项被过滤，approval 仍在）。
- [x] Step 6: `Chat.tsx` 挂 `<QuestionDock sessionId={currentSessionId} />`；bump `architecture-baseline.json` Chat.tsx 条目；`index.ts` 导出；i18n 词条 zh/en。
- [x] Step 7: `npx vitest run src/widgets/question src/entities/question src/widgets/chat/__tests__/PendingInteractionBanner.test.tsx` + `npx tsc --noEmit` + `node scripts/architecture-check.mjs`，全绿后 commit：`feat(ui): 提问改为 composer 非模态 Dock，全局模态降级为浮动兜底`。

---

### Task 2: AskQuestionRenderer（对话流问答留痕）

**Files:**

- Create: `src/widgets/chat/toolRenderers/AskQuestionRenderer.tsx`
- Create: `src/widgets/chat/toolRenderers/__tests__/AskQuestionRenderer.test.tsx`
- Modify: `src/widgets/chat/toolRenderers/registry.ts`（REGISTRY 增 `['ask_user_question', AskQuestionRenderer]`）
- Modify: `src/widgets/chat/toolRenderers/index.ts`（导出 `AskQuestionRenderer` + `parseAskAnswerResult`）

**Interfaces:**

```ts
export type AskAnswerStatus = 'pending' | 'answered' | 'unanswered' | 'timed_out' | 'unknown';
export interface ParsedAskAnswer {
  status: AskAnswerStatus;
  answers: string[];
  custom: string | null;
}
/**
 * 解析 ask_user_question 工具结果文本（后端 ask_user_tool.render_answer_result 的渲染格式）:
 *   result == null                                   → pending（等待回答）
 *   '用户已回答:' 开头（'- <label>' 行 + 可选 '补充说明: ' 行） → answered
 *   含 '用户未回答，请自行决定合理默认值'             → unanswered
 *   含 '用户暂未回答（已转入后台等待）'               → timed_out
 *   其他                                              → unknown
 */
export function parseAskAnswerResult(result?: string): ParsedAskAnswer;
export function AskQuestionRenderer({ tc }: { tc: ToolCall }): JSX.Element;
```

渲染（复用 `ToolCallCard`）：标题 = HelpCircle 图标 + 「询问用户」 + header chip + 问题文本（truncate）；summary = 状态标签（`等待回答 / 已回答 / 未回答（按默认继续）/ 已转后台等待`，`data-testid="ask-question-status"`）；展开体 `data-testid="ask-question-record"`：完整问题、选项列表（已回答的 label 高亮 + ✓）、补充说明、未答/转后台说明。数据只来自 `tc.args`（question/header/options/multi_select）与 `tc.result` —— 已落库，刷新/回放后仍在。

- [x] Step 1: 写 `AskQuestionRenderer.test.tsx`（parse 五态 + 渲染 pending/answered/unanswered/timed_out 的 testid 与文本；渲染用 I18nProvider 包裹）。
- [x] Step 2: 实现渲染器 + registry 注册 + index 导出，测试转绿。
- [x] Step 3: `npx vitest run src/widgets/chat/toolRenderers` + `npx tsc --noEmit`，commit：`feat(ui): ask_user_question 专用工具渲染器（问答记录留痕）`。

---

### Task 3: 子代理来源标注 + 澄清批量进度

**Files:**

- Modify: `src/shared/api/types/chatAndEventTypes.ts`（`UserQuestion` 增 `subagent?` / `batch_index?` / `batch_total?` —— bump 该文件 architecture-baseline 条目）
- Modify: `src/widgets/question/QuestionForm.tsx`（标题区：subagent 来源行 `question-subagent`；批量进度 chip `question-batch-progress`「澄清 第 n/N 题」）
- Modify: `src/shared/lib/i18n/locales/{zh,en}/settingsAndModels.ts`
- Modify: `backend/services/question_gate.py`（`QuestionRequest` 增 `batch_index/batch_total` 可选字段 + `create()` kwargs + `to_dict()` 可选附加）
- Modify: `backend/orchestration/plan_preflight.py`（`_clarify` 循环带 `batch_index=idx, batch_total=len(batch)` —— bump plan_preflight.py 基线条目）
- Modify: `backend/tests/unit/test_timed_ask.py`（to_dict 批量字段条件断言）+ `backend/tests/unit/test_plan_preflight.py` 或邻近测试补一条 batch 字段断言

**Interfaces:**

```ts
export interface UserQuestion {
  // …既有字段…
  /** 子代理提问来源（subagent_events._on_question 附加；主 agent 提问无此字段） */
  subagent?: { run_id?: string; task_id?: string; agent_id?: string; goal?: string };
  /** 批量提问进度（plan_preflight 澄清预检）：0-based 下标 / 总题数 */
  batch_index?: number;
  batch_total?: number;
}
```

```python
# QuestionRequest（question_gate.py）
batch_index: Optional[int] = None
batch_total: Optional[int] = None
# to_dict(): 仅当两者皆非 None 时附加 payload["batch_index"] / payload["batch_total"]
```

QuestionForm 标题区渲染：

- `subagent` 存在 → 一行 `data-testid="question-subagent"`：`子任务 {task_id} · {agent_id}：{goal}`（缺省字段降级跳过）。
- `batch_index`/`batch_total` 皆为数字且 total>1 → chip `data-testid="question-batch-progress"`：`第 {batch_index+1}/{batch_total} 题`。

- [x] Step 1: 后端先 TDD：`test_timed_ask.py` 加 to_dict 批量字段条件测试（RED）→ 实现 question_gate 字段 → GREEN；`plan_preflight` 接线 + 测试。
- [x] Step 2: 前端类型 + QuestionForm 展示 + 测试（`QuestionDialog.test.tsx` 追加 subagent / batch chip 断言）；bump 基线。
- [x] Step 3: 后端 `pytest backend/tests/unit/test_timed_ask.py backend/tests/unit/test_plan_preflight.py -q` + 前端相关测试 + tsc，commit：`feat(orch): 提问显示子代理来源与批量澄清进度`。

---

### Task 4: 超时/迟到回答泛化到非 timed 提问

**Files:**

- Modify: `backend/services/question_gate.py`（`request()` 超时分支：`if late_handler is not None:` 登记迟到表，不再要求 `req.timed`；docstring 同步）
- Modify: `backend/core/legacy/agent.py`（`_await_question_answer`：始终尝试传 `late_handler`（签名探测），窄签名桩回退分支条件从 `timed and … answered_by == "timed_out"` 改为 `not passed_atomic and … answered_by in ("timed_out", "timeout")`；**净行数不增**——用改写/合并行实现）
- Modify: `backend/tests/unit/test_timed_ask.py`（新增：非 timed 超时 + late_handler → 迟到表登记；answer(late) 走 handler）
- Modify: `src/entities/question/questionState.ts`（`isKeptForLateAnswer` 泛化：timed 用载荷 `expires_at/late_expires_at`；非 timed 按 `created_at + DEFAULT_QUESTION_TIMEOUT_S(300)` 推导超时点、`+300s` 迟到窗口；超时前流结束仍不保留）
- Modify: `src/entities/question/__tests__/questionState.test.ts`（新增非 timed 保留/不保留用例；原「legacy 流结束清除」用例保持通过——夹具 created_at 是过去时间，需改为 `Date.now()/1000` 相对时间，或单独补未到期用例）
- Modify: `src/widgets/question/QuestionForm.tsx`（倒计时/过期 banner/迟到窗口自动关闭对**所有**提问生效：`effectiveExpiresAt = expires_at ?? created_at + 300`，`effectiveLateExpiresAt = late_expires_at ?? effectiveExpiresAt + 300`；去掉 `timed` 门槛）
- Modify: `src/widgets/question/__tests__/QuestionDialog.test.tsx`（`makeQuestion` 夹具 `created_at` 改为 `Date.now()/1000`；原「legacy 不显示倒计时/banner」用例改写为「legacy 显示推导倒计时 + 到期显示 banner」）

**语义：** 非 timed 提问超时后（300s），agent 照旧收到 `UNANSWERED_RESULT_TEXT` 软结果继续；但后端现在也登记迟到 handler —— 用户之后提交的答案经既有 `agent_deliveries` 账本（`late_answer`）以 steering 消息送达（与 P2-X 定时提问同一条通道）。前端在所有提问上展示推导倒计时；超时后显示「已超时，Agent 已继续执行；仍可提交答案」banner；迟到窗口过完自动关闭。

- [x] Step 1: 后端 gate 泛化 + agent 接线（保持 agent.py 行数不超基线）+ 测试（新用例 + 既有 timed 测试全绿）。
- [x] Step 2: 前端 questionState 泛化 + 测试。
- [x] Step 3: QuestionForm 倒计时/迟到泛化 + 测试（改夹具/改 legacy 用例）。
- [x] Step 4: `pytest backend/tests/unit/test_timed_ask.py backend/tests/unit/test_question_gate.py -q` + 前端相关测试 + tsc + architecture-check，commit：`feat(orch): 迟到回答与超时倒计时泛化到所有用户提问`。

---

### Task 5: RunSummaryPanel 展示 final_summary

**Files:**

- Modify: `src/widgets/chat/RunSummaryPanel.tsx`（从 `useRunDirectoryStore` 按 `taskBoard.runId` 取 `final_summary`；展开区顶部渲染 `data-testid="run-summary-final"`「运行总结」段；空内容守卫加 `&& !finalSummary`）
- Modify: `src/widgets/chat/__tests__/RunSummaryPanel.test.tsx`（补一条：directory run 带 final_summary → 面板展开显示；无 final_summary → 不渲染）

- [ ] Step 1: 测试先行（RED）→ 实现 → GREEN；`npx vitest run src/widgets/chat/__tests__/RunSummaryPanel.test.tsx` + tsc，commit：`feat(orch): 运行摘要面板展示 final_summary`。

---

### Task 6: 文档归档

**Files:**

- Create: `docs/technical/254-ask-dock-inline-interactions.md`（架构/数据流/常量/边界说明）
- Modify: `docs/technical/README.md`（索引表加 254 行）
- Delete: `docs/plans/2026-12-26_ask-dock-inline-interactions.md`（并入技术手册后删除，按项目文档规范）

- [ ] Step 1: 写技术章节 + 索引；删计划文件。
- [ ] Step 2: commit：`docs(technical): 新增 §254 提问 Dock 与问答内联交互`。

---

## 验证清单（收尾）

- [ ] `npx vitest run src/widgets/question src/entities/question src/widgets/chat/toolRenderers src/widgets/chat/__tests__/PendingInteractionBanner.test.tsx src/widgets/chat/__tests__/RunSummaryPanel.test.tsx src/features/pending-interaction`
- [ ] `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_timed_ask.py backend/tests/unit/test_question_gate.py backend/tests/unit/test_plan_preflight.py backend/tests/unit/test_ask_user_tool.py -q`
- [ ] `npx tsc --noEmit`；`node scripts/architecture-check.mjs`；`npx prettier --check` 变更文件
- [ ] 全绿后 `git push -u origin feat/ask-dock-inline-summary` + `gh pr create`
