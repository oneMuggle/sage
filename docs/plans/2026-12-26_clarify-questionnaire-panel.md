# 多题一次问卷面板（clarify 批量并行 + QuestionnairePanel）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把澄清预检的多题提问从「发一题 → 等一题 → 再发下一题」的串行流程改为「一次问卷」：后端先发射全部 `ask_user_question` 事件再 `gather` 等全部应答；前端把同批提问合并为单面板 stepper（第 n/N 题 + 上一题/下一题/提交），一次提交全部答案。

**Architecture:** 后端 `plan_preflight._clarify` 创建全部 `QuestionRequest`（带既有 `batch_index/batch_total`）→ 逐条 emit → `asyncio.gather(gate.request(req, timeout))` 并发等待（每请求独立超时 fail-open，无关 SQLite/事件协议变化——仍是逐 request 的既有 `questions_answer` 端点）。前端 `questionState` 增 `batchBySession`（按会话积累 `batch_total>1` 的提问，按 `batch_index` 排序），`QuestionDock` / 浮动 `QuestionDialog` 在批次长度 >1 时渲染新组件 `QuestionnairePanel`（stepper + Review 提交：对每题调一次既有 `questions_answer`，未答题按空答案提交 = skipped 语义）。单题路径（无 batch 字段或 total=1）完全不变。

**Spec:** §254 `docs/technical/254-ask-dock-inline-interactions.md` 第八节待办第 1 条「多题一次问卷面板（当前为逐题 + 进度 chip）」。

## Global Constraints

- 后端 Python 3.8 兼容（`from __future__ import annotations`；元组 isinstance）；`plan_preflight.py` 在架构棘轮基线（964 行）—— 增长需按脚本输出 bump 该文件条目。
- 不改 `question_routes` / `QuestionRequest.to_dict()` 契约（`batch_index/batch_total` 已存在）；不改 `useChat` 事件接线。
- 前端 store 变更向后兼容：`pendingBySession` / `currentQuestion` 语义不变（单题路径零回归，既有 174+ 测试保持绿）。
- 提交语义：每题独立 `invoke('questions_answer', {requestId, answers, custom})`；未作答题提交空答案（后端 `UNANSWERED_MARKER` → `skipped`，与单题 Escape 一致）。全部 invoke 完成后再 `resolveRequest`（避免提交中途面板列表缩水）。
- 测试：`npx vitest run <file>`；`npx tsc --noEmit`；后端 `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest <file> -q`；`node scripts/architecture-check.mjs`。

---

### Task 1: 后端 `_clarify` 批量并行（先 TDD）

**Files:**
- Modify: `backend/orchestration/plan_preflight.py`（`_clarify`：建全部 reqs → 全部 emit → gather）
- Modify: `backend/tests/unit/test_plan_preflight_clarify_batch.py`（+1 新测试；既有 `test_clarify_batch_fields_annotate_progress` 保持通过——它按出现顺序逐题应答仍兼容）

**测试（RED 先行）**：`test_clarify_emits_all_questions_before_awaiting_answers`
- FakeLLM 两题 + `monkeypatch.setenv("SAGE_ORCH_CLARIFY_TIMEOUT", "0.3")` + 自建 events 列表 emit。
- waiter 任务：循环 ≤2s 观察 events，**等到 2 条 `ask_user_question` 事件且 `gate.pending()` 同时 ≥2** 才一次性应答两个（各选 options[0]）。
- 断言：result clarifications 两条都是已答（无「合理默认值」）。
- 旧串行代码（RED）：先发 Q1 等答——waiter 永远看不到 2 条事件/pending≥2 → 超时后 Q1 记 unanswered → waiter 2s 后 AssertionError → 失败。

- [ ] Step 1: 写 RED 测试并运行确认失败。
- [ ] Step 2: 实现 `_clarify` 批量并行（reqs 列表推导 + 逐条 emit + `asyncio.gather`；每题 entry 归类逻辑不变）。
- [ ] Step 3: `pytest backend/tests/unit/test_plan_preflight_clarify_batch.py backend/tests/unit/test_plan_preflight.py -q` 全绿；`node scripts/architecture-check.mjs` bump `plan_preflight.py` 基线条目。

---

### Task 2: questionState `batchBySession`

**Files:**
- Modify: `src/entities/question/questionState.ts`
- Modify: `src/entities/question/__tests__/questionState.test.ts`

**Interfaces:**
```ts
export interface QuestionState {
  // …既有字段…
  /** 2026-12-26：按会话积累的同批（澄清问卷）提问，按 batch_index 排序（仅 batch_total>1 的载荷进入） */
  batchBySession: Record<string, PendingUserQuestion[]>;
}
export function batchForSession(
  state: Pick<QuestionState, 'batchBySession'>,
  sessionId: string | null | undefined,
): PendingUserQuestion[] | null; // 空/缺省 → null
```
- `setFromEvent`：既有 pending/currentQuestion 逻辑不动；若 `batch_index`/`batch_total` 皆数字且 `batch_total > 1`，按 `request_id` upsert 进 `batchBySession[key]` 并按 `batch_index` 排序。
- `resolve(null)` 全清含 batch；`resolve(sessionId)` 删该会话 key；`resolveRequest(requestId)` 从所有批次移除该题（空批次删 key）；`resolveOnStreamEnd(sessionId)` 对批次用 `isKeptForLateAnswer` 同谓词过滤（空则删 key）。

- [ ] Step 1: 追加测试：3 题批次累加排序 / 非批次载荷不入批 / `resolveRequest` 移除成员 / `resolve` 清批 / `batchForSession` 空返回 null。
- [ ] Step 2: 实现并绿。

---

### Task 3: QuestionnairePanel + Dock/Dialog 批次分支

**Files:**
- Create: `src/widgets/question/QuestionnairePanel.tsx`
- Create: `src/widgets/question/__tests__/QuestionnairePanel.test.tsx`
- Modify: `src/widgets/question/QuestionDock.tsx`（`batchForSession` 长度 >1 → 渲染面板）
- Modify: `src/widgets/question/QuestionDialog.tsx`（同上浮动兜底分支）
- Modify: `src/widgets/question/index.ts`（导出 QuestionnairePanel）
- Modify: `src/widgets/question/__tests__/QuestionDock.test.tsx` / `QuestionDialog.test.tsx`（+批次用例）
- Modify: `src/shared/lib/i18n/locales/{zh,en}/settingsAndModels.ts`（`question.questionnaire.*` 词条）

**Interfaces:**
```ts
export interface QuestionnairePanelProps {
  questions: PendingUserQuestion[]; // 已按 batch_index 排序
  testId?: string;                  // 内层卡片 testid
  role?: 'dialog' | 'region';
  cardClassName?: string;
  outerClassName?: string;
}
```
UI：header（HelpCircle + `question.title` + 进度 chip `question.batch.progress` + N 个进度点 `questionnaire-dot-{i}`）→ 当前题文本 + header chip + 选项（radio/checkbox，testid `questionnaire-option-{i}`）+ 自定义输入（`question-custom`）→ footer：`上一题`（`questionnaire-prev`，index=0 禁用）/ `下一题`（`questionnaire-next`）或最后一题 `提交`（`questionnaire-submit`，`submitting` 禁用）。
提交：按题序遍历批次 → 每题 `invoke('questions_answer', {requestId, answers: 按选项原始顺序的选中label, custom: trim后非空或 null})`（未作答 → `[]`/null）→ **循环结束后**统一 `resolveRequest` 各 id；失败题计数 toast。
`QuestionDock`：`batch = useQuestionState((s) => batchForSession(s, sessionId))`；`batch && batch.length > 1` → `<QuestionnairePanel questions={batch} testId="question-questionnaire" role="region" cardClassName="rounded-radius-sm border border-border bg-bg-subtle px-3 py-2" />`（外层 `mx-auto mb-1.5 max-w-3xl`；批次模式不做 slim 折叠）。
`QuestionDialog`：`batchForSession(s, currentQuestion?.session_id)` 长度 >1 → 浮动卡内渲染 `QuestionnairePanel`（`testId="question-dialog"`、`outerClassName="fixed bottom-4 right-4 z-50 w-full max-w-sm"`）。

**测试**：面板（进度/翻页保留选择/最后一题提交 invoke N 次 + 未答题空提交 + store 清空）；Dock 批次渲染面板而非单题表单；Dialog 批次浮动渲染。

---

### Task 4: 文档归档

**Files:** Modify `docs/technical/254-ask-dock-inline-interactions.md`（+「十、多题一次问卷面板」）、`docs/technical/README.md`、Delete 本计划文件。

## 验证清单

- [ ] `npx vitest run src/widgets/question src/entities/question src/features/pending-interaction src/widgets/chat/__tests__/PendingInteractionBanner.test.tsx`
- [ ] `pytest backend/tests/unit/test_plan_preflight_clarify_batch.py backend/tests/unit/test_plan_preflight.py backend/tests/unit/test_question_gate.py backend/tests/unit/test_timed_ask.py -q`
- [ ] `npx tsc --noEmit`；eslint；`node scripts/architecture-check.mjs`
- [ ] push + PR（main）→ CI → merge → win7 cherry-pick 同步
