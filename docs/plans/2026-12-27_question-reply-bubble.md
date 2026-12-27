# 回答写回持久用户气泡（QuestionReplyBubbles）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** §254 待办「回答写回为持久用户气泡」：用户对 `ask_user_question` 的作答不仅在工具卡内只读记录，还要在对话流里呈现一条右对齐「用户回复」气泡（对齐 deepseek-harness `QuestionReplyView`）。

**Architecture:** **前端派生**，零后端改动 —— 数据源是已落库的 `ToolCall`（`args.question` + `result` 文本，`parseAskAnswerResult` 既有五态解析）；刷新/回放自然持久（不新增 messages 行、不污染 LLM 上下文，这也是不选中后端插入 user message 的原因：消息表即 LLM 历史，插入会重复注入答案）。新组件 `QuestionReplyBubbles` 过滤「已作答（answered）」的 `ask_user_question` 工具调用渲染右对齐气泡；`Message.tsx` 在工具卡区块之后、正文气泡之前挂载。未答/超时/后台等待不渲染用户气泡（走工具卡 verdict 即可）。

**Tech Stack:** React + vitest。

## Global Constraints

- `Message.tsx` 在架构棘轮基线（1006 行）—— +2 行（import + JSX 一行）→ bump 1006→1008。
- 组件内复用 `parseAskAnswerResult`（`./toolRenderers/AskQuestionRenderer`），不重复实现解析。
- i18n zh/en 同步（`question.reply.*`）。
- 只对 `status === 'answered'` 渲染；多选按原始顺序；custom-only 也渲染。

### Task 1: QuestionReplyBubbles 组件 + i18n

**Files:**
- Create: `src/widgets/chat/QuestionReplyBubble.tsx`
- Modify: `src/shared/lib/i18n/locales/{zh,en}/settingsAndModels.ts`（`question.reply.label/selected/custom`）

**Interfaces:**
```ts
export function QuestionReplyBubbles({ toolCalls }: { toolCalls: ToolCall[] }): JSX.Element | null;
```
- 过滤 `tc.name === 'ask_user_question' && parseAskAnswerResult(tc.result).status === 'answered'`；空 → null。
- 每个 answered 调用渲染一条 `data-testid="question-reply-bubble"`（外层容器 `question-reply-bubbles`，`flex flex-col items-end gap-1.5 mb-2`）：
  - 头行：CornerDownRight 图标 + `question.reply.label`（回复提问）+ 问题文本（truncate，title 全文）
  - `question-reply-answers`：`question.reply.selected`（已选）+ 选中 label 以 `、` 连接
  - `question-reply-custom`（有 custom 时）：`question.reply.custom`（补充）+ 文本

- [ ] Step 1: 创建组件 + i18n 词条。
- [ ] Step 2: `src/widgets/chat/__tests__/QuestionReplyBubble.test.tsx`：answered（单选+补充 / 多选 / custom-only）渲染；pending/unanswered/timed_out 不渲染；多个 ask 调用渲染多条。

### Task 2: Message.tsx 挂载 + 集成测试

**Files:**
- Modify: `src/widgets/chat/Message.tsx`（import + 在工具卡区块 `{showToolCards && (...)}` 之后、`{showBubble ...}` 之前挂 `<QuestionReplyBubbles toolCalls={toolCalls} />`；bump 基线 1006→1008）
- Create: `src/widgets/chat/__tests__/Message.questionReply.test.tsx`

- [ ] Step 1: 挂载 + bump 基线。
- [ ] Step 2: 集成测试（仿 `Message.factRecon.test.tsx`）：assistant 消息含「ask_user_question 已答 result」的工具调用 → `question-reply-bubble` 可见且含已选 label；未答 result → 无气泡；user 消息不渲染。

### Task 3: 验证与文档

- [ ] `npx vitest run src/widgets/chat` 相关定向 + `npx tsc --noEmit` + eslint + `node scripts/architecture-check.mjs`。
- [ ] §254 追加「十一、回答写回持久用户气泡」+ README 描述；删除本计划文件；commit → PR → CI → merge → win7 同步。
