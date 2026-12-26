# 审批 / 步骤确认 Dock 化（ApprovalDock + StepConfirm 非模态）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 承接 §254「提问内联化」，把 `ApprovalDialog`（全局强模态）与 `StepConfirmDialog`（fixed 全屏遮罩）改为 composer 上方非模态面板，使三类挂起交互（审批 > 提问 > 步骤确认）的呈现形态统一（对齐 deepseek-harness ApprovalPanel composer 接管 / opencode SessionPermissionDock）。

**Architecture:** 与 QuestionDock 同构分层。① `ApprovalForm`（表单主体抽取，参数化 testId/role/escape 行为，去掉抢焦点）；② `ApprovalDock`（Chat 页 composer 上方非模态面板，`permissionForSession` 按会话取数，`permissionState.dockSessionId` 防双显）；③ 全局 `ApprovalDialog` 降级为右下角非模态浮动兜底卡（Dock 接管本会话时让位），OS 通知 effect 保留在全局组件；④ `StepConfirmDialog` 仅去掉 fixed 全屏遮罩改为内联面板（仅在 Chat 页渲染，无需会话级登记）；⑤ `PendingInteractionBanner` 不改（审批项保留其倒计时行 —— ApprovalForm 无倒计时，banner 提供「剩余 m:ss」）。

**Tech Stack:** React + zustand + vitest。

**Spec：** §254 `docs/technical/254-ask-dock-inline-interactions.md` 第八节后续里程碑第 1 条（「ApprovalDialog / StepConfirmDialog 的 Dock 化（保持模态）」）。

## Global Constraints

- **行为不变面**：`permissions_answer` 提交语义（`invoke('permissions_answer', {requestId, approved, remember, rememberScope, rememberDuration, reason})` → 无论成败 `resolve()` 全清）；Esc/Ctrl+Enter 键位仅在焦点落入面板后生效；OS 通知（`notifyApproval`）仍由全局 `ApprovalDialog` 的 requestId effect 触发（Dock 不重复通知）。
- **E2E 兼容**：`tests/electron/tiers/stub/smoke/permission.spec.ts` 定位 `[data-testid="permission-approval-dialog"]` —— ApprovalForm 的 `testId` 参数在 Dock 与浮动卡两处都传 `permission-approval-dialog`（`approval-dock` 作为 Dock 外层包装 testid）。该 spec 在 CI stub-smoke 当前被 beforeAll 跳过，但选择器保持兼容。
- **Escape 语义**：浮动卡（全局兜底）= 拒绝（旧行为，测试兼容）；Dock 内 = **不决定**（`escapeBehavior='ignore'` —— 审批是安全决定，误按 Esc 不应替用户拒绝；与 QuestionDock 的 Esc=收起不提交同哲学）。
- **棘轮**：`src/pages/Chat.tsx`（baseline 924）本次 +2 行（import + JSX）→ 同步 bump 到 926（仅此条目）。`ApprovalDialog.tsx` / `permissionState.ts` / `StepConfirmDialog.tsx` / `index.ts` 不在基线；新文件 ≤800 行。
- 后端零改动。
- 测试：`npx vitest run <file>`；`npx tsc --noEmit`；`npx eslint <files>`；`node scripts/architecture-check.mjs`。

---

### Task 1: permissionState dockSessionId

**Files:**
- Modify: `src/entities/permission/permissionState.ts`
- Modify: `src/entities/permission/__tests__/permissionState.test.ts`

**Interfaces:**
```ts
export interface PermissionState {
  // …既有字段…
  /** 2026-12-26：Chat 页 ApprovalDock 当前挂载的会话（全局浮动 ApprovalDialog 据此让位） */
  dockSessionId: string | null;
  /** 2026-12-26：ApprovalDock 挂载/卸载时登记（null=无 Dock） */
  setDockSession: (sessionId: string | null) => void;
}
/** 取指定会话的挂起审批请求（Dock 用；区别于 currentRequest 的"首个待批"语义） */
export function permissionForSession(
  state: Pick<PermissionState, 'pendingBySession'>,
  sessionId: string | null | undefined,
): PendingPermissionRequest | null; // pendingBySession[sessionId ?? '__global__'] ?? null
```

- [ ] Step 1: `permissionState.test.ts` 追加 describe：默认 null / set 可读可清 / `permissionForSession` 只返回目标会话 / pendingBySession 变更不动 dockSessionId。
- [ ] Step 2: 实现 store 字段与辅助函数，测试转绿。

---

### Task 2: ApprovalForm 抽取 + ApprovalDock + ApprovalDialog 浮动兜底

**Files:**
- Create: `src/widgets/permission/ApprovalForm.tsx`
- Create: `src/widgets/permission/ApprovalDock.tsx`
- Create: `src/widgets/permission/__tests__/ApprovalDock.test.tsx`
- Modify: `src/widgets/permission/ApprovalDialog.tsx`（改为浮动兜底卡）
- Modify: `src/widgets/permission/__tests__/ApprovalDialog.test.tsx`（追加 Dock 让位 2 条用例）
- Modify: `src/widgets/permission/index.ts`（导出 ApprovalDock / ApprovalForm）
- Modify: `src/pages/Chat.tsx`（`<ApprovalDock sessionId={currentSessionId} />` 挂在 `<QuestionDock>` 之前；bump 基线 924→926）

**Interfaces:**
```ts
// ApprovalForm.tsx
export interface ApprovalFormProps {
  request: PendingPermissionRequest;
  /** Escape 行为：'deny'=拒绝（默认，旧模态语义）；'ignore'=不决定（Dock 用） */
  escapeBehavior?: 'deny' | 'ignore';
  outerClassName?: string;
  cardClassName?: string;
  testId?: string;        // 默认 'permission-approval-dialog'
  role?: 'dialog' | 'region';
}
export function ApprovalForm(props: ApprovalFormProps): JSX.Element;
```
DOM 两层（保持既有测试 `getByTestId('permission-approval-dialog').parentElement` 触发键事的写法）：外层 `<div className={outerClassName} onKeyDown={onKeyDown}>` → 内层 `<div role aria-label={t('permission.title')} data-testid={testId} className={cardClassName}>…原 ApprovalDialog 卡片全部内容…`。
- `ApprovalDialog.tsx`：保留 notify effect（requestId 驱动）；`currentRequest` 为空 → null；`dockSessionId != null && (currentRequest.session_id ?? null) === dockSessionId` → null（让位）；否则浮动卡 `<ApprovalForm … escapeBehavior="deny" outerClassName="fixed bottom-4 right-4 z-50 w-full max-w-2xl" testId="permission-approval-dialog" role="dialog" />`（无遮罩、无抢焦点）。
- `ApprovalDock.tsx`（镜像 QuestionDock，无折叠态）：
  ```tsx
  export function ApprovalDock({ sessionId }: { sessionId: string | null | undefined }) {
    const request = usePermissionState((s) => permissionForSession(s, sessionId));
    const setDockSession = usePermissionState((s) => s.setDockSession);
    useEffect(() => { setDockSession(sessionId ?? null); return () => setDockSession(null); }, [sessionId, setDockSession]);
    if (!request) return null;
    return (
      <div data-testid="approval-dock" className="mx-auto mb-1.5 max-w-3xl">
        <ApprovalForm request={request} escapeBehavior="ignore" cardClassName="rounded-radius-sm border border-border bg-bg-subtle px-3 py-2" testId="permission-approval-dialog" role="region" />
      </div>
    );
  }
  ```

**测试（ApprovalDock.test.tsx）**：无请求不渲染 / dockSessionId 注册与清理 / 会话隔离（别的会话的请求不显示）/ 点「允许」invoke permissions_answer 并清 store / Ctrl+Enter 允许 / **Escape 不发任何请求（不决定）** / 键事在面板内（`permission-approval-dialog` 或 parentElement）触发；ApprovalDialog.test 追加：dock 接管本会话时浮动卡不渲染 / Dock 接管别的会话时仍渲染。

- [ ] Step 1: 创建 `ApprovalForm.tsx`（搬入 ApprovalDialog 全部表单逻辑：remember 三态 / deny 反馈两步 / project-allow / diff / 插件与子代理上下文；去掉 `overlayRef.focus()` 抢焦点与 `data-autofocus-overlay`）。
- [ ] Step 2: 重写 `ApprovalDialog.tsx` 为浮动兜底卡（notify effect 保留在全局组件）；既有 30+ 测试全绿。
- [ ] Step 3: 创建 `ApprovalDock.tsx` + `ApprovalDock.test.tsx`（含 Esc=ignore 回归）。
- [ ] Step 4: `Chat.tsx` 挂载 + index 导出 + bump 基线 926。
- [ ] Step 5: `npx vitest run src/widgets/permission src/entities/permission src/widgets/chat/__tests__/PendingInteractionBanner.test.tsx` + tsc + eslint + 棘轮，commit。

---

### Task 3: StepConfirmDialog 非模态化

**Files:**
- Modify: `src/components/StepConfirmDialog.tsx`（去掉 `fixed inset-0` 遮罩层，改内联 dock 样式；保留 `step-confirm-dialog` 及全部子 testid；删除 `step-confirm-dialog-overlay` testid）
- Modify: `src/components/__tests__/StepConfirmDialog.test.tsx`（追加一条「非模态」断言 + 既有 15 条全绿）

- [ ] Step 1: 改外层容器 `mx-auto mb-1.5 max-w-3xl` + 卡片 `rounded-radius-sm border border-warning/40 bg-bg-subtle px-3 py-2 space-y-2`（紧凑内边距）；`step-confirm-dialog-overlay` 移除。
- [ ] Step 2: 测试追加 `expect(screen.getByTestId('step-confirm-dialog').closest('.fixed.inset-0')).toBeNull()`；`npx vitest run src/components/__tests__/StepConfirmDialog.test.tsx`；commit。

---

### Task 4: 文档归档

**Files:**
- Modify: `docs/technical/254-ask-dock-inline-interactions.md`（追加「九、审批/步骤确认 Dock 化」章节；更新「八、边界与后续里程碑」把该条标为已落地）
- Modify: `docs/technical/README.md`（254 行描述追加审批/步骤确认）
- Delete: `docs/plans/2026-12-26_approval-step-dock.md`

- [ ] Step 1: 文档 + 删计划文件；commit：`docs(technical): §254 补审批/步骤确认 Dock 化`。

## 验证清单

- [ ] `npx vitest run src/widgets/permission src/entities/permission src/components/__tests__/StepConfirmDialog.test.tsx src/widgets/chat/__tests__/PendingInteractionBanner.test.tsx src/widgets/question src/features/pending-interaction`
- [ ] `npx tsc --noEmit`；`npx eslint <changed>`；`node scripts/architecture-check.mjs`
- [ ] 全绿后 push + PR（main）→ CI → merge → win7 cherry-pick 同步
