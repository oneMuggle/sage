# 科研流水线工作区 UI（Research Workspace）

> **状态**：进行中
> **分支**：`feat/research-workspace-ui`（基于 `main`）
> **依赖**：PR #3480（科研流水线状态机，已合并 `2d952a22ef`）

---

## 背景与目标

### 现状问题

1. **科研流水线后端已就绪，前端零接入** — `research_pipeline/`、`peer_review/`、`revision_coach/` 三个包 11 个端点，但前端无任何 IPC route、API client 或 React 组件消费它们。
2. **IdeationPanel 嵌在 RightPanel 内** — `RightPanel.tsx:613-614` 把选题对话作为右栏 tab 之一，面板宽度 280-600px，无法承载流水线后续阶段（文献管理、大纲编辑、稿件预览等）的复杂交互。
3. **科研流程需要沉浸式工作区** — 参考 NotebookLM（3 栏布局）、Stanford Storm（多视角大纲）、Cursor Projects（plan/agent 分栏），科研流水线应独立为全屏工作区。

### 目标

1. 新建 `src/features/research-workspace/` 作为独立工作区，**占满主内容区**（非 RightPanel tab）。
2. 迁移 `IdeationPanel` 到工作区内，作为 9 阶段流水线的第 1 阶段 UI。
3. 新增 8 个阶段 UI（LITERATURE → FINALIZE），每阶段有独立视图。
4. 三层集成：Electron IPC routes → API client → React components。
5. 工作区入口：左侧栏新增图标入口，点击切换到工作区（离开聊天主界面）。

---

## 涉及的文件与模块

### 后端（已就绪，不改动）

| 包 | 端点前缀 | 用途 |
|---|---|---|
| `backend/research_pipeline/` | `/api/v1/research-pipeline` | 9 阶段状态机 + 完整性门禁 |
| `backend/peer_review/` | `/api/v1/peer-review` | 4-agent 模拟审稿 |
| `backend/revision_coach/` | `/api/v1/revision-coach` | 苏格拉底式修订教练 |
| `backend/research_ideation/` | `/api/v1/research-ideation` | 选题对话（已有） |

### 前端新增

```
src/features/research-workspace/
├── ResearchWorkspace.tsx          # 工作区容器（全屏布局）
├── researchWorkspaceStore.ts      # Zustand store：当前项目 ID、阶段、状态
├── PipelineStepper.tsx            # 9 阶段进度条（顶部横条）
├── SourcePanel.tsx                # 左侧栏：文献管理 + 项目导航
├── stages/
│   ├── IdeationStage.tsx          # 迁移自 IdeationPanel，增强
│   ├── LiteratureStage.tsx        # 文献检索 + 筛选 + 标注
│   ├── PlanningStage.tsx          # 大纲编辑（章节树）
│   ├── WritingStage.tsx           # 稿件编辑器（Markdown）
│   ├── PreIntegrityStage.tsx      # 完整性自检面板
│   ├── ReviewStage.tsx            # 模拟审稿结果展示
│   ├── RevisionStage.tsx          # 修订教练对话
│   ├── PostIntegrityStage.tsx     # 终检面板
│   └── FinalizeStage.tsx          # 导出 / 提交
└── components/
    ├── StageShell.tsx             # 阶段通用壳（header + actions + content）
    └── PipelineProgress.tsx       # 阶段间过渡动画

electron/commandRoutes/
├── research_pipeline.ts           # 新增：4 个 IPC routes
├── peer_review.ts                 # 新增：2 个 IPC routes
└── revision_coach.ts              # 新增：5 个 IPC routes

src/shared/api/
├── researchPipelineApi.ts         # 新增：pipeline state machine API client
├── peerReviewApi.ts               # 新增：peer review API client
├── revisionCoachApi.ts            # 新增：revision coach API client
└── researchIdeationApi.ts         # 已有，需扩展（增加 project_id 关联）

src/widgets/sidebar/Sidebar.tsx    # 修改：新增「科研」图标入口
src/widgets/layout/Layout.tsx      # 修改：条件渲染 ResearchWorkspace
src/features/right-panel/rightPanelStore.ts  # 修改：移除 'ideation' tab
src/widgets/chat/RightPanel.tsx    # 修改：移除 IdeationPanel 渲染
src/features/app-panels/panelRegistry.ts  # 修改：更新 research-ideation 登记
```

---

## 技术方案

### 整体布局

```
┌──────────────────────────────────────────────────────────────┐
│ PipelineStepper ─ [IDE]→[LIT]→[PLN]→[WRT]→[INT]→[REV]→...   │ 48px
├────────────┬─────────────────────────────────────────────────┤
│ SourcePanel│                                                 │
│ (280px)    │                                                 │
│            │         Stage-specific View                      │
│ • 项目列表  │        （当前阶段的交互界面）                      │
│ • 文献库    │                                                 │
│ • 文件树    │                                                 │
│            │                                                 │
│            │                                                 │
└────────────┴─────────────────────────────────────────────────┘
```

- **PipelineStepper**：顶部 48px 横条，9 个阶段圆点 + 连接线，当前阶段高亮，已完成阶段打勾，点击已确认阶段可回看。
- **SourcePanel**：左侧 280px 可收起栏，显示当前项目的文献列表、章节大纲、文件树。随阶段切换内容变化。
- **Stage View**：右侧主区域，渲染当前阶段对应的组件。

### 状态管理

```typescript
// researchWorkspaceStore.ts
interface ResearchWorkspaceState {
  // 项目级
  activeProjectId: string | null;
  pipelineState: PipelineState | null;   // 来自后端 GET /{project_id}

  // UI 级
  sourcePanelOpen: boolean;
  viewingStage: PipelineStage | null;     // null = 跟随 current_stage

  // Actions
  openProject: (projectId: string) => Promise<void>;
  advanceStage: () => Promise<void>;
  refreshState: () => Promise<void>;
  setViewingStage: (stage: PipelineStage | null) => void;
  toggleSourcePanel: () => void;
}
```

### 阶段路由

工作区内部不做 URL routing（不引入 react-router），用 `viewingStage ?? pipelineState.current_stage` 决定渲染哪个阶段组件。阶段切换由 `PipelineStepper` 点击或 `advanceStage()` 驱动。

### IPC 层

遵循 `electron/commandRoutes/` 既有模式：每个领域一个文件，导出 `Record<string, CommandRoute>`，在 `index.ts` 的 `DOMAIN_ROUTES` 中展开注册。

```typescript
// electron/commandRoutes/research_pipeline.ts
export const researchPipelineRoutes: Record<string, CommandRoute> = {
  research_pipeline_init: {
    method: 'POST',
    path: () => '/api/v1/research-pipeline/init',
  },
  research_pipeline_get: {
    method: 'GET',
    path: (args) => `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}`,
  },
  research_pipeline_advance: {
    method: 'POST',
    path: (args) => `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/advance`,
  },
  research_pipeline_integrity: {
    method: 'POST',
    path: (args) => `/api/v1/research-pipeline/${encodeURIComponent(String(args.project_id))}/integrity-check`,
  },
};
```

### 入口集成

左侧栏 `Sidebar.tsx` 新增「科研」图标（`FlaskConical` from lucide-react），点击后：
1. `useRightPanelStore.setOpen(false)` — 关闭右栏
2. 设全局 `researchWorkspaceOpen = true` — Layout.tsx 据此切换渲染

---

## 实施步骤

### M1：骨架 + IPC 层 + PipelineStepper

- [x] 新建 `src/features/research-workspace/` 目录结构
- [x] 新建 `types.ts`（9 阶段枚举 + 4 组后端 DTO 前端视图）
- [x] 新建 `researchWorkspaceStore.ts`（Zustand store）
- [x] 新建 `PipelineStepper.tsx`（9 阶段进度条 UI）
- [x] 新建 `StagePlaceholder.tsx`（阶段占位视图，M3/M4 前用）
- [x] 新建 `electron/commandRoutes/research_pipeline.ts`（4 routes）
- [x] 新建 `electron/commandRoutes/peer_review.ts`（2 routes）
- [x] 新建 `electron/commandRoutes/revision_coach.ts`（5 routes）
- [x] 注册到 `DOMAIN_ROUTES`（`electron/commandRoutes/index.ts`）
- [x] 新建 `src/shared/api/researchPipelineApi.ts`
- [x] 新建 `src/shared/api/peerReviewApi.ts`
- [x] 新建 `src/shared/api/revisionCoachApi.ts`
- [x] 新建 `ResearchWorkspace.tsx` 容器（PipelineStepper + SourcePanel 占位 + StageView）
- [x] `App.tsx` 挂 `/research` 路由（lazy import）+ `Sidebar.tsx` 工具组入口图标
      — 走独立页面路由（非 Layout 条件渲染），与 `/office`、`/design` 同构

**M1 实施偏差记录（2026-12-04）**

| 项 | 原方案 | 实际 | 原因 |
|---|---|---|---|
| 挂载方式 | `Layout.tsx` 条件渲染 | `App.tsx` 独立路由 `/research` | 页面级工作区用路由比条件渲染更干净，且天然支持深链 |
| SourcePanel | 独立文件 | 内联在 `ResearchWorkspace.tsx` | M1 只是占位，M3 有实质内容时再拆 |
| 后端 DTO 对齐 | 按设计稿字段假设 | 按 `backend/*/router.py` 实际 DTO 重定义 | 初版类型与后端不符（`peer_review` 缺必填 `project_id`、`revision_coach.turn` 字段名是 `message` 不是 `user_message`、`StartCoachRequest` 无 `paper_content`），已全部修正 |
| Tailwind token | `text-muted` / `bg-hover` / `text-danger` | `text-text-muted` / `bg-bg-hover` / `text-error` | 实测这三个 token 不生成 CSS（嵌套子键陷阱） |

**M1 验证结果**

- `npm run typecheck` → 通过
- `npm run typecheck:electron` → 通过
- `npx eslint`（全部改动文件）→ 通过
- `npx vitest run electron/__tests__/commands.test.ts` → 114 passed
  （含「所有 command path 必须以 `/api/v1` 开头」守卫测试，覆盖新增 11 个 route）

### M2：IdeationPanel 迁移 + IdeationStage

- [x] 新建 `stages/IdeationStage.tsx`，内容迁移自 `IdeationPanel.tsx`
- [x] 增强：增加 project_id 关联（StartRequest.workspace_id 绑定当前项目）
- [x] 新建 `components/StageShell.tsx`（通用阶段壳）
- [x] 新建 `stages/StageView.tsx`（按阶段分发表，未实现阶段降级为 `StagePlaceholder`）
- [x] 从 `RightPanel.tsx` 移除 `IdeationPanel` 渲染（连带移除 `ideation` tab）
- [x] 从 `rightPanelStore.ts` 移除 `'ideation'` tab（`migrateLegacyTab` 对未知值返回 null → 回落 `progress`）
- [x] 更新 `panelRegistry.ts`：移除 `research-ideation` 条目（非迁 `floating`）
- [x] 删除 `features/research-ideation/IdeationPanel.tsx`，保留同目录 `ideationStore.ts` / `types.ts` 作为领域模块

**M2 实施偏差记录（2026-12-04）**

| 计划 | 实际 | 原因 |
|---|---|---|
| project_id 关联通过调用 pipeline `/init` | 通过 `StartRequest.workspace_id` 绑定 | workspace store `openProject` 已负责 init 兜底，stage 内重复 init 会造成双重初始化 |
| panelRegistry 条目「迁到 floating 或移除」 | 移除 | 工作区是页面路由而非侧栏面板，floating 语义不符；审计快照 10→9 面板、C 批次 6→5 |
| 保留 `research-ideation` 整个目录 | 只保留 store+types，删面板 | 领域模块（后端 `backend/research_ideation/` 同构），面板 UI 归入工作区 |

**M2 验证结果**

- `npm run typecheck` → 通过
- `npm run typecheck:electron` → 通过
- `npx eslint`（改动文件）→ 无告警
- `npx vitest run`（app-panels + right-panel + RightPanel）→ 9 files / 77 passed

### M3：文献 + 规划 + 写作阶段 UI

- [x] `LiteratureStage.tsx` — 文献列表 + 搜索 + 标注（复用 literature 已有 API）
      — 数据走 `projectApi.listMaterials`，支持启用/停用、添加、删除、关键词筛选
- [x] `PlanningStage.tsx` — 章节树编辑器（大纲结构）
      — 增删改 + 上移/下移 + 层级缩进 + 标准章节一键插入
- [x] `WritingStage.tsx` — Markdown 稿件编辑 + 实时预览
      — split/edit/preview 三视图 + 字数统计 + 从大纲生成骨架
- [x] `SourcePanel.tsx` — 左侧栏（文献/大纲/文件树随阶段切换）
      — 阶段导航（仅可回看 `idx <= currentIdx`）+ 按阶段切换资源列表

**M3 实施偏差记录（2026-12-04）**

| 计划 | 实际 | 原因 |
|---|---|---|
| 「复用 literature 已有 API」 | 走 `projectApi` 项目资料 API | 前端/HTTP 层不存在 literature API：`backend/literature/` 是 CLI/agent 驱动，无 router；项目资料表是唯一可用的真实后端数据源 |
| 大纲挂在后端 | `researchWorkspaceStore` 内存态 `outline: OutlineItem[]` | 后端无 outline API，`research_pipeline` StateStore 亦无大纲结构；先做本地脚手架，后续接入再迁移 |
| 稿件挂在后端 | `researchWorkspaceStore` 内存态 `draft: string` | 同上，后端无 draft API |
| SourcePanel「文件树」 | 阶段导航 + 资源列表（文献标题 / 大纲缩进树） | 项目资料无文件树后端；以真实可用数据构建等价的资源导航 |

**M3 验证结果**

- `npm run typecheck` → 通过
- `npm run typecheck:electron` → 通过
- `npx eslint src/features/research-workspace/` → 无告警

### M4：完整性 + 审稿 + 修订阶段 UI

- [x] `PreIntegrityStage.tsx` — 完整性自检面板（7 模式 M1-M7 结果展示）
- [x] `ReviewStage.tsx` — 4 角色审稿结果展示 + severity 标注
      — 决策 + 改进路线图 + 各审稿人 findings（critical/major/minor/comment）
- [x] `RevisionStage.tsx` — 修订教练对话面板（苏格拉底式 2 轮）
      — 会话创建/对话/结束轮次/下一轮 + 已处理改进项勾选
- [x] `PostIntegrityStage.tsx` — 终检面板

**M4 实施偏差记录（2026-12-04）**

| 计划 | 实际 | 原因 |
|---|---|---|
| Pre/Post 各自独立实现检查逻辑 | 共享 `components/IntegrityCheckPanel.tsx` + 两个薄封装 | 两阶段逻辑完全相同，仅 stage 与文案不同；避免 ~90 行重复 |
| RevisionStage 的 roadmap 由用户输入 | 取自 `store.peerReviewReport.roadmap`（审稿阶段已运行则自动带入） | 与审稿阶段自然衔接；未运行审稿时退化为空 roadmap，仍可开启会话 |
| 审稿报告/修订会话仅存组件内 | 提升到 store（`peerReviewReport` / `revisionSession`），切换阶段不丢失 | 阶段视图切换会卸载组件，后端会话按 id 存在但前端需持有 id |
| 「按决策推进」按钮 | reject 决策禁用并提示终止 | `get_next_stage` 对 reject 抛错，无可推进目标 |

**M4 验证结果**

- `npm run typecheck` → 通过
- `npx eslint src/features/research-workspace/` → 无告警

### M5：Finalize + 阶段间过渡

- [x] `FinalizeStage.tsx` — 导出选项（Markdown / PDF / DOCX）
      — Markdown 走 Blob 下载；PDF 走新窗口打印；DOCX 按钮禁用（后端无导出接口）
- [x] `components/PipelineProgress.tsx` — 阶段过渡动画
      — `loading && pipelineState` 时以绝对定位遮罩覆盖工作区
- [x] 阶段间 advance 逻辑：调后端 `/advance` + 前端状态刷新
      — M1 store 的 `advanceStage` 已实现；M5 补过渡覆盖层与 `stage: finalize` 分发

**M5 实施偏差记录（2026-12-04）**

| 计划 | 实际 | 原因 |
|---|---|---|
| DOCX 导出 | 按钮禁用 + 提示「后端暂未提供 DOCX 导出接口」 | 后端 11 个端点无导出能力，不假造客户端 docx 生成 |
| PDF 导出 | 新窗口渲染 HTML 后调 `window.print()` | 无后端 PDF 渲染；客户端 `pdf-lib` 造 PDF 会丢失排版，打印对话框可让用户存 PDF |
| 阶段间 advance 逻辑 | M1 已在 store 实现，M5 只接线 | `advanceStage({...})` 调 `/advance` → 替换 `pipelineState` → `viewingStage` 置 null 回到 `current_stage` |

**M5 验证结果**

- `npm run typecheck` → 通过
- `npm run typecheck:electron` → 通过
- `npx eslint src/features/research-workspace/` → 无告警

### M6：测试 + 门禁

- [x] Vitest 单元测试：`researchWorkspaceStore`、`PipelineStepper`
      — store 22 例（openProject 兜底/推进乐观更新与回滚/大纲/共享态）+ stepper 6 例
- [x] IPC contract 测试：新增 routes 在 `ipc-contract.test.ts` 登记
      — 门禁自动发现 renderer `invoke` + 校验 manifest；实际动作是重生成 `electron/ipc-manifest.json`（471 commands）
- [x] ESLint + TypeScript 编译通过
- [x] 架构棘轮 baseline 更新
      — 检查通过（110 baselined / 0 违规）；本 feature 全部新文件 ≤ 386 行且未触碰 baselined 文件，无需改 baseline

**M6 实施偏差记录（2026-12-04）**

| 计划 | 实际 | 原因 |
|---|---|---|
| ipc-contract.test.ts 手工登记新增 routes | 无需改测试，只重生成 manifest | 该门禁按 AST 扫描 renderer 的 `invoke` 调用并与 `COMMAND_ROUTES`/manifest 对账，新增 routes 自动纳入；遗漏的只是 manifest 快照 |
| baseline 更新 | 未改 `architecture-baseline.json` | 新文件远低于 800 行上限且无已 baselined 文件增长；`--tighten` 会把 14 条与本 feature 无关的历史松弛一起锁入，制造噪声 |

**M6 验证结果**

- `npm run typecheck` → 通过
- `npm run typecheck:electron` → 通过
- `npx eslint src/features/research-workspace/` → 无告警
- `npm run ipc:manifest:check` → up to date（471 commands）
- `node scripts/architecture-check.mjs` → All files within limits
- `npx vitest run`（research-workspace ×2 + ipc-contract + commands）→ 4 files / 149 passed

**测试发现的缺陷（已修）**

- `openProject` 未重置 `viewingStage`：打开新项目后仍停留在旧项目手动回看的阶段。已在 openProject 初始 `set` 中补 `viewingStage: null`。

---

## 风险评估与依赖

### 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 后端 11 个端点在 worktree 无法联调（端口隔离） | M1-M5 开发期无法 E2E | 先用 mock 数据驱动 UI，联调留到 PR 阶段 |
| IdeationPanel 迁移可能影响已有用户习惯 | 用户找不到选题入口 | Sidebar 新增醒目入口 + 首次引导 tooltip |
| 阶段 UI 复杂度高（M3 的 Markdown 编辑、M4 的审稿展示） | 开发周期膨胀 | M3 先做 MVP（纯文本 + 简单列表），富编辑延后 |

### 依赖

- PR #3480（已合并）：后端 11 端点
- 现有 `research_ideation` IPC routes + API client（已有，需扩展）
- `panelRegistry.ts` + `rightPanelStore.ts`（迁移 IdeationPanel 需改）
- Layout.tsx 的条件渲染逻辑（需确认插入点）

### 不在范围内

- 不改动后端 API（11 个端点已冻结）
- 不做 offline 支持（流水线状态依赖后端 StateStore）
- 不做多项目并行（一次只开一个工作区项目）
- 不做持久化（`StateStore` 内存态，重启丢失 — 后续 PR 解决）
