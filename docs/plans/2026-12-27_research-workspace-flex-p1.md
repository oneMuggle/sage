# 科研工作区灵活性 P1：素材探测式入口 + 向前跳转 + 阶段性收尾 + 构思收敛判据 + 修订可配/早停/裁决

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 P0 之后仍「死板」的四处放开：入口按项目素材自动推荐（Mid-Entry）；已初始化项目可向前跳转（强制阶段仍不可跳过）；任意阶段可「到此为止」收尾；构思收敛判据结构化 + 修订轮次上限可配、可早停、达上限可裁决。

**Architecture:** 全部为增量：状态机新增 `jump_to_stage` / `complete_pipeline` 与 `PipelineState.max_revision_rounds`（SQLite 列 + 旧库 ALTER 迁移）；`PipelineStateDTO` 等抽到 `state_dto.py` 供新的 `flex_router.py` 子路由复用（主 router 已 753 行，架构棘轮 800 行上限）；入口建议为纯函数 + 素材探测器；构思收敛升级 intent_detector prompt；修订教练 `RevisionSession.max_rounds` 可配并全链透传。

**Tech Stack:** FastAPI + pydantic（v1/v2 兼容）+ SQLite；React + Zustand + Vitest；Electron IPC（manifest 需重生成）。

**Spec:** 本计划「背景」节 + P0 会话中的 P1 建议表（2026-12-27）。对标参考：ARS Mid-Entry Protocol / adaptive checkpoint / Socratic 收敛判据 / early-stopping；patent-docket intake（磁盘探测）。

## Global Constraints

- 后端命令必须用 `/home/fz/anaconda3/envs/sage-backend/bin/python`；py38/pydantic v1 兼容（win7 cherry-pick）。
- ruff 含 ERA001/UP038/UP045/PT018（复合断言拆开）。
- 新 IPC 路由后 `npm run ipc:manifest`；`node scripts/architecture-check.mjs` 不得破 800 行红线（新端点放 `flex_router.py` 子路由，DTO 抽 `state_dto.py`）。
- 错误码约定：入参非法 400/422；未初始化 404；状态机/checkpoint 冲突 409。
- 中文 conventional commits；计划完成后并入 `docs/technical/` 并删除本文件。

---

## 背景

P0（已合并 #4057/#4058）修了 REVISION 推进 400、构思轮次参数化/软着陆、修订上限单一来源。P1 处理残余死板：

1. **入口一次性锁定**：未初始化才弹 9 阶段平铺选择，不感知项目已有素材（初稿/大纲/文献池/审稿）；已初始化后换入口只能破坏性 reset。
2. **只能逐格前进**：`reopen` 仅后退；`writing → review` 等前跳不可能。规则底线：MANDATORY 三阶段（pre_integrity/review/post_integrity）不可跳过（对齐 ARS "mid-entry cannot skip Stage 2.5"）。
3. **没有「到此为止」**：只做到规划也不得不用 FINALIZE 才有 completed 终态。
4. **构思收敛不透明**：intent_detector 只有笼统 exploring/converging 二分类；**修订硬顶 2 轮不可配**、无早停提示、达上限无裁决呈现。

## 涉及文件与模块

| 层 | 文件 | 任务 |
|---|---|---|
| 模型/状态机 | `backend/research_pipeline/{models,pipeline_state_machine,checkpoints}.py` | T1 |
| 持久化/DTO/子路由 | `backend/research_pipeline/{store,state_dto(flex_router,entry_suggestion)}.py`、`router.py` | T2/T3 |
| 写作仓储 | `backend/research_writing/store.py`（+`list_sessions_by_workspace_id`） | T3 |
| 对话工具 | `backend/tools/research_pipeline_tool.py`（+jump/complete/entry_suggestion） | T3 |
| 前端衔接 | `src/features/research-workspace/{types,jumpPlan(新),researchWorkspaceStore,PipelineStepper,ResearchWorkspace}.tsx`、`components/{StageSelectModal,StageGateBar}.tsx` | T4 |
| IPC/API | `electron/commandRoutes/research_pipeline.ts`、`src/shared/api/researchPipelineApi.ts` | T4 |
| 构思收敛 | `backend/research_ideation/intent_detector.py`；`src/features/research-workspace/stages/IdeationStage.tsx` | T5 |
| 修订可配 | `backend/revision_coach/{models,coach,router}.py`；`revisionCoachApi.ts`、`RevisionStage.tsx`、`RrMatrixPanel.tsx` | T6/T7 |
| 文档 | `docs/technical/188/190/197/198` + README；删除本文件 | T8 |

## 技术方案要点

- **T1 状态机**：
  - `PipelineState.max_revision_rounds: int = 2`（models 不反向依赖 state_machine，字面量 + 注释；测试断言等于 `MAX_REVISION_ROUNDS`）。
  - `pipeline_state_machine`: `validate_transition(..., max_revision_rounds=MAX_REVISION_ROUNDS)`（REVISION→REVIEW 用该参）；新增 `MIN_REVISION_ROUNDS=1`、`MAX_REVISION_ROUNDS_CEILING=5`。
  - `checkpoints.init_pipeline(..., max_revision_rounds=MAX_REVISION_ROUNDS)`（越界 ValueError）；`advance_pipeline`/`reopen_stage` 保留 `state.max_revision_rounds`。
  - `jump_to_stage(state, target, reason=None)`：仅向前（否则 `InvalidPipelineTransition`，回退用 reopen）；落点钳制——`current` 与 `target` 之间（不含两端）若出现 MANDATORY 阶段，落点为**最早的** MANDATORY 阶段；当前阶段 PENDING 且属 MANDATORY → `CheckpointError`（先确认），非强制 PENDING → 记为 SKIPPED（note=reason 或「向前跳转跳过」）；中间跳过的非强制阶段各建 SKIPPED checkpoint；落点建 PENDING checkpoint（落点==REVISION 时 revision_round+1）；`status=ACTIVE`。
  - `complete_pipeline(state)`：已 COMPLETED 幂等返回；否则 `status=COMPLETED`（其余字段保留）。
- **T2 持久化 + REST**：
  - `store.py`：`research_pipelines` DDL 加 `max_revision_rounds INTEGER NOT NULL DEFAULT 2`；旧库迁移：`PRAGMA table_info(research_pipelines)` 无该列 → `ALTER TABLE ... ADD COLUMN ...`；save/get 读写。
  - 新 `state_dto.py`：`CheckpointDTO` / `PipelineStateDTO`（+`max_revision_rounds: int = MAX_REVISION_ROUNDS`）/ `to_state_response(state)`；`router.py` 改为 import（删本地定义）。
  - 新 `flex_router.py`：`create_pipeline_flex_router(store_getter, artifact_store_getter, outline_store_getter, writing_statuses_lister)`，挂 `POST /{project_id}/jump {target_stage, reason?}`（400/404/409）、`POST /{project_id}/complete`（404；幂等）、`GET /{project_id}/entry-suggestion`（见 T3）。在 `router.py` 里 `router.include_router(...)`（`/{project_id}` 之前，与其它子路由一致）。
  - `router.py`：`InitPipelineRequest`/`ResetPipelineRequest` 加 `max_revision_rounds: Optional[int] = None`（1–5，越界 400）；`_to_state_response` 委托 `state_dto.to_state_response`。
- **T3 入口建议**：
  - `entry_suggestion.py` 纯函数 `build_entry_suggestion(project_id, *, initialized, artifact_kinds, writing_statuses, outline_count, passport_paper_count) -> dict`：
    - 素材：`review_report`（artifact）、`draft`（writing session assembled 或有 `draft` artifact）、`planning_outline`（outline_count>0）、`literature_pool`（passport_paper_count>0）、`rq_brief`（artifact）。
    - 推荐（从后往前）：review_report→revision；draft→pre_integrity；writing 会话 outlined/writing→writing；outline→writing；literature_pool→planning；rq_brief→literature；否则 ideation。initialized 时 recommended=当前阶段。
    - gaps：推荐≥writing 且无 literature_pool → `missing_literature_pool`（回填 literature）；推荐≥pre_integrity 且无 draft → `missing_draft`（回填 writing，提示可导入稿件）。
  - `writing store` 增 `list_sessions_by_workspace_id(workspace_id, limit=50)`（前端 createSession 时 `workspaceId: projectId`）。
  - 探测（router 侧注入，fail-open）：artifacts=`_artifact_store().list(project_id)`；outline=`_outline_store().get(project_id)`；passport papers=`passport_corpus(store, project_id)[0]` 长度；writing statuses 经默认 lister（懒建 `get_database()` + `WritingSessionRepository`，异常→[]）。
  - 工具 action `entry_suggestion`（只读）、`jump`、`complete`。
- **T4 前端**：
  - `types.ts`：`PipelineStateView.max_revision_rounds`；`EntrySuggestionView{project_id, initialized, recommended_stage, materials[], gaps[]}`。
  - `jumpPlan.ts`：`computeJumpLanding(current, target): {landing, skipped: PipelineStageValue[], clamped: boolean}`（规则同后端；MANDATORY 集复用 `StageGateBar` 导出的 `MANDATORY_STAGES`）。
  - api + IPC：`jump` / `complete` / `entrySuggestion`（3 新路由，manifest 重生成）。
  - store：`jumpStage(targetStage, reason?)`、`completePipeline()`（成功置 pipelineState、viewingStage null）。
  - `PipelineStepper`：新增可选 `onFutureStageClick`；active 状态下未来阶段可点并回调（传给 ResearchWorkspace）。
  - `ResearchWorkspace`：`jumpTarget` 确认横幅（「跳过 A、B」或「强制阶段 Y 不可跳过，将停在 Y」+ 确认跳转/取消）；工具栏「到此为止」两步确认（active 时）；completed 横幅「本次流程已结束」+「重新打开当前阶段」（reopen 当前阶段）。
  - `StageSelectModal`：新可选 props `recommendedStage` / `materials` / `gaps`；推荐徽标 + 素材/缺口列表；`defaultStage` 用推荐值。
  - `ProjectPicker.handleSelectProject`：GET 404 → `entrySuggestion(project.id)`（fail-open null）→ 打开带建议的 modal。
- **T5**：intent_detector prompt 增 4 信号（rq_clear / falsification_ready / direction_settled / scope_bounded），返回 `{"intent": ..., "signals": {"rq_clear": true, ...}}`；有 signals → `≥3 真即 converging`（否则保持）；无 signals → 回退旧 intent 字符串语义。IdeationStage：`status==='converging'` 在输入区上方显示收敛提示条。
- **T6/T7 修订**：coach `RevisionSession.max_rounds: int = MAX_REVISION_ROUNDS`（to_dict 含）；`start_session(..., max_rounds=MAX_REVISION_ROUNDS)`；`complete_round` / `next_round` / `remaining_rounds` 用 `session.max_rounds`；`StartCoachRequest.max_rounds`（1–5 可选）；DTO 用 `session.max_rounds`。前端 `revisionCoachApi.start(projectId, title, roadmap, maxRounds?)`；RevisionStage 从 `pipelineState.max_revision_rounds` 传入；RrMatrixPanel 增两块提示：round_completed 且 total>0/open==0/待应用==0 → 早停提示；max_rounds_reached 且 (open>0 或待应用>0) → 裁决警告（带警告进入终检）。

---

## 实施步骤

### Task 1：状态机核心（max_revision_rounds + jump + complete）

**Files:** `backend/research_pipeline/{models,pipeline_state_machine,checkpoints}.py`；`backend/tests/unit/test_research_pipeline/{test_state_machine,test_checkpoints}.py`

- [ ] **Step 1（RED）** `test_state_machine.py` 追加：
  - `test_validate_transition_revision_to_review_uses_custom_cap`：`validate_transition(REVISION, REVIEW, revision_round=2, max_revision_rounds=3)` 通过；`validate_transition(REVISION, REVIEW, revision_round=3, max_revision_rounds=3)` 抛。
  - `test_pipeline_state_default_max_revision_rounds_matches_constant`。
- [ ] **Step 2** `test_checkpoints.py` 追加：
  - `test_init_pipeline_rejects_bad_max_revision_rounds`（0/6 → ValueError；1..5 OK）。
  - `test_advance_uses_state_max_revision_rounds`：state max=3，revision_round=2 → REVISION→REVIEW 通过。
  - `test_jump_forward_skips_non_mandatory_stages`：ideation → writing：literature/planning 各得 SKIPPED checkpoint（note 含 reason 或缺省文案），current=writing，ideation 的 PENDING 转 SKIPPED；status ACTIVE。
  - `test_jump_clamps_at_mandatory_stage`：ideation → revision 落点 pre_integrity（skipped=literature,planning,writing）；review → finalize 落点 post_integrity。
  - `test_jump_rejects_backward_and_same`：target<=current → InvalidPipelineTransition。
  - `test_jump_blocked_when_current_mandatory_pending`：current=pre_integrity 且 pending → CheckpointError。
  - `test_jump_preserves_max_revision_rounds`。
  - `test_complete_pipeline_sets_completed_idempotent`。
- [ ] **Step 3** 实现 models（`max_revision_rounds: int = 2` 字段 + to_dict）、state_machine（`MIN_REVISION_ROUNDS=1`/`MAX_REVISION_ROUNDS_CEILING=5`、`validate_transition` 参数）、checkpoints（init 校验、advance/reopen 保留字段、`jump_to_stage`、`complete_pipeline`、导出 `__all__`）。
- [ ] **Step 4** 跑 `pytest backend/tests/unit/test_research_pipeline/test_state_machine.py backend/tests/unit/test_research_pipeline/test_checkpoints.py -q` → PASS；ruff；commit `feat(research): 状态机扩展——max_revision_rounds 可配 + 向前跳转（强制阶段钳制）+ 阶段性收尾`。

### Task 2：持久化 + state_dto + flex_router（jump/complete）

**Files:** `backend/research_pipeline/{store,state_dto(新),flex_router(新),router}.py`；`backend/tests/unit/test_research_pipeline/{test_pipeline_store,test_router}.py`

- [ ] **Step 1（RED）** `test_pipeline_store.py`：
  - `test_max_revision_rounds_persisted_roundtrip`（save/get 3 保留）。
  - `test_migrates_legacy_table_without_max_revision_rounds`：手工建旧 DDL 表（无列）→ `ensure_schema()` → PRAGMA 有列且旧行默认 2。
- [ ] **Step 2（RED）** `test_router.py`：
  - init 带 `max_revision_rounds=3` → DTO 反映 3；`=0`/`=6` → 400；默认 2；reset 带该参数同样生效。
  - `test_jump_endpoint_clamps_and_skips`（ideation → revision：200，current=pre_integrity，literature/planning/writing skipped）；`test_jump_invalid_stage_400_and_uninitialized_404`；`test_jump_backward_409`；`test_jump_mandatory_pending_409`。
  - `test_complete_endpoint_marks_completed_and_idempotent`（404 uninit；两次 200 均 completed；reopen 后可复活）。
- [ ] **Step 3** 实现：store 列+迁移+读写；`state_dto.py`（`CheckpointDTO`/`PipelineStateDTO`+`max_revision_rounds`/`to_state_response`）；`router.py` 删除本地 DTO 定义改为 import、`_to_state_response` 委托、init/reset 参数校验（`_parse_max_revision_rounds` 辅助：None→默认，越界 HTTPException 400）、挂 `create_pipeline_flex_router`（先只含 jump/complete，entry-suggestion 在 T3 加）。
  - `flex_router.py` 骨架：`create_pipeline_flex_router(store_getter, artifact_store_getter=None, outline_store_getter=None, writing_statuses_lister=None)` + `POST /{project_id}/jump` / `POST /{project_id}/complete`（mutate 模式同主 router；错误映射 409 CheckpointError/InvalidPipelineTransition、404 未初始化）。
- [ ] **Step 4** 测试 + ruff + `node scripts/architecture-check.mjs`（router≤800）；commit `feat(research): 流水线持久化 max_revision_rounds + jump/complete 端点（flex 子路由）`。

### Task 3：入口建议（entry-suggestion）+ 写作会话 lister + 工具 actions

**Files:** `backend/research_pipeline/entry_suggestion.py(新)`、`flex_router.py`、`router.py`、`backend/research_writing/store.py`、`backend/tools/research_pipeline_tool.py`；测试 `backend/tests/unit/test_research_pipeline/test_entry_suggestion.py(新)`、`test_router.py`、`backend/tests/unit/test_research_pipeline_tool.py`

- [ ] **Step 1（RED）** `test_entry_suggestion.py`（纯函数）：空素材→ideation；rq_brief→literature；passport papers→planning；outline→writing（+gap missing_literature_pool 当无池）；draft→pre_integrity；review_report→revision；initialized=True → recommended=current。
- [ ] **Step 2（RED）** router 集成：GET `/{id}/entry-suggestion` 未初始化项目返回 200（不走 `_require_state`——允许未初始化探测）；注入 rq_brief 产物后建议 literature；outline store 有 items → writing + gap。
- [ ] **Step 3** 实现 `entry_suggestion.build_entry_suggestion`；`WritingSessionRepository.list_sessions_by_workspace_id`；flex_router 加 `GET /{project_id}/entry-suggestion`（DTO：`EntryMaterialDTO{kind,label,detail}` / `EntryGapDTO{code,message,backfill_stage?}` / `EntrySuggestionResponse{project_id,initialized,recommended_stage,materials,gaps}`）；router 默认 `writing_statuses_lister`（懒建 DB 仓储，异常→[]）。
- [ ] **Step 4** 工具：`_ACTIONS` 增 `jump`/`complete`/`entry_suggestion`；`_do_jump`（同 reopen 模式 + `jump_to_stage`）、`_do_complete`（`complete_pipeline`）、`entry_suggestion`（用工具已有 repo；artifacts/outline 等探测最小实现按工具现有依赖，纯函数分支由 T3 单测覆盖）；schema description/enum 更新；`test_research_pipeline_tool.py` 增 3 例。
- [ ] **Step 5** 测试 + ruff + commit `feat(research): 入口建议端点（素材探测 Mid-Entry）+ 工具 jump/complete/entry_suggestion`。

### Task 4：前端衔接（jump / complete / entry-suggestion）

**Files:** `src/features/research-workspace/{types.ts,jumpPlan.ts(新),researchWorkspaceStore.ts,PipelineStepper.tsx,ResearchWorkspace.tsx,components/StageSelectModal.tsx,components/StageGateBar.tsx(导出 MANDATORY_STAGES)}`、`src/shared/api/researchPipelineApi.ts`、`electron/commandRoutes/research_pipeline.ts`、`electron/ipc-manifest.json`；测试 `__tests__/{jumpPlan(新),PipelineStepper,ResearchWorkspace,StageSelectModal,researchWorkspaceStore}.test.*`

- [ ] **Step 1** IPC 三条：`research_pipeline_jump`（POST `/{id}/jump`）、`research_pipeline_complete`（POST `/{id}/complete`）、`research_pipeline_entry_suggestion`（GET `/{id}/entry-suggestion`）；`npm run ipc:manifest`。
- [ ] **Step 2** `types.ts`：`PipelineStateView.max_revision_rounds: number`；`EntrySuggestionView`。`StageGateBar` 导出 `MANDATORY_STAGES`；`jumpPlan.ts`：`computeJumpLanding(current, target): {landing, skipped, clamped}`（规则同后端；skipped = order[curIdx+1 .. landingIdx-1]；clamped = landing !== target）。tests：ideation→writing = {writing,[literature,planning],false}；ideation→revision = {pre_integrity,[literature,planning,writing],true}；review→finalize={post_integrity,[revision],true}。
- [ ] **Step 3** `researchPipelineApi`：`jump(projectId, targetStage, reason?)`、`complete(projectId)`、`entrySuggestion(projectId)`。store：`jumpStage` / `completePipeline`（成功 → `set({pipelineState: state, viewingStage: null, error: null})`，失败写 error）。store tests 各 1。
- [ ] **Step 4** `PipelineStepper`：props `onFutureStageClick?: (stage) => void`；未来阶段在 active 状态下可点并回调。测试：有回调时未来阶段可点并回调。
- [ ] **Step 5** `ResearchWorkspace`：
  - `jumpTarget` state + 横幅（复用 reopen 横幅模式）：「跳转到「X」：将跳过 A、B（自动记为已跳过）／ 强制阶段「Y」不可跳过，将停在「Y」」+ 确认/取消 → `jumpStage(target 原文)`（后端钳制）。
  - 工具栏 active 时「到此为止」两步确认；completed 状态横幅「本次流程已结束（当前阶段：X）」+「重新打开当前阶段」→ `reopenStage(current_stage)`。
  - `ProjectPicker.handleSelectProject`：catch 后 `entrySuggestion`（fail-open null）→ `setStartStageFor({project, suggestion})`；`StageSelectModal` 新 props `recommendedStage? / materials? / gaps?`：顶部「检测到 N 项素材，建议从「X」进入」+ 推荐徽标 + 素材/缺口列表；`defaultStage` 传推荐值（无建议默认 ideation）。
  - tests：横幅跳转确认调用 jumpStage；complete 两步确认调用 completePipeline；completed 横幅重开；StageSelectModal 渲染推荐/素材/缺口；ProjectPicker 探测失败时拉 entrySuggestion（mock）。
- [ ] **Step 6** `npx vitest run`（相关文件）+ `npm run typecheck` + prettier/eslint；commit `feat(research): 前端衔接——向前跳转横幅 + 到此为止/重开 + 入口建议向导`。

### Task 5：构思收敛判据（后端信号 + 前端提示）

- [ ] **Step 1（RED）** `backend/tests/research_ideation/test_intent_detector.py` 追加：`signals` 3 真且 intent=exploring → CONVERGING；`signals` 2 真 → 保持；signals 全 false → 保持；无 signals 字段走旧 intent 语义（既有测试保持通过）。
- [ ] **Step 2** 实现 intent_detector：prompt 增 4 判据（rq_clear / falsification_ready / direction_settled / scope_bounded）与输出格式；解析 `signals`（容忍 bool / "true" 字符串）；`met>=3` → converging；否则沿用 intent 字符串；棘轮不变（仅 EXPLORING→CONVERGING）。
- [ ] **Step 3** 前端 IdeationStage：`status === 'converging'` 在 ConversationView 输入区上方渲染 `对话已进入收敛（判据达标），建议现在生成 RQ Brief。`；测试 +1。
- [ ] **Step 4** 测试 + commit `feat(research): 构思收敛判据（4 信号 ≥3 收敛）+ 收敛提示条`。

### Task 6：修订上限可配（后端 coach）

**Files:** `backend/revision_coach/{models,coach,router}.py`；测试 `test_revision_coach.py`

- [ ] **Step 1（RED）** `test_revision_coach.py`：`test_start_session_accepts_max_rounds`（3）；`test_session_max_rounds_allows_three_rounds`（complete_round@2 → round_completed；next_round → 3；complete_round@3 → max_rounds_reached）；`test_remaining_rounds_uses_session_max_rounds`；router：start 带 `max_rounds: 3` → DTO `max_rounds == 3`；`0/6` → 422；默认 2。
- [ ] **Step 2** 实现：models `RevisionSession.max_rounds: int = MAX_REVISION_ROUNDS`（import 自 pipeline_state_machine，无环）+ to_dict；coach `start_session(..., max_rounds=MAX_REVISION_ROUNDS)`、complete_round/next_round/remaining_rounds 改读 `session.max_rounds`；router `StartCoachRequest.max_rounds: Optional[int] = Field(default=None, ge=1, le=5)`、`_to_response` 用 `data["max_rounds"]`。
- [ ] **Step 3** 测试 + commit `feat(research): 修订教练 max_rounds 可配（会话级，1–5）`。

### Task 7：修订前端接线 + 早停/裁决提示

- [ ] `revisionCoachApi.start(projectId, paperTitle, roadmap, maxRounds?)` body 加 `max_rounds: maxRounds ?? null`。
- [ ] `RevisionStage.tsx`：读 `pipelineState?.max_revision_rounds`（selector）传入 `revisionCoachApi.start(..., maxRounds)`。
- [ ] `RrMatrixPanel.tsx` 两块提示（基于 `matrix.summary` 与 `session.status`）：
  - 早停：`session.status === 'round_completed' && summary.total > 0 && summary.open === 0 && summary.patch_pending === 0` → 「路线图项已全部处理，可直接确认修订完成进入终检（早停，无需开启下一轮）。」
  - 裁决：`session.status === 'max_rounds_reached' && (summary.open > 0 || summary.patch_pending > 0)` → 「已达修订轮次上限：仍有 {open} 项未处理 / {patch_pending} 项补丁待应用，确认后将带警告进入终检。」
- [ ] 测试（RevisionStage.test.tsx +2 例）；typecheck。
- [ ] commit `feat(research): 修订阶段接线上限参数 + R&R 矩阵早停/达上限裁决提示`

### Task 8：文档归档 + 删除计划

- [ ] `docs/technical/190`：§一/回退节补 jump（钳制规则）、complete、max_revision_rounds 可配与列迁移；`188`：Stepper 前跳/到此为止/入口建议向导；`197`：coach max_rounds 可配 + 早停/裁决提示；`198`：intent 收敛判据 4 信号 + 收敛提示条；`README.md` 对应一句话简介补关键词。
- [ ] 删除本计划文件；commit `docs(technical): 科研工作区灵活性 P1 并入 §188/§190/§197/§198，删除计划文档`。

---

## 风险评估与依赖

| 风险 | 缓解 |
|---|---|
| router.py 753 行撞 800 红线 | 新端点进 `flex_router.py` 子路由；DTO 抽 `state_dto.py` 反而减行；每任务跑 `architecture-check` |
| 旧库无 `max_revision_rounds` 列 | `PRAGMA table_info` + `ALTER TABLE ADD COLUMN DEFAULT 2` 幂等迁移；专门迁移测试 |
| jump 语义误用（当回退/跳过强制阶段） | 严格规则 + 前后端同规则（`jumpPlan.ts` 对齐）+ 单测双覆盖 |
| 构思 intent 解析 JSON 形状变化 | 有 `signals` 用信号；无 signals 回退旧 intent；既有 6 例保持通过 |
| coach max_rounds 与 pipeline revision_round 不同源 | 前端从 `pipelineState.max_revision_rounds` 传入 coach start；两者同源自同一次 init |
| win7 同步 | py38 兼容写法（无 3.9+ 语法）；合并后按惯例 cherry-pick sync PR |
| 入口建议误判 | 纯函数确定性规则 + 用户可覆盖（modal 可改选任意阶段）；探测 fail-open |

**依赖**：T4 依赖 T2/T3 的后端端点；T5 前后端独立；T6 独立；T7 依赖 T6 + T4 的 `PipelineStateView.max_revision_rounds`。无新依赖。
