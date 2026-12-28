# 科研工作区 UI（Research Workspace）

> 9 阶段科研流水线的全屏前端工作区：IPC 层接入、Zustand 状态、阶段组件与数据流转。

---

## 1. 背景与定位

后端科研流水线（`research_pipeline/` 状态机、`peer_review/` 4-agent 模拟审稿、`revision_coach/` 苏格拉底式修订教练）已于 PR #3480 落地，共 11 个端点，但前端无任何接入。选题对话（`IdeationPanel`）此前挤在 RightPanel（宽 280–600px）的 tab 中，无法承载流水线后续阶段（文献管理、大纲编辑、稿件预览等）的复杂交互。

科研工作区把这条流水线前置为**独立全屏页面**（路由 `/research`），与 `/office`、`/design` 同构，采用顶部阶段条 + 左侧资源栏 + 右侧阶段视图的三段式布局：

```
┌──────────────────────────────────────────────────────────────┐
│ PipelineStepper ─ [IDE]→[LIT]→[PLN]→[WRT]→[INT]→[REV]→...   │
├────────────┬─────────────────────────────────────────────────┤
│ SourcePanel│                                                 │
│ (280px)    │         Stage-specific View                      │
│ • 阶段导航  │        （当前阶段的交互界面）                      │
│ • 文献库    │                                                 │
│ • 大纲树    │                                                 │
└────────────┴─────────────────────────────────────────────────┘
```

## 2. 模块结构

```
src/features/research-workspace/
├── ResearchWorkspace.tsx          # 工作区容器（PipelineStepper + SourcePanel + StageView + 过渡遮罩）
├── researchWorkspaceStore.ts      # Zustand store：项目/阶段/UI/资源/共享态
├── types.ts                       # 9 阶段枚举 + 4 组后端 DTO 前端视图
├── PipelineStepper.tsx            # 9 阶段进度条（已完成打勾、未来禁用、历史可回看）
├── SourcePanel.tsx                # 左侧栏：阶段导航 + 按阶段切换资源列表
├── StagePlaceholder.tsx           # 未实现阶段占位
├── stages/
│   ├── StageView.tsx              # 按阶段分发表
│   ├── IdeationStage.tsx          # 选题对话（迁移自 IdeationPanel；轮数三档选择 + 达顶扩展软着陆）
│   ├── LiteratureStage.tsx        # 文献列表 + 搜索 + 启用/停用 + 添加/删除
│   ├── PlanningStage.tsx          # 章节树编辑（增删改 + 上移/下移 + 层级）
│   ├── WritingStage.tsx           # Markdown 稿件编辑 + 预览（split/edit/preview）
│   ├── PreIntegrityStage.tsx      # 完整性自检
│   ├── ReviewStage.tsx            # 模拟审稿结果（决策 + 路线图 + 各审稿人 findings）
│   ├── RevisionStage.tsx          # 修订教练对话（轮次上限读后端 max_rounds）
│   ├── PostIntegrityStage.tsx     # 终检
│   └── FinalizeStage.tsx          # 导出（Markdown / PDF）
└── components/
    ├── StageShell.tsx             # 阶段通用壳（header + actions + content）
    ├── PipelineProgress.tsx       # 阶段过渡遮罩
    ├── IntegrityCheckPanel.tsx    # 完整性检查共享面板（Pre/Post 复用）
    └── IntegrityReport.tsx        # 完整性报告展示
```

配套的 API client 与 IPC route：

| 层 | 文件 | 内容 |
|---|---|---|
| API client | `src/shared/api/researchPipelineApi.ts` | get / init / advance / integrityCheck |
| API client | `src/shared/api/peerReviewApi.ts` | run / get |
| API client | `src/shared/api/revisionCoachApi.ts` | start / turn / finishRound / nextRound / get |
| IPC route | `electron/commandRoutes/research_pipeline.ts` | 18 routes |
| IPC route | `electron/commandRoutes/peer_review.ts` | 3 routes |
| IPC route | `electron/commandRoutes/revision_coach.ts` | 5 routes |

IPC route 遵循既有领域分文件模式：导出 `Record<string, CommandRoute>`，在 `electron/commandRoutes/index.ts` 的 `DOMAIN_ROUTES` 中展开注册，并同步 `electron/ipc-manifest.json`（`npm run ipc:manifest`）。

## 3. 状态管理

`useResearchWorkspaceStore`（Zustand）管理全部前端态；流水线状态与规划大纲持久化在后端 SQLite（见 §190），其余为会话内临时态。

| 类别 | 字段 | 说明 |
|---|---|---|
| 项目级 | `activeProjectId` / `pipelineState` | 当前项目与后端流水线快照 |
| UI 级 | `sourcePanelOpen` / `viewingStage` / `loading` / `error` | `viewingStage = null` 时跟随 `current_stage` |
| 资料库 | `materials` / `materialsLoading` / `materialsError` | 走 `projectApi` 项目资料 API |
| 工作区态 | `outline` / `draft` | 规划大纲按项目持久化（GET/PUT `/research-pipeline/{id}/planning-outline`，打开项目装载、编辑防抖 300ms 保存）；`draft` 仍为本地草稿回退态 |
| 共享态 | `peerReviewReport` / `revisionSession` | 跨阶段保留，避免切换阶段丢失 |

关键行为：

- **`openProject`**：先 `GET /research-pipeline/{id}`，失败回落 `POST /init`；开新项目时重置 `viewingStage`、`draft`、`outline`、共享态（否则会停留在上一个项目手动回看的阶段）；成功装载后 `GET /research-pipeline/{id}/planning-outline` 恢复持久化大纲（失败 fail-open 为空；仅在仍为当前项目时写入）。
- **`advanceStage`**：调 `/advance` 后整体替换 `pipelineState` 并把 `viewingStage` 置 null，回到新的 `current_stage`；失败记录 `error`。
- **资料乐观更新**：`setMaterialEnabled` 先本地翻转开关，成功采用服务端返回值，失败回滚并记错。
- **资料去重**：`addMaterial` 对已存在的 id 不重复追加。

阶段路由不做 URL routing（不引入 react-router）：渲染 `viewingStage ?? pipelineState.current_stage` 对应组件，阶段切换由 `PipelineStepper` 点击或 `advanceStage()` 驱动。

## 4. 与后端状态机的对齐

9 阶段：`ideation → literature → planning → writing → pre_integrity → review → revision → post_integrity → finalize`。

- **Pre/Post Integrity**：`get_next_stage` 依据 `integrity_passed` 路由，前端 `advanceStage({ integrityPassed })` 透传。
- **Review**：依据 `decision` 路由；`reject` 决策无可推进目标（后端抛错），前端禁用推进按钮并提示终止。
- **阶段回看**：`PipelineStepper` 仅允许点击 `index <= currentIndex` 的阶段（已完成 / 当前），未来阶段禁用；点击写入 `viewingStage`，不触发后端。

## 5. 与旧 RightPanel 的关系

- `RightPanel` 移除 `ideation` tab 渲染；`rightPanelStore` 移除 `'ideation'` tab（`migrateLegacyTab` 对未知值返回 null → 回落 `progress`）。
- `panelRegistry` 移除 `research-ideation` 条目（工作区是页面路由，floating 语义不符）；审计快照由 10 面板降为 9。
- `IdeationPanel.tsx` 删除，内容迁入 `stages/IdeationStage.tsx`；同目录 `ideationStore.ts` / `types.ts` 保留为领域模块（与后端 `backend/research_ideation/` 同构）。
- 入口：`Sidebar` 工具组新增「科研」图标 → `/research`（`App.tsx` lazy import）。

## 6. 实现偏差与取舍

| 设计稿 | 实际 | 原因 |
|---|---|---|
| `Layout.tsx` 条件渲染 | `App.tsx` 独立路由 `/research` | 页面级工作区用路由更干净，天然支持深链 |
| 「复用 literature API」 | 走 `projectApi` 项目资料 API | `backend/literature/` 是 CLI/agent 驱动，无 router；项目资料表是唯一可用的真实后端数据源 |
| 大纲 / 稿件挂后端 | 规划大纲已按项目持久化（§190 §十）；写作阶段有后端会话双模式（见 §193） | 本地草稿回退模式仍为 store 内存态 |
| DOCX 导出 | 按钮禁用 + 提示 | 后端 11 端点无导出能力，不假造客户端 docx 生成 |
| PDF 导出 | 新窗口渲染 HTML 后 `window.print()` | 无后端 PDF 渲染；`pdf-lib` 会丢排版，打印对话框可让用户存 PDF |
| Pre/Post 各写一套检查逻辑 | 共享 `IntegrityCheckPanel` + 两个薄封装 | 两阶段逻辑完全相同，仅 stage 与文案不同 |

## 7. 已知限制

- **本地草稿回退不持久化**：流水线状态与 checkpoint 自 §190 起持久化于后端 SQLite，规划大纲自 §190 §十 起按项目持久化（前端 `openProject` 从后端恢复、编辑防抖保存）；仅「本地草稿回退模式」仍是 store 内存态，刷新/重启丢失——写作阶段的会话模式（§193）不受此限。
- **单项目**：一次只开一个工作区项目，不做多项目并行。
- **离线不支持**：依赖后端流水线状态。

## 8. 验证

- `npm run typecheck` / `npm run typecheck:electron` → 通过
- `npx eslint`（全部改动文件）→ 无告警
- `npm run ipc:manifest:check` → up to date（471 commands）
- `node scripts/architecture-check.mjs` → All files within limits（新文件均 ≤800 行）
- `npx vitest run`（research-workspace store 22 例 + PipelineStepper 6 例 + ipc-contract + commands + panelRegistry + fontScaleGate）→ 通过
- CI：main PR #3490（squash `806f643e2`）、win7 PR #3494（squash `5da9e00d8`）双分支全绿

**门禁陷阱**：`PipelineStepper.tsx` 初版使用硬编码 `text-[10px]` 触发 fontScaleGate 失败，改设计 token `text-ui-xs`（= calc(14px - 4px) = 10px）。该门禁仅在 `src/shared/lib/__tests__/fontScaleGate.test.ts` 中跑，只看 typecheck / eslint 发现不了。

## 9. 灵活性 P1 前端（2026-12-27）

- `PipelineStepper`：active 状态下未来阶段可点（可选 prop `onFutureStageClick`）→
  `ResearchWorkspace` 跳转确认横幅（`jumpPlan.computeJumpLanding` 与后端同规则：预览
  跳过列表 / 强制阶段钳制落点）→ `jumpStage`（store → `research_pipeline_jump`）。
- 工具栏「到此为止」（两步确认 → `completePipeline`）；completed 状态横幅「本次流程已结束」
  +「重新打开当前阶段」（reopen 当前阶段）。
- 入口建议向导：ProjectPicker 探测 404 后拉 `entrySuggestion` → `StageSelectModal` 推荐
  区块（推荐阶段徽标 + 素材/缺口列表，`defaultStage`=推荐值；仍可改选任意阶段）。
- 新增 IPC：`research_pipeline_jump` / `research_pipeline_complete` /
  `research_pipeline_entry_suggestion`（manifest 565）。

## 10. 灵活性 P2 前端（2026-12-27）

- `stageRules.ts`（中立模块）：`MANDATORY_STAGES` + `AUTO_ADVANCE_AWARENESS_GUARD = 4`
  （store 与 StageGateBar 共用，避免循环依赖）。
- `StageGateBar`：信任模式 checkbox「自动推进」（`setAutoAdvance` → IPC
  `research_pipeline_auto_advance`，manifest 566）；修订阶段显示「修订预算：第 x / N 轮
  （达上限后不可再重审，需进入终检）」；guard 命中（streak≥4 非强制）显示「连续自动推进
  已达 4 次，本阶段需显式确认」。
- `researchWorkspaceStore.completeStageAndAdvance` 信任快路径：`auto_advance && 非强制 &&
  streak < 4` 时跳过 `confirmCheckpoint` 直接 `advance`（后端自动确认）；强制阶段/guard/
  未开启时维持 confirm+advance 旧路径。
- 文献阶段：`RunsPanel` 的 `llm_step`「自动执行」旁新增「自动推进步数」下拉（1/2/4/8），
  `LiteratureStage.handleAutoRun` 按所选步数调用 `literatureApi.autoRun(..., steps)`。
