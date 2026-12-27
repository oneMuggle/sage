# ZCode 式隐藏宽限 + snooze（问题自动继续的人性化）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** §254 最后一项待办 —— 对齐 ZCode：提问到达后 60s「隐藏宽限」（不显示自动继续倒计时）；用户**首次有效操作**（点击/键入面板内）→ **snooze**：暂缓自动超时（后端跳过剩余 timeout，带 30 分钟硬上限防无人值守挂死）。

**Architecture:** ① 后端 `UserQuestionGate.request` 用 `asyncio.wait` 循环替代 `wait_for`，引入 `_snoozed` 集合 + `snooze(request_id)`；新增 `POST /api/v1/questions/{request_id}/snooze`（HTTP 恒 200 + ok）。② Electron `questions_snooze` command route + `ipc-manifest.json` 重生成 + demo handler。③ 前端 `questionState` 增 `QUESTION_HIDDEN_GRACE_S=60` 常量与 `snoozedIds`/`markSnoozed`；`QuestionForm` 宽限内隐藏倒计时、首次 pointerdown/keydown 触发去重 snooze；`PendingInteractionBanner`（及 badge）在宽限期/snoozed 时不显示 question 倒计时。

**对照 ZCode**：`0–60s hiddenGrace → 60–300s visibleCountdown → ≥300s 自动收口`；首次有效操作 → 永久 snoozed。Sage 差异：后端仍保留 `SNOOZE_HARD_CAP_S=1800` 硬上限（ZCode 无上限依赖其 run 取消；Sage 需防挂死），到上限按原超时语义收口。

## Global Constraints

- py38 兼容（asyncio.wait 传 future 集合；不用 `zip(strict=)` 等 3.10+ 特性）。
- 既有测试兼容面：宽限会改变「倒计时立即可见」的既有断言 —— 相关既有用例把 `created_at` 设为 `now - 61`（越过宽限）；snooze 仅在 `mousedown`/`keydown` 触发（`fireEvent.click` 不触发 mousedown，多数既有测试不受影响）；若有用例对 invoke 调用次数做全量断言需核改。
- `src/widgets/question/QuestionForm.tsx` / `PendingInteractionBanner.tsx` 均不在棘轮基线；新增常量进 `questionState.ts`（entities 层，features/widgets 均可引用）。
- i18n：无需新词条（宽限期不显示文本；snooze 无提示文案）。
- 测试：`npx vitest run <file>`；`pytest <file> -q`（sage-backend）；`node scripts/architecture-check.mjs`；`npm run ipc:manifest` 更新清单 + `ipc:manifest:check`。

---

### Task 1: 后端 gate snooze + 路由（TDD）

**Files:**
- Modify: `backend/services/question_gate.py`（`SNOOZE_HARD_CAP_S=1800.0`；`_snoozed: Set[str]`；`request()` 改 `_wait_for_answer` 循环；`snooze(request_id)->bool`；`clear()` 清 `_snoozed`）
- Modify: `backend/api/question_routes.py`（`POST /{request_id}/snooze`：Origin 守卫 → gate 未初始化 `question_gate_not_initialized` → `gate.snooze` 失败 `unknown_or_expired` → `{ok: true}`）
- Modify: `backend/tests/unit/test_timed_ask.py`（+3：snooze 延后超时直到 answer / 未知或已答返回 False / 硬上限收口——`monkeypatch.setattr(question_gate, "SNOOZE_HARD_CAP_S", 0.2)`）
- Modify: `backend/tests/api/test_question_routes.py`（+3：snooze ok / unknown_or_expired / gate 未初始化）

`_wait_for_answer` 核心：`deadline = started + timeout`；`hard_deadline = started + max(timeout, SNOOZE_HARD_CAP_S)`；循环 `wait_for = (deadline-now) if now<deadline else (hard-now if snoozed else return None)`；`done,_ = await asyncio.wait({future}, timeout=wait_for)`；done → `future.result()`；超时醒来重新判定。

---

### Task 2: Electron 路由 + 清单 + demo

**Files:**
- Modify: `electron/commandRoutes/settings.ts`（`questions_snooze: { method:'POST', path:(a)=>`/api/v1/questions/${encodeURIComponent(String(a.requestId))}/snooze` }`，无 body）
- Modify: `electron/ipc-manifest.json`（`npm run ipc:manifest` 重生成）
- Modify: `src/shared/api/demoOfficeAndSystemHandlers.ts`（`questions_snooze: () => ({ ok: true })`）
- Modify: `electron/__tests__/commands.test.ts`（+snooze 路由断言 + 前缀 guard 纳入）

---

### Task 3: 前端宽限 + snooze

**Files:**
- Modify: `src/entities/question/questionState.ts`（`QUESTION_HIDDEN_GRACE_S = 60`；`snoozedIds: Record<string, true>`；`markSnoozed(requestId)`；resolve/resolveRequest/resolveOnStreamEnd 清理对应 id）
- Modify: `src/widgets/question/QuestionForm.tsx`：
  - `snoozed = useQuestionState(s => s.snoozedIds[q.request_id] === true)`；`graceEndMs = (created_at + QUESTION_HIDDEN_GRACE_S)*1000`；`inGrace = nowMs < graceEndMs`
  - 倒计时显示 `remainingSecs!==null && !expired && !snoozed && !inGrace`；`expired = !snoozed && remainingSecs===0`；`lateExpired` 计算 `!snoozed && ...`
  - `maybeSnooze()`：未 snoozed 时 `markSnoozed(requestId)` + `invoke('questions_snooze', {requestId}).catch(()=>{})`（乐观标记防重复）
  - 触发：外层 wrapper `onMouseDown={maybeSnooze}` + `onKeyDown` 顶部 `maybeSnooze()`
- Modify: `src/widgets/chat/PendingInteractionBanner.tsx`（question 行：`snoozedIds[item.id]` 或 `nowMs < (createdAt+60)*1000` → 不显示倒计时/不参与 ticking）
- 视情况同步 `SessionAttentionBadge`（若其同样渲染 question 倒计时则应用同一规则）
- Modify 既有测试（`QuestionDialog.test.tsx` 的 timed/legacy 倒计时用例 `created_at` 调至 `now-61`；`PendingInteractionBanner.test.tsx` 的 question 倒计时用例同理）
- 新增测试：宽限内隐藏倒计时 / 过期后显示 / mouseDown 触发一次 `questions_snooze` 且过期 banner 消失、重复点击不重发 / markSnoozed 状态清理 / banner 宽限与 snoozed 隐藏倒计时

---

### Task 4: 文档归档

§254 追加「十二、隐藏宽限 + snooze」+ README 描述 + 删除本计划；commit → PR → CI → merge → win7 同步。

## 验证清单

- [ ] `pytest backend/tests/unit/test_timed_ask.py backend/tests/unit/test_question_gate.py backend/tests/api/test_question_routes.py -q`
- [ ] `npx vitest run src/widgets/question src/entities/question src/widgets/chat/__tests__/PendingInteractionBanner.test.tsx src/widgets/session src/features/pending-interaction src/features/attention`
- [ ] `npx tsc --noEmit`；eslint；`node scripts/architecture-check.mjs`；`npm run ipc:manifest:check`；`npx vitest run electron/__tests__/commands.test.ts`
