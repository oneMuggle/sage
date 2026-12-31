# UI 去杂乱 P1 批次 B：通知 / 基础件 / 弹窗统一

> 承接 `docs/technical/265-ui-declutter-p0.md`（P0 已交付）。本批次实施原《Sage UI 优化方案》P1 批次 B 的 4 项：
> notify() 封装、共享基础件补齐、Badge 语义词表、弹窗基座收敛 Radix + ExecutionModePicker 内联。
> 全部为前端 `src/` 改动，不触后端。

**Goal:** 建立「唯一通知入口 + 语义基础件 + 语义 Badge + 单一弹窗基座」四块治理底座，并用棘轮守卫（只降不升）防止回归。

**Architecture:** 不重写现有调用面，采用「新封装 + 有界迁移 + 棘轮基线」策略：新底座就位，存量迁移只做收益最高/风险最低的子集，剩余散点进守卫 baseline，只允许减少。

**Tech Stack:** React + TypeScript + Tailwind（语义 token）+ Radix Dialog（`@radix-ui/react-dialog`，已有基座 `src/shared/ui/Dialog/`）+ sonner（已有依赖）。

## Global Constraints

- worktree：`/home/fz/project/sage/.worktrees/feat-ui-declutter-p1b`，分支 `feat/ui-declutter-p1b`（基于 main `468a39605`）。所有命令在此目录执行。
- 测试：`export PATH=/home/fz/.nvm/versions/node/v25.9.0/bin:$PATH && npx vitest run <paths>`；类型 `npx tsc --noEmit`；lint `npx eslint <files>`。
- 架构棘轮：`node scripts/architecture-check.mjs`，`global.maxFileLines = 800`；`src/pages/Chat.tsx` 基线 926（现值 877，只降不升）；i18n 词典行数基线 en/settingsAndModels 803、chatAndSider en 1072 / zh 1106 —— **本批次不新增 i18n key、不改 Chat.tsx / i18n 词典**。
- 颜色守卫：`tailwindBgTokens.guard.test.ts` 零容忍（嵌套 token 子键必须是 tailwind.config.js 合法键）；`tailwindPalette.guard.test.ts` 全局基线 `BASELINE = 929`（只降不升，清理后必须下调到实测新值）。
- 语义色 token 可用：`primary/primary-hover/secondary/accent`、`bg/bg-muted/bg-subtle/bg-hover/bg-active`、`text/text-secondary/text-muted/text-inverse`、`ink/muted/faint/line/line-strong/border/border-hover`、`success/error/warning/info`、`overlay`。**不存在** `primary-foreground` / `secondary-foreground` / `destructive` / `foreground` 这些 token（Badge 现状即因引用它们而部分无样式）。
- **不要**改 `eslint.config.js`（config-protection hook）。
- 测试桩注意：sonner **不在** `test-setup.ts` 全局 mock，各测试文件自行 `vi.mock('sonner', ...)`（约 69 个测试文件提及，38 个断言 `toHaveBeenCalledWith`）。改动被测试直接 mock 的模块时同步更新对应测试。
- 本次不删 headlessui 依赖（4 个抽屉仍用）；不动 `release/win7` 分支。
- 无新增 i18n key（新组件文案均由调用方传入字符串，沿用各调用处既有文案）。

---

## 现状事实（调研结论，2026-12-31）

| 领域 | 现状 |
|---|---|
| toast | sonner 直调 **517 处 / 107 业务文件**（error 309、success 149、info 29、warning 29、loading 1）；64 处 `toast.error(... .message)` 直出；`reportActionFailure.ts` 是唯一半封装但仅 1 处生产调用；Toaster 未配 `visibleToasts`；无 dedupe |
| 基础件 | `ErrorState`（6 处用，硬编码 red 调色板 9 处）、`LoadingState`（5 处）、`RetryButton`（2 处，硬编码 blue 3 处）；**无**统一 Notice/Banner、**无** EmptyState；`ChatNoticeStack.tsx:101-102` 恒渲染空 `border-b` 行 |
| Badge | `Badge.tsx` 4 变体里 3 个引用不存在的 token（`text-primary-foreground` 等）；`secondary` token 是绿色（与 success 撞色）、`accent` 是琥珀（与 warning 撞色）；无 success/warning/info 变体；`SkillScoreBadge.tsx` 14 处 + `SessionUsageBadge.tsx` 2 处原生调色板 |
| 弹窗 | 基座三套并存：headlessui（`shared/ui/Modal.tsx` 被 16 文件用 + 7 个直用 headlessui 的弹窗/抽屉）、Radix `shared/ui/Dialog/`（22 个业务弹窗在用）、手写 `fixed inset-0`（生产源码 40 处）；`ExecutionModePicker` 手写无 a11y modal，仅 `PlanApprovalBar.tsx:367-372` 一处调用，文案混排「任务复杂度 ambiguous」 |

---

## Task 1: notify() 封装 + Toaster 上限 + sonner 直调棘轮

**Files:**
- Create: `src/shared/lib/notify.ts`
- Create: `src/shared/lib/__tests__/notify.test.ts`
- Modify: `src/app/providers/ToastProvider.tsx`（`visibleToasts={MAX_VISIBLE_TOASTS}`；`auditToastProviderGovernance` 默认 maxToasts 5 → `MAX_VISIBLE_TOASTS`）
- Modify: `src/app/providers/__tests__/ToastProvider.p151.test.ts`（默认 5 → 4）
- Modify: `src/shared/lib/reportActionFailure.ts`（`toast.error(message)` → `notify.error(message, { dedupeKey: \`action-failure:${context}\` })`，删 sonner import）
- Modify: `src/shared/lib/__tests__/reportActionFailure.test.ts`、`src/shared/lib/__tests__/reportActionFailure.p179.test.ts`
- Create: `src/__tests__/notifyGuard.guard.test.ts`

**接口（后续任务/调用方使用）：**

```ts
// src/shared/lib/notify.ts
import { toast } from 'sonner';

export type NotifyTone = 'success' | 'error' | 'info' | 'warning';

export interface NotifyOptions {
  /** 同键提示互相替换（sonner id 机制），避免同错重复堆叠 */
  dedupeKey?: string;
  description?: string;
  duration?: number;
}

/** 同屏最多可见 toast 数（ToastProvider 与 notify 共用单一来源） */
export const MAX_VISIBLE_TOASTS = 4;

export interface Notify {
  success(message: string, options?: NotifyOptions): string | number;
  error(message: string, options?: NotifyOptions): string | number;
  info(message: string, options?: NotifyOptions): string | number;
  warning(message: string, options?: NotifyOptions): string | number;
}

export const notify: Notify;
```

实现要点：内部 `emit(tone, message, options)` 调 `toast[tone](message, { ...(dedupeKey ? { id: dedupeKey } : {}), ... })`；只在传了对应字段时才带该 option 键（保持 `toHaveBeenCalledWith` 类断言友好）。

- [x] **步骤 1（RED）**：写 `notify.test.ts`：mock `sonner`（`vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() } }))`），断言 ① 四 tone 分派正确；② `dedupeKey` → 第二参含 `{ id: 'k' }`；③ 无 options 时第二参为 `{}`；④ `description/duration` 透传；⑤ `MAX_VISIBLE_TOASTS === 4`。同时写 `notifyGuard.guard.test.ts`（见步骤 4）。跑：`npx vitest run src/shared/lib/__tests__/notify.test.ts src/__tests__/notifyGuard.guard.test.ts` → FAIL（模块不存在）。
- [x] **步骤 2（GREEN）**：实现 `notify.ts`；改 `ToastProvider.tsx`（`import { MAX_VISIBLE_TOASTS } from '../../shared/lib/notify'`，Toaster 加 `visibleToasts={MAX_VISIBLE_TOASTS}`，审计函数默认值 5 → `MAX_VISIBLE_TOASTS`）；改 `ToastProvider.p151.test.ts` 期望 4；改 `reportActionFailure.ts` 走 `notify.error(..., { dedupeKey })`。
- [x] **步骤 3**：更新 `reportActionFailure.test.ts` / `.p179.test.ts` 的 `toHaveBeenCalledWith` 断言（新增第二参 `expect.objectContaining({ id: expect.stringContaining('action-failure:') })`）。跑 `npx vitest run src/shared/lib/__tests__/ src/app/providers/__tests__/ToastProvider.p151.test.ts src/app/providers/__tests__/ToastProvider.test.tsx` → PASS。
- [x] **步骤 4**：`notifyGuard.guard.test.ts` —— 扫描 src 生产源码（跳过 `__tests__`/`*.test.*`），收集 `from 'sonner'` 文件集合；断言 ⊆ `BASELINE`（**107 个文件路径清单**：即当前 108 减 `src/shared/lib/reportActionFailure.ts`，实现时用 `grep -rl "from 'sonner'" src --include=*.ts --include=*.tsx | grep -v __tests__ | grep -v '\.test\.'` 生成，含 `src/app/providers/ToastProvider.tsx` 与 `src/shared/lib/notify.ts` 两个白名单项）。失败信息列出新增文件并提示「改用 shared/lib/notify」。
- [x] **步骤 5**：`npx eslint src/shared/lib/notify.ts src/app/providers/ToastProvider.tsx src/shared/lib/reportActionFailure.ts` + `npx tsc --noEmit` → 0 error。commit：`feat(ui): notify() 统一通知封装 + Toaster 可见上限 + sonner 直调棘轮`。

---

## Task 2: 共享基础件 Notice / EmptyState + ErrorState/RetryButton token 化 + ChatNoticeStack 空边框修复

**Files:**
- Create: `src/shared/ui/Notice/Notice.tsx`、`src/shared/ui/Notice/index.ts`、`src/shared/ui/__tests__/Notice.test.tsx`
- Create: `src/shared/ui/EmptyState/EmptyState.tsx`、`src/shared/ui/EmptyState/index.ts`、`src/shared/ui/__tests__/EmptyState.test.tsx`
- Modify: `src/shared/ui/index.ts`（追加 `export { Notice } from './Notice/Notice'; export { EmptyState } from './EmptyState/EmptyState';`——检查 `uiIndex.p146.test.ts` 是否断言桶导出清单并同步）
- Modify: `src/widgets/chat/ChatNoticeStack.tsx`（删 101-102 空 div；检查 `ChatNoticeStack.test.tsx` / `.p193.test.ts`）
- Modify: `src/shared/ui/ErrorState/ErrorState.tsx`（原生色 → `bg-error/5 border-error/30 text-text`；按钮 → `bg-error text-text-inverse hover:bg-error/90 focus-visible:outline-error`）
- Modify: `src/shared/ui/RetryButton/RetryButton.tsx`（`bg-blue-600 hover:bg-blue-700 outline-blue-500` → `bg-primary hover:bg-primary-hover outline-primary`）
- 采用（有界迁移 4 处，文案逐字保持）：
  - `src/widgets/session/SessionList.tsx:78`「暂无对话记录」→ `<EmptyState title="暂无对话记录" compact />`
  - `src/widgets/session/ArchivesModal.tsx:131`「该会话暂无压缩归档」→ `<EmptyState title="该会话暂无压缩归档" compact />`；同文件 error alert（`role="alert"` 那个 div）→ `<Notice tone="error">{error}</Notice>`（保留 `mb-3` 等间距）
  - `src/widgets/welcome/ModelPicker.tsx:122` → `<EmptyState title={t('welcome.model.empty')} compact />`
- Test: 对应既有测试文件（`SessionList.test.tsx`、`ArchivesModal.test.tsx`、`ModelPicker` 测试），文案不变应全绿；红了就查 DOM 结构断言。

**接口：**

```tsx
// src/shared/ui/Notice/Notice.tsx
export type NoticeTone = 'info' | 'warning' | 'error' | 'success';
export interface NoticeProps {
  tone?: NoticeTone;                 // 默认 'info'
  children: ReactNode;
  icon?: ReactNode | false;          // 默认按 tone 给 lucide 图标（Info/AlertTriangle/AlertCircle/CheckCircle2）；false 隐藏
  actions?: ReactNode;               // 右侧动作区
  className?: string;
}
```
- 容器基类：`flex items-start gap-2 rounded-md border px-3 py-2 text-sm text-text`
- 四档：`info: border-info/40 bg-info/5（icon text-info）` `warning: border-warning/40 bg-warning/5` `error: border-error/40 bg-error/5` `success: border-success/40 bg-success/5`
- `role`：`error` → `alert`，其余 → `status`（配 `data-tone` 便于测试）。

```tsx
// src/shared/ui/EmptyState/EmptyState.tsx
export interface EmptyStateProps {
  title: string;
  description?: string;
  icon?: ReactNode;
  action?: ReactNode;
  compact?: boolean;      // true: px-3 py-4 text-xs；false: px-6 py-8 text-sm
  className?: string;
}
```
- 容器：`flex flex-col items-center justify-center gap-1 text-center text-text-muted` + compact 档位；title `font-medium text-text-secondary`。

- [x] **步骤 1（RED）**：写 `Notice.test.tsx`（四 tone 渲染/role/icon=false/actions）、`EmptyState.test.tsx`（title+description+action+compact 档位）。跑 → FAIL。
- [x] **步骤 2（GREEN）**：实现两个组件 + 两个 index；桶导出（**不**新增 audit 脚手架）。
- [x] **步骤 3**：ChatNoticeStack 删空行 + run `npx vitest run src/widgets/chat/__tests__/ChatNoticeStack.test.tsx src/widgets/chat/__tests__/ChatNoticeStack.p193.test.ts`。
- [x] **步骤 4**：ErrorState / RetryButton token 化 + 4 处采用；跑 `npx vitest run src/shared/ui/__tests__/ErrorStateIndex.p147.test.ts src/shared/ui/__tests__/RetryButton*.test.ts src/widgets/session/__tests__/ src/widgets/welcome/__tests__/ src/shared/ui/__tests__/uiIndex.p146.test.ts`。
- [x] **步骤 5**：`npx eslint` 相关文件 + `npx tsc --noEmit`；commit：`feat(ui): Notice/EmptyState 基础件 + ErrorState/RetryButton 语义 token 化 + ChatNoticeStack 空边框行修复`。

---

## Task 3: Badge 语义词表 + 徽章原生色迁移 + palette 棘轮下调

**Files:**
- Modify: `src/shared/ui/Badge.tsx`
- Modify: `src/widgets/skills/SkillScoreBadge.tsx`
- Modify: `src/widgets/chat/SessionUsageBadge.tsx`
- Modify: `src/__tests__/tailwindPalette.guard.test.ts`（BASELINE 929 → 实测新值，预计 929 − 12（Task2 ErrorState 9 + RetryButton 3）− 16（本任务）= 901；**以实测为准**）
- Test: `src/shared/ui/__tests__/Badge.test.tsx` 增补变体断言；`SkillScoreBadge`/`SessionUsageBadge` 已有测试跑绿

**Badge 变体重写（全部换成合法语义 token，修掉引用不存在 token 的问题）：**

```ts
export type BadgeVariant =
  | 'default' | 'secondary' | 'outline' | 'destructive' // 兼容旧名
  | 'success' | 'warning' | 'info';
const VARIANT_CLASSES: Record<BadgeVariant, string> = {
  default: 'bg-primary/10 text-primary',
  secondary: 'bg-bg-muted text-text-secondary',   // 中性档，不再与 success 绿撞色
  outline: 'border border-border text-text',
  destructive: 'bg-error/10 text-error',
  success: 'bg-success/10 text-success',
  warning: 'bg-warning/10 text-warning',
  info: 'bg-info/10 text-info',
};
```
（`formatBadgeVariantSummary/Json`、`auditBadgeGovernance` 保留原签名，`Badge.test.tsx` 兼容。）

**SkillScoreBadge**：`tierColors` → `hot: 'bg-success/10 text-success'`、`warm: 'bg-warning/10 text-warning'`、`cold: 'bg-bg-muted text-text-secondary'`；`text-gray-500 dark:text-gray-400` → `text-text-secondary`。
**SessionUsageBadge**：`text-emerald-600 dark:text-emerald-400` → `text-success`。

- [x] **步骤 1（RED）**：`Badge.test.tsx` 增补：各变体渲染含对应语义类（如 `success` → `bg-success/10`、`text-success`；`destructive` → `bg-error/10`）。跑 → FAIL（新变体不存在）。
- [x] **步骤 2（GREEN）**：重写 `Badge.tsx`；迁移两个徽章组件。
- [x] **步骤 3**：`npx vitest run src/shared/ui/__tests__/Badge*.test.ts* src/widgets/skills/ src/widgets/chat/__tests__/SessionUsageBadge*` → PASS。
- [x] **步骤 4**：跑 `npx vitest run src/__tests__/tailwindPalette.guard.test.ts`，按失败信息里的实测总数下调 `BASELINE` 到实测值，重跑 PASS。
- [x] **步骤 5**：`npx eslint` + `npx tsc --noEmit`；commit：`feat(ui): Badge 语义变体 + 徽章原生色迁移 + palette 棘轮下调`。

---

## Task 4: 弹窗基座收敛 Radix Dialog + ExecutionModePicker 内联进 PlanApprovalBar

**Files:**
- Modify: `src/shared/ui/Modal.tsx`（重写为 Radix 实现，**对外 API 不变**：`ModalProps{isOpen,onClose,title?,children,footer?,size?:'md'|'lg'|'xl'}`，16 个调用方零改动）
- Modify: `src/features/task-brief/TaskBriefDialog.tsx`（headlessui → Radix）
- Modify: `src/widgets/session/ArchivesModal.tsx`（headlessui → Radix）
- Modify: `src/features/theme/CssThemeModal.tsx`（headlessui → Radix）
- Modify: `src/pages/chat/PlanApprovalBar.tsx`（内联执行模式选择；删 `ExecutionModePicker` import / `modePickerDismissed` / `showModePicker`）
- Delete: `src/components/ExecutionModePicker.tsx`、`src/components/__tests__/ExecutionModePicker.test.tsx`
- Modify: `src/pages/chat/__tests__/PlanApprovalBar.mode-recommendation.test.tsx`（重写 ask_user 用例为内联选择）
- Create: `src/__tests__/modalBase.guard.test.ts`

**Modal 重写要点**：用 `./Dialog` 导出的 `Dialog`(Root)/`DialogPortal`/`DialogOverlay`/`DialogTitle` 拼装（Content 直接用 `@radix-ui/react-dialog` 的 `DialogPrimitive.Content` 或桶内扩展），保留 `SIZE_CLASSES` 与视觉（`rounded-xl bg-surface-elevated dark:bg-surface shadow-xl`、header/content/footer 三段、ghost X 关闭钮）；Content 类 `fixed left-1/2 top-1/2 z-50 w-full ${SIZE_CLASSES[size]} -translate-x-1/2 -translate-y-1/2 overflow-hidden ... animate-fade-enter focus:outline-none max-h-[90vh] overflow-y-auto`。`title` 为空时渲染 `sr-only` 的 `DialogTitle`（`对话框`）避免 Radix a11y 告警。Radix 自带 Esc/点遮罩关闭 → `onOpenChange(open => { if (!open) onClose() })`。

**三个弹窗迁移要点**：逐一用 `@radix-ui/react-dialog` 原语替换 `Dialog/Transition` 包装；保持布局/尺寸/关闭行为与既有 data-testid；`Transition` 动画用 `animate-fade-enter` 替代。`GitDiffDrawer` / `EffectiveRulesDrawer` / `RuleEditorShell` / `AiRulePatchDrawer` 四个抽屉**本批不动**（进守卫基线，只降不升）。

**PlanApprovalBar 内联选择**（删除混排文案「任务复杂度 ambiguous」，无新 i18n key）：
- 删除 `modePickerDismissed` 状态与 `showModePicker`；`ask_user && modeOverride === null` 时在批准栏内联渲染：
  - `<div data-testid="plan-mode-chooser" className="flex items-center gap-1.5 shrink-0">` 两个按钮：`data-testid="plan-mode-choose-single"` 文案「单 agent（串行）」、`data-testid="plan-mode-choose-multi"` 文案「编排模式（并行）」，点击 `setModeOverride('single'|'multi')`；
  - `executionModeReasoning` 非空时在栏下渲染一行解释 `data-testid="plan-mode-reasoning"`（`text-xs text-text-secondary`）；
  - 批准按钮既有 disabled 条件（`recommendedExecutionMode === 'ask_user' && modeOverride === null`）不变 → 选择后启用。
- 删除 `plan-mode-pending` / `plan-mode-select-open` 旧分支与 `<ExecutionModePicker/>`；`ExecutionMode` 类型改从本文件导出或内联 `type ExecutionMode = 'single' | 'multi'`（删除组件后全仓 grep 确认无引用）。
- `PlanApprovalBar.mode-recommendation.test.tsx`：重写为——ask_user → `plan-mode-chooser` 直接出现（无 dialog/无「取消（保留 plan 待审阅）」/无 `plan-mode-select-open`）；点 `plan-mode-choose-single` → `modeOverride` 生效批准按钮启用；reasoning 内联显示；新推荐到达重置 override；单/编排推荐行为不变。

**守卫 `modalBase.guard.test.ts`（两条棘轮，只降不升）：**
1. 生产源码 `@headlessui/react` importers ⊆ `['src/widgets/sidebar/sections/GitDiffDrawer.tsx', 'src/features/rules/EffectiveRulesDrawer.tsx', 'src/features/rules/RuleEditorShell.tsx', 'src/features/rules/AiRulePatchDrawer.tsx']`；
2. 生产源码 `fixed inset-0` 出现总数 ≤ 实测值（当前 40；本任务完成后按实测重新统计写入，只降不升；失败信息列 top 文件）。

- [x] **步骤 1（RED）**：先写 `modalBase.guard.test.ts`（基线先填当前值 8 文件/40 处，改完再收紧）+ 重写 `PlanApprovalBar.mode-recommendation.test.tsx` 新用例。跑 `npx vitest run src/pages/chat/__tests__/PlanApprovalBar.mode-recommendation.test.tsx` → FAIL（chooser 不存在）。
- [x] **步骤 2（GREEN）**：改 `PlanApprovalBar.tsx` 内联选择；删 `ExecutionModePicker.tsx` 及其测试；跑该测试 PASS。
- [x] **步骤 3**：重写 `Modal.tsx` 为 Radix 实现；跑 `npx vitest run src/shared/ui/__tests__/Modal.test.tsx src/shared/ui/__tests__/Modal.p184.test.ts` 及 16 个调用方的相关测试（至少：`TodoExtractDialog`、`CreateGoalModal`、`ForkTreeModal`、`NewMemoryModal`、`WorkspaceBindModal`、`AddProjectDialog`、`DeleteProjectDialog`、`WikiSettingsDialog`、`PresentationDialog`、`RewindDialog` 等各自 __tests__）。
- [x] **步骤 4**：转换 `TaskBriefDialog` / `ArchivesModal` / `CssThemeModal`；跑各自测试（`src/features/task-brief/__tests__/`、`src/widgets/session/__tests__/ArchivesModal.test.tsx`、`src/features/theme/__tests__/`）。
- [x] **步骤 5**：`grep -rn "from '@headlessui/react'\|fixed inset-0" src --include=*.tsx | grep -v __tests__ | grep -v '\.test\.'` 实测新值 → 收紧 `modalBase.guard.test.ts` 两条基线，重跑 PASS。
- [x] **步骤 6**：`npx eslint` 改动文件 + `npx tsc --noEmit`；commit：`refactor(ui): 弹窗基座收敛 Radix Dialog + ExecutionModePicker 内联进 PlanApprovalBar`。

---

## Task 5: 收尾验证

- [x] 全量前端回归 `npx vitest run src/`（后台跑完整日志，失败逐条修）。
- [x] `node scripts/architecture-check.mjs`。
- [x] `npx tsc --noEmit`、改动文件 `npx eslint`。
- [x] 更新本计划勾选状态；写交付总结（含各守卫基线前后数值）。

## 风险评估

| 风险 | 缓解 |
|---|---|
| Radix Modal 重写破坏 16 个调用方既有测试（role/dom 结构差异） | headlessui Dialog 与 Radix 都提供 role=dialog + 焦点陷阱 + Esc；逐个跑消费方测试；按测试修实现而非放宽断言 |
| `toHaveBeenCalledWith` 断言因 notify 增加第二参失败 | Task 1 步骤 3 显式更新两处 reportActionFailure 测试；notify 仅在传 option 时带键 |
| 采用 EmptyState/Notice 改动 DOM 结构触发测试断言 | 文案逐字保持；只换包裹元素；先跑对应测试 |
| palette 基线计算错（Task 2 未落地就数） | 严格按 Task 顺序执行；用守卫测试失败信息里的实测值写回 |
| 并发会话占用归档 § 编号 | 归档阶段以 origin/main 实际编号为准（§266 已被占用，本批预计 §267，撞号顺延） |

## 交付总结（2026-12-31）

**提交**：Task 1 `527756008`、Task 2 `b235d81ef`、Task 3 `ffe231415`、Task 4 `3d8dd9062`。

**任务落地**：

- Task 1：`shared/lib/notify.ts` 统一通知封装（四 tone + `dedupeKey` → sonner `{ id }` + `MAX_VISIBLE_TOASTS = 4`）；`ToastProvider` 加 `visibleToasts={MAX_VISIBLE_TOASTS}`；`reportActionFailure.ts` 改走 `notify.error`；新增 `notifyGuard.guard.test.ts` 棘轮。
- Task 2：新增 `shared/ui/Notice`（四 tone）与 `shared/ui/EmptyState`（title/description/action/compact）基础件并桶导出；`ErrorState` / `RetryButton` 语义 token 化 + 4 处采用；`ChatNoticeStack` 空边框行修复。
- Task 3：`Badge` 增补 success/error 等语义变体并重写；两个徽章组件原生色迁移到语义 token；`tailwindPalette` 基线下调。
- Task 4：`shared/ui/Modal` 重写为 Radix Dialog 基座（16 个调用方零改动全绿）；`TaskBriefDialog` / `ArchivesModal` / `CssThemeModal` 三弹窗从 `@headlessui/react` 迁移到 Radix Dialog 原语；`ExecutionModePicker` 组件删除，`ask_user` 内联为 `PlanApprovalBar` 批准栏二选一（`plan-mode-chooser`）+ `plan-mode-reasoning` 行；新增 `modalBase.guard.test.ts` 两条棘轮。

**守卫基线前后数值**：

| 守卫 | 前 | 后 |
|---|---|---|
| `notifyGuard.guard.test.ts`（sonner 直调文件集） | 108 文件 | 108 文件 Set（`reportActionFailure.ts` 迁出 −1，`notify.ts` 白名单 +1；行为面净减 1 个直调文件） |
| `tailwindPalette.guard.test.ts`（BASELINE 处数） | 929 | 895 |
| `modalBase.guard.test.ts`（headlessui importers） | 8 文件 | 4 文件 Set（余 4 抽屉：GitDiffDrawer / EffectiveRulesDrawer / RuleEditorShell / AiRulePatchDrawer） |
| `modalBase.guard.test.ts`（`fixed inset-0` 处数） | 40 | 31 |

**收尾验证**：全量 `npx vitest run src/` → 1494 文件 / 8105 通过（3 skipped）/ 0 失败；`node scripts/architecture-check.mjs` → All files within limits；`npx tsc --noEmit` exit 0；改动文件 `npx eslint` exit 0。
