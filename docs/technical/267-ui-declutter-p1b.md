# 267 — UI 去杂乱 P1 批次 B（notify 封装 / Notice·EmptyState 基础件 / Badge 语义词表 / 弹窗基座收敛 Radix）

> 承接 `docs/technical/265-ui-declutter-p0.md`（P0 已交付）。本批次为纯前端（`src/`）改造，不触后端；原方案 P1 批次 B 的 4 项：notify() 封装、共享基础件补齐、Badge 语义词表、弹窗基座收敛 Radix + ExecutionModePicker 内联。
> 策略：「新封装 + 有界迁移 + 棘轮基线（只降不升）」——新底座就位，存量迁移只做收益最高/风险最低的子集，剩余散点进守卫 baseline。
> 交付：main PR #4109（squash `dc0723555`）；win7 同步 PR #4111（cherry-pick 零冲突）；计划文档并入后删除。

## 1. 背景

- **toast 直调散点**：sonner 直调 517 处 / 107 业务文件（error 309 占六成），无去重、无可见上限（同屏可无限堆叠）；`reportActionFailure.ts` 是唯一半封装但仅 1 处生产调用
- **基础件缺口**：无统一 Notice/Banner、无 EmptyState；`ErrorState` 9 处硬编码红色调色板、`RetryButton` 3 处硬编码蓝色；`ChatNoticeStack` 恒渲染一个空 `border-b` 行
- **Badge 失效**：`Badge.tsx` 4 变体里 3 个引用不存在的 token（`text-primary-foreground` 等）导致无样式；`secondary`（绿）与 success 撞色、`accent`（琥珀）与 warning 撞色；无 success/warning/info 变体；`SkillScoreBadge` 14 处 + `SessionUsageBadge` 2 处原生调色板
- **弹窗基座三套并存**：headlessui（`shared/ui/Modal.tsx` 被 16 文件用 + 7 个直用 headlessui 的弹窗/抽屉）、Radix `shared/ui/Dialog/`（22 个业务弹窗在用）、手写 `fixed inset-0`（生产源码 40 处）；`ExecutionModePicker` 手写无 a11y modal，仅 `PlanApprovalBar` 一处调用且文案混排「任务复杂度 ambiguous」

## 2. 改动

### 2.1 notify() 统一通知封装 + Toaster 上限 + sonner 直调棘轮

- 新 `src/shared/lib/notify.ts`：四档 tone（success/error/info/warning）+ `dedupeKey`（映射 sonner `{ id }`，同键提示互相替换）+ `description`/`duration` 透传 + `MAX_VISIBLE_TOASTS = 4` 单一来源
- `ToastProvider`：Toaster 加 `visibleToasts={MAX_VISIBLE_TOASTS}`；`auditToastProviderGovernance` 默认 maxToasts 5 → 4
- `reportActionFailure.ts`：`toast.error(message)` → `notify.error(message, { dedupeKey: 'action-failure:<context>' })`，删 sonner import
- 新 `src/__tests__/notifyGuard.guard.test.ts`：生产源码直接 `import from 'sonner'` 的文件集 ⊆ 108 文件基线 Set（只降不升；白名单 `ToastProvider.tsx` 与 `notify.ts`）；失败信息列出新增文件并提示改用 `shared/lib/notify`

### 2.2 共享基础件 Notice / EmptyState + ErrorState/RetryButton token 化 + ChatNoticeStack 空边框修复

- 新 `src/shared/ui/Notice/`：四 tone（info/warning/error/success，`border-{tone}/40 bg-{tone}/5`）+ 按 tone 的 lucide 图标（`icon={false}` 隐藏）+ `actions` 槽；error → `role="alert"`，其余 `role="status"`（带 `data-tone`）
- 新 `src/shared/ui/EmptyState/`：title/description/icon/action + `compact` 档位；两者均桶导出
- `ErrorState` 9 处原生红 → `bg-error/5 border-error/30 text-text` 等语义 token；`RetryButton` 3 处蓝色 → `bg-primary hover:bg-primary-hover`
- 有界采用 4 处（文案逐字保持）：`SessionList`「暂无对话记录」、`ArchivesModal`「该会话暂无压缩归档」+ error alert → `<Notice tone="error">`、`ModelPicker` 空模型列表
- `ChatNoticeStack`：删去恒渲染的空 `border-b` 行

### 2.3 Badge 语义词表 + 徽章原生色迁移 + palette 棘轮下调

- `Badge.tsx` 重写变体表：`default: bg-primary/10 text-primary`、`secondary: bg-bg-muted text-text-secondary`（中性档，不再与 success 撞色）、`outline`、`destructive: bg-error/10 text-error`，新增 `success`/`warning`/`info`（`bg-{tone}/10 text-{tone}`）——修掉 3 个引用不存在 token 的无样式变体
- `SkillScoreBadge`：`tierColors` → `hot: bg-success/10 text-success` / `warm: bg-warning/10 text-warning` / `cold: bg-bg-muted text-text-secondary`；`SessionUsageBadge`：emerald 原生色 → `text-success`
- `tailwindPalette.guard.test.ts` 基线 929 → 895（本任务 + Task 2 的 ErrorState/RetryButton 合计 −34，只降不升）

### 2.4 弹窗基座收敛 Radix Dialog + ExecutionModePicker 内联进 PlanApprovalBar

- `shared/ui/Modal.tsx` 重写为 Radix Dialog 实现（`Dialog` Root + `DialogPortal`/`DialogOverlay`/`DialogTitle` + `DialogPrimitive.Content`），**对外 API 不变**（`isOpen/onClose/title?/children/footer?/size?: 'md'|'lg'|'xl'`），16 个调用方零改动；无标题时渲染 `sr-only` DialogTitle 避免 a11y 告警
- 三弹窗从 `@headlessui/react` 迁到 Radix 原语（`import * as DialogPrimitive` + barrel 的 `DialogOverlay/DialogPortal`，Content 带 `aria-describedby={undefined}`，关闭回调 `onOpenChange(next => !next && onClose())`）：`TaskBriefDialog`、`ArchivesModal`（max-w-2xl）、`CssThemeModal`（max-w-3xl）；布局/尺寸/关闭行为与既有 data-testid 全保持
- `ExecutionModePicker` 组件及其测试删除；`PlanApprovalBar` `ask_user && modeOverride === null` 时在批准栏内联二选一（`data-testid="plan-mode-chooser"`，按钮 `plan-mode-choose-single`「单 agent（串行）」/ `plan-mode-choose-multi`「编排模式（并行）」）+ `plan-mode-reasoning` 解释行；删混排文案「任务复杂度 ambiguous」与 `plan-mode-pending`/`plan-mode-select-open` 旧分支；新推荐到达重置 override
- 新 `src/__tests__/modalBase.guard.test.ts` 两条棘轮：headlessui importers ⊆ 4 文件 Set（余 `GitDiffDrawer`/`EffectiveRulesDrawer`/`RuleEditorShell`/`AiRulePatchDrawer` 四个抽屉）；`fixed inset-0` 总数 ≤ 31

## 3. 测试与门禁

- 新增测试：`notify.test.ts`、`notifyGuard.guard.test.ts`、`Notice.test.tsx`、`EmptyState.test.tsx`、`modalBase.guard.test.ts`；扩写 `Badge.test.tsx`；重写 `PlanApprovalBar.mode-recommendation.test.tsx`（ask_user 内联选择）；同步 `ToastProvider.p151` / `reportActionFailure(.p179)` 断言
- 全量前端回归：1494 文件 / 8105 通过（3 skipped）/ 0 失败；`node scripts/architecture-check.mjs` → All files within limits；`npx tsc --noEmit` 0 error；改动文件 `npx eslint` 0 error
- 守卫基线前后数值：
  - `notifyGuard.guard.test.ts`（sonner 直调文件集）：108 文件 → 108 文件 Set（`reportActionFailure.ts` 迁出 −1，`notify.ts` 白名单 +1）
  - `tailwindPalette.guard.test.ts`（BASELINE 处数）：929 → 895
  - `modalBase.guard.test.ts`（headlessui importers）：8 文件 → 4 文件 Set
  - `modalBase.guard.test.ts`（`fixed inset-0` 处数）：40 → 31

## 4. 遗留 / 后续

- 剩余 ~107 文件的 sonner 直调逐步迁到 `notify.*`（守卫只降不升，随迁随降基线）
- 余 4 个 headlessui 抽屉（rules 族 + GitDiffDrawer）与 31 处手写 `fixed inset-0` 后续批次收敛
- P1 其余项与 P2 批次（见原方案，文档随本归档删除）
