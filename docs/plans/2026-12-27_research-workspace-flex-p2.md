# 科研工作区灵活性 P2：自适应 checkpoint 信任模式 + 预算透明 + 可配面补齐

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** P0/P1 之后收尾体验深化：非强制阶段「信任模式」自动确认（带 awareness guard）；预算透明（修订预算提示 + 过程记录统计）；文献 auto 步数选择与 agentic 迭代上限 REST 透传。

**Architecture:** 状态机加 `auto_advance`/`auto_advance_streak` 两字段（SQLite 两列 + 复用 ALTER 迁移）；`advance_pipeline` 在信任模式自动确认非强制 PENDING（记录 `user_decision="auto"`），连续 4 次后插回一次显式确认（ARS awareness guard）；前端门禁条加开关与修订预算行；写作/审稿路由透传 `max_iterations`。

**Tech Stack:** FastAPI + pydantic（v1/v2 兼容）+ SQLite；React + Zustand + Vitest；Electron IPC（manifest 566）。

## Global Constraints

- 后端命令用 `/home/fz/anaconda3/envs/sage-backend/bin/python`；py38 兼容；ruff 全仓 `ruff check backend/`（含测试目录，PT011 需 match）。
- 新 IPC 后 `npm run ipc:manifest`；架构棘轮 800 行（`ruff check backend/` + `node scripts/architecture-check.mjs` 每任务跑）。
- MANDATORY 三阶段（pre_integrity/review/post_integrity）永远显式确认（信任模式不覆盖）。
- 计划完成后并入 `docs/technical/` 并删除本文件。

---

## 涉及文件

| 层 | 文件 | 任务 |
|---|---|---|
| 模型/状态机 | `backend/research_pipeline/{models,checkpoints}.py` | T1 |
| 持久化/DTO/子路由 | `backend/research_pipeline/{store,state_dto,flex_router,router,process_record}.py` | T1 |
| 后端测试 | `backend/tests/unit/test_research_pipeline/{test_checkpoints,test_pipeline_store,test_router,test_process_record}.py` | T1 |
| 前端规则模块 | `src/features/research-workspace/stageRules.ts(新)`（`MANDATORY_STAGES` + `AUTO_ADVANCE_AWARENESS_GUARD`，避免 store↔StageGateBar 循环依赖） | T2 |
| 前端信任模式 | `StageGateBar.tsx`、`researchWorkspaceStore.ts`、`researchPipelineApi.ts`、`electron/commandRoutes/research_pipeline.ts`、`jumpPlan.ts`/`ResearchWorkspace.tsx`（改 import） | T2 |
| 可配面 | `backend/research_writing/router.py`、`backend/peer_review/router.py`、`LiteratureStage.tsx`、`components/literature/RunsPanel.tsx` | T3 |
| 文档 | `docs/technical/188/190/197` + README；删除本文件 | T4 |

## 技术方案要点

- **T1 信任模式（后端）**：
  - `PipelineState.auto_advance: bool = False`、`auto_advance_streak: int = 0`（to_dict 含）。
  - `checkpoints.AUTO_ADVANCE_AWARENESS_GUARD = 4`。
  - `advance_pipeline`：当前 cp PENDING 时——`auto_advance && current ∉ MANDATORY && streak < 4` → 自动确认（CONFIRMED，`user_decision = 原有 or "auto"`，`confirmed_at=now`），`streak+1`；`auto_advance && current ∉ MANDATORY && streak >= 4` → `CheckpointError("连续自动推进已达 4 次，请再次显式确认阶段 X")`（awareness guard）；否则维持原 409。`new_streak` 写入返回状态。
  - `confirm_stage_checkpoint` / `skip_stage_checkpoint`：成功后 `auto_advance_streak=0`。`skip_stage_checkpoint`：`auto_advance` 时空理由允许（note 默认「信任模式跳过」）。
  - `set_auto_advance(state, enabled)`：变更时清零 streak；`init_pipeline(..., auto_advance=False)`；`reopen_stage`/`jump_to_stage` 保留 flag、streak=0；`complete_pipeline` replace 自然保留。
  - store：两列 `auto_advance INTEGER NOT NULL DEFAULT 0`、`auto_advance_streak INTEGER NOT NULL DEFAULT 0`；把 `_migrate_max_revision_rounds` 泛化为 `_ensure_columns`（三列逐一检查 ALTER）。
  - `state_dto.PipelineStateDTO` 增 `auto_advance: bool = False`、`auto_advance_streak: int = 0`。
  - `flex_router`：`POST /{project_id}/auto-advance {enabled: bool}` → mutate + `set_auto_advance`（404 未初始化）。
  - `router` `/reset`：`init_pipeline(..., auto_advance=state.auto_advance)`（重置保留信任模式，streak 归零）。
  - `process_record` statistics 增 `max_revision_rounds`、`auto_advance`。
- **T2 前端**：
  - `stageRules.ts`：`MANDATORY_STAGES`、`AUTO_ADVANCE_AWARENESS_GUARD = 4`；`StageGateBar`/`jumpPlan`/`ResearchWorkspace` 改从此 import。
  - `PipelineStateView` 增可选 `auto_advance?: boolean; auto_advance_streak?: number`。
  - api `autoAdvance(projectId, enabled)` + IPC `research_pipeline_auto_advance`（manifest 566）。
  - store `setAutoAdvance(enabled)`；`completeStageAndAdvance`：`pending && auto_advance && !MANDATORY && streak < 4` → 跳过 confirmCheckpoint 调用直接 `advance`（后端自动确认）；否则旧路径。
  - `StageGateBar`：信任模式 checkbox（「自动推进（非强制阶段免逐步确认）」）；`current_stage === 'revision'` 显示 `修订预算：第 {revision_round} / {max_revision_rounds ?? 2} 轮（达上限后不可再重审，需进入终检）`；guard 命中（auto_advance && streak>=4 && 非强制）显示「连续自动推进已达 4 次，本阶段需显式确认」。
- **T3 可配面**：
  - `research_writing/router.py` `generate_section` 增可选 body `GenerateSectionRequest(max_iterations: Optional[int] = Field(default=None, ge=1, le=50))` → `write_section_with_tools(..., max_iterations_override=...)`。
  - `peer_review/router.py` `RunReviewRequest.max_iterations`（1–50 可选）→ `raw_call_factory` 的 `functools.partial(..., max_iterations_override=body.max_iterations)`。
  - 文献 `LiteratureStage`：`autoSteps` state（1/2/4/8，默认 1）→ `handleAutoRun(steps)`；`RunsPanel`/`StepCard` 增 `autoRunSteps/onAutoRunStepsChange` 渲染 `<select aria-label="自动推进步数">`。

---

## 实施步骤

### Task 1：信任模式后端（状态机 + 持久化 + 端点 + 过程记录）

- [ ] **RED** `test_checkpoints.py`：trust 自动确认（user_decision=="auto"、streak=1）；mandatory 仍需显式；guard（streak=4 非强制 → CheckpointError match 显式确认）；explicit confirm/skip 清 streak；trust 空理由 skip 成功（note「信任模式跳过」）非 trust 仍抛；`set_auto_advance` 切换清 streak；`init_pipeline(auto_advance=True)`；reopen 保 flag 清 streak。
- [ ] **RED** `test_pipeline_store.py`：roundtrip `auto_advance=True, streak=3`；旧库迁移后两列默认 0。
- [ ] **RED** `test_router.py`：`POST /p1/auto-advance {enabled:true}` 200；未初始化 404；trust 模式 advance 无 confirm 200（user_decision auto）；reset 保 auto_advance 且 streak 0。
- [ ] **RED** `test_process_record.py`：statistics 含 `max_revision_rounds`、`auto_advance`。
- [ ] 实现（models / checkpoints / store / state_dto / flex_router / router / process_record）。
- [ ] 跑 `pytest backend/tests/unit/test_research_pipeline/ -q` + `ruff check backend/` + `node scripts/architecture-check.mjs`；commit `feat(research): 信任模式自适应 checkpoint——auto_advance 自动确认非强制阶段（awareness guard 4 次）+ auto-advance 端点`。

### Task 2：前端信任模式 + 预算透明

- [ ] `stageRules.ts`（新）；`StageGateBar.tsx` 删除本地 MANDATORY 定义改 import；`jumpPlan.ts`/`ResearchWorkspace.tsx` 改 import。
- [ ] `types.ts`：`PipelineStateView.auto_advance?/auto_advance_streak?`。
- [ ] IPC `research_pipeline_auto_advance`（POST `/{id}/auto-advance`）→ `npm run ipc:manifest`（566）。
- [ ] `researchPipelineApi.autoAdvance`；store `setAutoAdvance` + `completeStageAndAdvance` 信任快路径。
- [ ] `StageGateBar`：checkbox + revision 预算行 + guard 提示。
- [ ] 测试（独立 `.autoAdvance.test.ts` 防 800 行）：快路径（auto+非强制+streak<4 → 只调 advance）；mandatory 仍 confirm+advance；guard（streak=4）仍 confirm+advance；`setAutoAdvance`；StageGateBar checkbox/预算行/guard 提示。
- [ ] `npx vitest run` 相关 + `npm run typecheck`；commit `feat(research): 前端信任模式开关 + 修订预算行 + gate 快路径`。

### Task 3：可配面补齐（agentic 上限透传 + 文献 auto 步数）

- [ ] **RED** 写作：generate section body `{"max_iterations": 9}` 时 `write_section_with_tools` 收到 `max_iterations_override=9`；越界 422。
- [ ] **RED** 审稿：run body `max_iterations` 透传到 `agent_reviewer.review_with_tools` partial kwargs。
- [ ] 实现两个 router 透传（generate_section `body: Optional[...] = None` 兼容无 body 调用）。
- [ ] 前端文献步数：`LiteratureStage` `autoSteps`（1/2/4/8）→ `handleAutoRun(autoSteps)`；`RunsPanel`/`StepCard` select「自动推进步数」；测试选出 4 后 `literatureApi.autoRun(..., 4)`。
- [ ] 跑测试 + `ruff check backend/`；commit `feat(research): agentic 迭代上限 REST 透传（写作/审稿）+ 文献自动推进步数可选`。

### Task 4：文档归档 + 删除计划

- [ ] `docs/technical/190` 新节「灵活性 P2」：auto_advance/streak 语义、guard 4、mandatory 不覆盖、skip 空理由、reset 保 flag、列+迁移、process_record 统计新字段、`/auto-advance` 端点。
- [ ] `docs/technical/188`：StageGateBar 信任开关 + 修订预算行 + guard 提示；文献 auto 步数。
- [ ] `docs/technical/197`：写作 generate / 审稿 run 的 `max_iterations` 透传。
- [ ] `README.md` 简介补关键词；删除本文件；commit `docs(technical): 科研工作区灵活性 P2 并入 §188/§190/§197，删除计划文档`。

---

## 风险

| 风险 | 缓解 |
|---|---|
| 信任模式误跳过关键确认 | MANDATORY 三阶段永远显式；awareness guard 4 次插回；自动确认记 provenance `user_decision="auto"` |
| `store.ts` 循环依赖（MANDATORY_STAGES 在 StageGateBar） | 新 `stageRules.ts` 中立模块 |
| 旧库缺两新列 | 泛化 `_ensure_columns`（PRAGMA+ALTER）；迁移测试 |
| generate_section 加 body 破坏既有调用 | `Optional[...] = None` 缺省；无 body 既有测试保持通过 |
| 前端 800 行棘轮 | 新测试放独立 `.autoAdvance.test.ts` |
