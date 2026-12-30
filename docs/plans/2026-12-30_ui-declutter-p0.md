# Sage UI 去杂乱 P0 批次（批次 A）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按 `/home/fz/project/agent` 的对标结论，清理 Sage Chat 页底部面板堆叠、挂起交互重复出口、全局横幅无序叠加、隐形审计 DOM 和上下文指标冗余。

**Architecture:** 纯前端（src/）改动，不触后端。5 个相互独立的任务：① ActivityTray 聚合底部 4 个运行态面板；② 挂起交互按 request_id 单一出口；③ 全局横幅治理（SystemStatusRegion 单槽 + 深色主题修复 + UpdateDialog 非阻塞 notice）；④ 清理隐形审计 DOM + 默认文案 i18n；⑤ 上下文指标收敛。

**Tech Stack:** React 18 + TypeScript + Vite + zustand + sonner + lucide-react；测试 vitest + @testing-library/react。

**Spec:** 本计划即 spec（对标分析结论见各 Task 的「理由」段）。

## Global Constraints

- worktree: `/home/fz/project/sage/.worktrees/feat-ui-declutter-p0`，分支 `feat/ui-declutter-p0`（基于 main `0c5de1a9b`）。
- `src/pages/Chat.tsx` 架构棘轮基线 926 行（architecture-baseline.json）：改动后只降不升，基线文件不需改。
- 共享 UI 基座（src/shared/ui、src/widgets）用 `useOptionalT`（无 I18n Provider 时回退 zh 词典），页面级组件用 `useI18n`。
- i18n：`TranslationKey = keyof typeof zh`，新增键 zh/en 同步加（zh 在 `src/shared/lib/i18n/dictionaries/`，en 同名镜像）。
- 颜色守卫（tailwindBgTokens.guard / tailwindPalette.guard）：bg 色只允许主题 token 形式（`bg-warning/10`、`bg-error/10`、`bg-success/10`）。不得引入裸色值。
- eslint.config.js 受 config-protection hook 保护，不可改。
- 每个 Task 结束跑对应 vitest 并 conventional commit。
- 进度报告与总结用中文。

---

### Task 1: ActivityTray —— 底部 4 面板收口为胶囊 + 可展开托盘

**理由（对标 ZCode ConversationStatusPanel）：** Chat 底部当前叠放 ActiveAgentIndicator / WaveBar / SubagentLivePanel / RunSummaryPanel 四个面板（Chat.tsx:744-769），运行中/空闲时占位不一、视觉杂乱。收口为一行胶囊（默认折叠），run 结束自动展开一次展示摘要，新 run 开始时自动收回。

**Files:**
- Create: `src/widgets/chat/ActivityTray.tsx`
- Create: `src/widgets/chat/__tests__/ActivityTray.test.tsx`
- Modify: `src/widgets/chat/index.ts`（加导出）
- Modify: `src/pages/Chat.tsx:744-769`（4 面板整块替换为 `<ActivityTray … />`）
- Modify: `src/shared/lib/i18n/dictionaries/chatAndSider.ts`（zh + en 加 `activityTray.*`）

**Interfaces:**
- Consumes: `ActiveAgentIndicator`（props `{agentId: string|null, iteration?: number, iterationOffset?: number, streamingState?: AgentEvent['state']|null}`）、`WaveBar({sessionId})`、`SubagentLivePanel({sessionId, board})`、`RunSummaryPanel({sessionId, board, onRerunFailed?})`、`TaskBoardState`（chatStreamStore.ts:155，有 `runId / plan / statuses / progress?: {total,done,running,queued,failed,cancelled,skipped?}`）、`fillTemplate(t, {var})`、`useOptionalT`。
- Produces: `ActivityTray` 组件，props：
  ```ts
  export interface ActivityTrayProps {
    sessionId: string | null
    board: TaskBoardState | null
    agentId: string | null
    iteration?: number
    iterationOffset?: number
    streamingState?: AgentEvent['state'] | null
    onRerunFailed?: () => void
  }
  ```

**i18n 新键（zh，同文件 en 同步）：**
```ts
'activityTray.running': '运行中 · 第 {round} 轮',
'activityTray.summary': '本次运行：完成 {done}/{total}',
'activityTray.summary_failed': ' · 失败 {failed}',
'activityTray.region': '运行详情',
```

- [x] **Step 1: 写失败测试** `src/widgets/chat/__tests__/ActivityTray.test.tsx`（6 用例）：
  1. `board=null && agentId=null && streamingState=null` → render 空（queryByTestId('activity-tray') null）。
  2. 有 board 时默认折叠：`activity-tray-toggle` 存在、`aria-expanded="false"`、`activity-tray-detail` 不存在。
  3. 点击 toggle → detail 出现、`aria-expanded="true"`。
  4. 运行中（agentId + iteration/iterationOffset）→ `activity-tray-summary` 文案含 `运行中 · 第 N 轮`（round = iteration + iterationOffset）。
  5. rerender 从 running → 结束（agentId=null，board 仍在）→ 自动展开（detail 出现）。
  6. 手动展开后再 rerender 保持展开（不因同 run 重复收起）。
  （board fixture：`{runId:'orch-1', plan:[], statuses:{}, progress:{total:3,done:2,running:0,queued:0,failed:1,cancelled:0}}` 等最小形状。）

- [x] **Step 2: 跑测试确认失败**：`npx vitest run src/widgets/chat/__tests__/ActivityTray.test.tsx` → module 不存在 FAIL。

- [x] **Step 3: 实现 ActivityTray.tsx**：
  ```tsx
  import { ChevronDown, Loader2 } from 'lucide-react';
  import { useEffect, useRef, useState } from 'react';

  import { fillTemplate } from '../../shared/lib/fillTemplate';
  import { useOptionalT } from '../../shared/lib/i18n';

  import { ActiveAgentIndicator } from './ActiveAgentIndicator';
  import { RunSummaryPanel } from './RunSummaryPanel';
  import { SubagentLivePanel } from './SubagentLivePanel';
  import { WaveBar } from './WaveBar';
  import type { TaskBoardState } from './chatStreamStore';
  // AgentEvent 类型来源与 ActiveAgentIndicator 的 streamingState 参数一致（见该文件 import）

  export interface ActivityTrayProps { /* 见 Interfaces */ }

  export function ActivityTray({ sessionId, board, agentId, iteration = 0, iterationOffset = 0, streamingState, onRerunFailed }: ActivityTrayProps) {
    const t = useOptionalT();
    const running = agentId != null || streamingState != null;
    const hasContent = running || board != null;
    const [expanded, setExpanded] = useState(false);
    const prevRunningRef = useRef(running);

    useEffect(() => {
      const prev = prevRunningRef.current;
      prevRunningRef.current = running;
      if (!prev && running) setExpanded(false);          // 新 run 开始 → 收起
      else if (prev && !running && board != null) setExpanded(true); // run 结束 → 展开摘要
    }, [running, board]);

    if (!hasContent) return null;

    const progress = board?.progress;
    const done = progress?.done ?? 0;
    const total = progress?.total ?? 0;
    const failed = progress?.failed ?? 0;
    const summary = running
      ? fillTemplate(t('activityTray.running'), { round: String(iteration + iterationOffset) })
      : fillTemplate(t('activityTray.summary'), { done: String(done), total: String(total) })
        + (failed > 0 ? fillTemplate(t('activityTray.summary_failed'), { failed: String(failed) }) : '');

    return (
      <div data-testid="activity-tray" className="mb-1.5">
        <button
          type="button"
          data-testid="activity-tray-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          className="mx-auto flex max-w-3xl w-full items-center gap-2 rounded-radius-sm border border-border bg-bg-subtle px-3 py-1 text-xs text-text-muted hover:bg-bg-hover"
        >
          {running
            ? <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" aria-hidden="true" />
            : <span className="h-2 w-2 shrink-0 rounded-full bg-success" aria-hidden="true" />}
          <span data-testid="activity-tray-summary" className="min-w-0 flex-1 truncate text-left">{summary}</span>
          <ChevronDown className={`h-3.5 w-3.5 shrink-0 transition-transform ${expanded ? 'rotate-180' : ''}`} aria-hidden="true" />
        </button>
        {expanded && (
          <div data-testid="activity-tray-detail" role="region" aria-label={t('activityTray.region')}>
            <ActiveAgentIndicator agentId={agentId} iteration={iteration} iterationOffset={iterationOffset} streamingState={streamingState} />
            {board && <WaveBar sessionId={sessionId} />}
            <SubagentLivePanel sessionId={sessionId} board={board} />
            <RunSummaryPanel sessionId={sessionId} board={board} onRerunFailed={onRerunFailed} />
          </div>
        )}
      </div>
    );
  }
  ```
- [x] **Step 4: `src/widgets/chat/index.ts` 加 `export { ActivityTray } from './ActivityTray';`**
- [x] **Step 5: Chat.tsx:744-769 整块替换**（4 面板 + 注释 → 一处挂载）：
  ```tsx
  <ActivityTray
    sessionId={currentSessionId}
    board={effectiveTaskBoard}
    agentId={currentAgentId}
    iteration={iteration}
    iterationOffset={iterationOffset}
    streamingState={streamingState}
    onRerunFailed={effectiveTaskBoard ? () => void handleRerunFailed(effectiveTaskBoard.runId) : undefined}
  />
  ```
  import 行里把 ActiveAgentIndicator/WaveBar/SubagentLivePanel/RunSummaryPanel 换成 ActivityTray（若 Chat.tsx 其他地方仍用则保留）。
- [x] **Step 6: 跑测试**：`npx vitest run src/widgets/chat/__tests__/ActivityTray.test.tsx src/pages/__tests__/Chat` + `npx tsc --noEmit`。
- [x] **Step 7: 校验 Chat.tsx 行数 ≤ 926**，`git commit -m "feat(ui): ActivityTray 收口 Chat 底部运行态面板（P0-1）"`。

---

### Task 2: 挂起交互按 request_id 单一出口

**理由（对标 globalNoticeStore 单条通知 + focus-lock）：** 当前 PendingInteractionBanner 只对 question 让位；approval 同时出现在 ApprovalDock 和 banner、step_confirm 同时出 StepConfirmDialog 和 banner；OS 通知在窗口聚焦时也发。统一为：Dock 已接管 → banner 让位；窗口聚焦时不发 OS 通知；ApprovalDock 补倒计时行，信息不丢。

**Files:**
- Modify: `src/widgets/chat/PendingInteractionBanner.tsx`
- Modify: `src/components/ApprovalDialog.tsx`（notify effect）
- Modify: `src/widgets/chat/ApprovalDock.tsx`（倒计时行）
- Test: `src/widgets/chat/__tests__/PendingInteractionBanner.test.tsx`、`src/components/__tests__/ApprovalDialog.notify.test.tsx`、`src/widgets/chat/__tests__/ApprovalDock.test.tsx`

**Interfaces:**
- Consumes: `useQuestionState((s)=>s.dockSessionId)`、`usePermissionState((s)=>s.dockSessionId)`（permissionStore）、`useChatStreamStore((s)=> sessionId!=null && selectSessionSlots(s, sessionId).stepConfirm != null)`、`interactionsFromPermissions({[request_id]: req})[0]`、`displayRemainingMs(item, nowMs, snoozedIds)`、`formatInteractionCountdown(ms)`、`useInteractionNow(active, 1000)`、`t('pendingInteraction.countdownPrefix')`（workspaceAndTools.ts:537）。
- Produces: 无新导出（行为变更）。

- [x] **Step 1: 写失败测试**
  - PendingInteractionBanner.test.tsx 新增/改写：approval 在 `usePermissionState.dockSessionId === sessionId` 时 banner 不显示；dockSessionId 是其它会话时仍显示；step_confirm 槽位（`selectSessionSlots(s, sessionId).stepConfirm` 非空）存在时 banner 不让位…不对——槽位存在 = StepConfirmDialog 已渲染 → banner 让位（不显示）。既有「step_confirm 渲染」用例改写为让位语义。
  - ApprovalDialog.notify.test.tsx：beforeEach `vi.spyOn(document, 'hasFocus').mockReturnValue(false)`；新增用例「hasFocus=true 时不调用 notifyApproval」。
  - ApprovalDock.test.tsx：seed 一个 permission request（`created_at=nowMs, expires_at=nowMs+90_000`），断 `approval-dock-countdown` 存在、文案含 `剩余` 与 `1:30`。
- [x] **Step 2: 跑测试确认失败。**
- [x] **Step 3: 实现**
  - PendingInteractionBanner 过滤逻辑改为：
    ```tsx
    const questionDockSessionId = useQuestionState((s) => s.dockSessionId);
    const approvalDockSessionId = usePermissionState((s) => s.dockSessionId);
    const stepConfirmTakenOver = useChatStreamStore(
      (s) => sessionId != null && selectSessionSlots(s, sessionId).stepConfirm != null,
    );
    const interactions = useSessionPendingInteractions(sessionId).filter((item) => {
      if (item.kind === 'approval')
        return !(approvalDockSessionId != null && approvalDockSessionId === sessionId);
      if (item.kind === 'question')
        return !(questionDockSessionId != null && questionDockSessionId === sessionId);
      if (item.kind === 'step_confirm') return !stepConfirmTakenOver;
      return true;
    });
    ```
    import 增 `usePermissionState`（permission store 所在模块，与 ApprovalDialog/ApprovalDock 一致）、`selectSessionSlots, useChatStreamStore`（chatStreamStore）。
  - ApprovalDialog notify effect：在 `if (!currentRequest) return;` 之后加
    ```ts
    if (typeof document !== 'undefined' && document.hasFocus()) return;
    ```
  - ApprovalDock 加倒计时行：
    ```tsx
    const interaction = useMemo(
      () => (request ? interactionsFromPermissions({ [request.request_id]: request })[0] ?? null : null),
      [request],
    );
    const snoozedIds = useMemo(() => new Set<string>(), []);
    const ticking = interaction != null && displayRemainingMs(interaction, Date.now(), snoozedIds) != null;
    const nowMs = useInteractionNow(ticking);
    const remaining = displayRemainingMs(interaction, nowMs, snoozedIds);
    ```
    渲染于 approval-dock 容器内 ApprovalForm 之前：
    ```tsx
    {remaining != null && (
      <div data-testid="approval-dock-countdown" className="mb-1 flex items-center gap-1 px-1 text-ui-2xs text-warning">
        <Clock className="h-3 w-3" aria-hidden="true" />
        <span>{t('pendingInteraction.countdownPrefix')} {formatInteractionCountdown(remaining)}</span>
      </div>
    )}
    ```
    （`interactionsFromPermissions` / `displayRemainingMs` / `formatInteractionCountdown` / `useInteractionNow` 的 import 路径与 PendingInteractionBanner 一致；Clock 来自 lucide-react；`useI18n` 若 ApprovalDock 尚未用则加。）
- [x] **Step 4: 跑测试**（3 个测试文件 + PendingInteractionBanner 相关页内测试）绿。
- [x] **Step 5: commit** `fix(ui): 挂起交互单一出口——Dock 接管让位泛化 + OS 通知聚焦抑制 + ApprovalDock 倒计时（P0-2）`。

---

### Task 3: 全局横幅治理 + 深色主题修复 + UpdateDialog 非阻塞

**理由（对标 opencode toast 收敛）：** 当前 App/Layout 同时挂 BackendStatusBanner（fixed+硬编码浅色 CSS，深色主题下刺眼）、EndpointStatusBanner、StartupStatusIndicator 三个横幅，可能同屏叠多条。改为 SystemStatusRegion 单槽（按严重度只显最高级 + 「另有 N 条」展开）；BackendStatusBanner 改主题 token；UpdateDialog 右上角浮层改可关闭非阻塞 notice。

**Files:**
- Modify: `src/widgets/system/BackendStatusBanner.tsx`（hook/view 拆分 + token 化）、删 `BackendStatusBanner.css`
- Modify: `src/widgets/system/StartupStatusIndicator.tsx`（hook/view 拆分）
- Modify: `src/widgets/system/EndpointStatusBanner.tsx`（hook/view 拆分）
- Create: `src/widgets/system/SystemStatusRegion.tsx` + `__tests__/SystemStatusRegion.test.tsx`
- Modify: `src/App.tsx`（删 BackendStatusBanner import :37 + 挂载 :354）
- Modify: `src/components/Layout.tsx`（:14-15 两 import 换 SystemStatusRegion；:182/:184 两挂载合并一处）
- Modify: `src/components/UpdateDialog.tsx`（DialogShell 非模态 notice 化）
- Test: `UpdateDialog.test.tsx` 增补；`test_backend_status_banner.test.tsx` 按需微调
- i18n：`statusRegion.more` = '另有 {count} 条状态提示' / en '…'；`statusRegion.collapse` = '收起状态提示' / en；`updateDialog.close` = '关闭' / 'Close'（zh/en 同步）

**Interfaces:**
- Produces:
  - `BackendStatusBanner.tsx`: `export type BackendBannerState = 'ok'|'starting'|'reconnecting'|'failed'|'recovered'|'auth_failed'`; `export interface BackendBannerModel {state: BackendBannerState; attempt: number}`; `export function useBackendBannerState(): BackendBannerModel`; `export function BackendBannerView({model})`（ok→null；variantClass: auth_failed/failed→`bg-error/10 text-error border-error/30`；recovered→`bg-success/10 text-success border-success/30`；其余→`bg-warning/10 text-warning border-warning/30`；`className="border-b px-4 py-1.5 text-center text-xs ${variantClass}"`，保留 `role="status"` 与 `data-testid={backend-banner-${state}}`）；`BackendStatusBanner` = 组合壳（useBackendBannerState + BackendBannerView）。保留 `evaluateBackendStatusBannerGovernanceAudit`。
  - `StartupStatusIndicator.tsx`: `export interface StartupStatusModel {snapshot: StartupStatusSnapshot|null; degraded: Array<[string, StartupStatusSnapshot['modules'][string]]>; level: 'hidden'|'warming'|'degraded'}`; `useStartupStatusState()`; `StartupStatusView({state})`；组合壳保留；保留 moduleLabel/describeModules。
  - `EndpointStatusBanner.tsx`: `export interface EndpointBannerModel {online: boolean; issue: EndpointIssue|null; dismissed: boolean; relevant: boolean; checking: boolean; endpointBaseUrl: string|null; host: string; text: string; recheck: (silent:boolean)=>Promise<void>; openSettings: () => void}`; `useEndpointBannerState()`（原组件全部状态/监听/recheck/恢复静默 recheck/endpoint 解析/relevant/text/openSettings 收容）；`EndpointBannerView({model})`；组合壳。保留 formatEndpointStatusMarkdown/Json。
  - `SystemStatusRegion`: 组合三者，判级——backend `auth_failed`/`failed` 100 > backend `starting`/`reconnecting` 90 > endpoint（`!online` 或 `issue && !dismissed && relevant`）80 > startup `degraded` 70 > startup `warming` 60 > backend `recovered` 50。无任何候选 → null。`<div data-testid="system-status-region" className="shrink-0">` 渲染 primary.node；若 `rest.length > 0` 渲染 toggle button `data-testid="system-status-region-toggle"` aria-expanded，文案 expanded ? t('statusRegion.collapse') : fillTemplate(t('statusRegion.more'), {count: String(rest.length)})；expanded 时 `rest.map((x) => <div key={x.key}>{x.node}</div>)`。

- [x] **Step 1: 写失败测试** `SystemStatusRegion.test.tsx`（mock 三个 hook 或 stores/IPC）：
  1. 三源皆空 → render 空。
  2. backend auth_failed + endpoint 故障 + startup degraded → 只渲染最高级（backend banner testid 存在），无 endpoint/startup banner；toggle 存在且文案含 `1`。
  3. 点 toggle → endpoint 第二条出现。
- [x] **Step 2: 跑测试确认失败。**
- [x] **Step 3: 实现**（上述三个 hook/view 拆分 + SystemStatusRegion + App/Layout 接线 + 删 CSS + UpdateDialog 非模态化）。
  - UpdateDialog DialogShell 改动：外层 `fixed inset-0 bg-black/50 flex items-center justify-center z-50` → `fixed bottom-4 right-4 z-50`（保留 `data-testid="update-dialog-overlay"`）；内层去 `aria-modal="true"`；卡片 `w-[420px] max-w-[calc(100vw-2rem)] p-5 shadow-xl outline-none`；头部空 div 填关闭按钮：
    ```tsx
    <button type="button" data-testid="update-dialog-close" aria-label={t('updateDialog.close')} onClick={handleDefer} className="rounded p-1 text-text-muted hover:bg-bg-hover">
      <X className="h-3.5 w-3.5" aria-hidden="true" />
    </button>
    ```
    顶层 effect 加 Esc → handleDefer（仅可见时，注意不与其它 dialog 冲突的现有模式）；删 mount rAF 自动聚焦。handleDefer 已记 dismissedVersion（同版本隐藏），无需改。
  - UpdateDialog.test.tsx 增补：无 aria-modal；点击 `update-dialog-close` 后消失；Escape 后消失。
- [x] **Step 4: 跑测试**（SystemStatusRegion、UpdateDialog、test_backend_status_banner、EndpointStatusBanner 相关、StartupStatusIndicator 相关、Layout.panelCoordination、tailwindBgTokens.guard、tailwindPalette.guard）+ `npx tsc --noEmit`。
- [x] **Step 5: commit** `feat(ui): SystemStatusRegion 单槽横幅治理 + BackendStatusBanner 主题化 + UpdateDialog 非阻塞 notice（P0-3）`。

---

### Task 4: 清理隐形审计 DOM + 默认文案 i18n

**理由：** ErrorState/LoadingState/AttnBadge 各自渲染隐藏的 copy snapshot spans + governance audit 导出（零用户价值、纯测试脚手架）；MessageList 尾部 sr-only 审计 spans；Chat.tsx 尾部 auditChatPageGovernance 导出+eslint-disable；默认中文文案硬编码不走 i18n。

**Files:**
- Modify: `src/shared/ui/ErrorState.tsx`（`title ?? t('common.error_title')`、`retryLabel ?? t('common.retry')`；`const t = useOptionalT()`；删 `error-state-copy-snapshot`/`error-state-copy-json` spans + clipboard 逻辑 + `formatErrorStateAuditSnapshot/Json`、`auditErrorStateGovernance` 导出）
- Modify: `src/shared/ui/LoadingState.tsx`（`label ?? t('common.loading')`；删 `loading-state-copy-*` + copyControls + 导出）
- Modify: `src/shared/ui/AttnBadge.tsx`（title 默认 `fillTemplate(t('attn.pending_count'), {count: String(count)})`；删 `attn-badge-copy-*` + 导出）
- Modify: `src/shared/ui/ConfirmDialogHost.tsx`（`opts.cancelLabel ?? t('common.cancel')` / `opts.confirmLabel ?? t('common.confirm')`；注意 zh `common.confirm`='确定'）
- Modify: `src/widgets/chat/MessageList.tsx`（删 auditSnapshot/auditJson/handleCopySnapshot/handleCopyJson/auditControls（约 :296-360）、`data-message-list-audit` 属性、尾部 audit/format 导出——先 grep 确认引用清单）
- Modify: `src/pages/Chat.tsx`（删 :897-925 `auditChatPageGovernance` 导出 + eslint-disable 注释）
- Delete: `src/pages/chat/__tests__/Chat.p143.test.ts`、`src/shared/ui/__tests__/ErrorState.p149.test.ts`、`LoadingState.p149.test.ts`、`AttnBadge.p149.test.ts`
- i18n：`common.error_title` zh '出错了' / en 'Something went wrong'；`attn.pending_count` zh '{count} 项待处理' / en '{count} pending'
- Test: `ErrorState.test.tsx` / `LoadingState.test.tsx` / `AttnBadge.test.tsx` 加「无隐藏 copy spans」+ en 本地化用例；`MessageList.test.tsx` 删 :106-108 copy 断言；`MessageList.virtual.test.tsx` :155 `[data-message-list-audit=…]` 换非审计选择器；ErrorStateIndex.p147 / LoadingStateIndex.p147 若引用被删导出则改

- [x] **Step 1: grep 全部引用面**：`rg -n "auditChatPageGovernance|auditErrorStateGovernance|auditLoadingStateGovernance|auditAttnBadgeGovernance|message-list-audit|error-state-copy|loading-state-copy|attn-badge-copy" src/`
- [x] **Step 2: 写/改测试（失败）**。
- [x] **Step 3: 实现清理 + i18n 默认文案。**
- [x] **Step 4: 跑测试**（受影响测试文件全部 + `npx tsc --noEmit`）。
- [x] **Step 5: commit** `refactor(ui): 清理隐形审计 DOM/脚手架 + 默认文案走 i18n（P0-4）`。

---

### Task 5: 上下文指标收敛

**理由：** ContextPressureBadge 死代码（无引用）；ContextMeter/SessionUsageBadge/SessionModelPicker 三处重复 formatTokens；0.7/0.9 阈值散落；文案冗长。

**Files:**
- Create: `src/widgets/chat/contextMetrics.ts` + `__tests__/contextMetrics.test.ts`
- Modify: `src/widgets/chat/ContextMeter.tsx`（删本地 formatTokens :28；toneClass 用常量；文案精简：'按上一轮 provider 实报校准的估算' / '本地估算（未校准）' / '暂无分类明细'；ContextSourceList 免责声明 → '已记录的来源与预算统计（非发送前预览）'）
- Modify: `src/widgets/chat/SessionUsageBadge.tsx`（:17 本地 formatTokens 改 import）
- Modify: `src/widgets/chat/SessionModelPicker.tsx`（:38 同）
- Delete: `src/widgets/chat/ContextPressureBadge.tsx` + `__tests__/ContextPressureBadge.test.ts` + `ContextPressureBadge.p193.test.ts`
- Test: `ContextMeter.test.tsx` 同步旧长文案断言（grep `按上一轮请求|本地估算口径|暂无分类明细|此清单是已记录`）

**Interfaces:**
- Produces: `src/widgets/chat/contextMetrics.ts`:
  ```ts
  export const CONTEXT_WARN_RATIO = 0.7;
  export const CONTEXT_ERROR_RATIO = 0.9;
  export function formatTokens(total: number): string {
    if (total >= 1_000_000) return `${(total / 1_000_000).toFixed(1)}M`;
    if (total >= 1_000) return `${(total / 1_000).toFixed(1)}k`;
    return String(total);
  }
  ```
- [x] **Step 1: 写失败测试** contextMetrics.test.ts（formatTokens: 999→'999', 1500→'1.5k', 2_000_000→'2.0M'；常量值 0.7/0.9）。
- [x] **Step 2: 跑测试确认失败。**
- [x] **Step 3: 实现 + 删死代码 + 文案同步。**
- [x] **Step 4: 跑测试 + tsc。**
- [x] **Step 5: commit** `refactor(ui): 上下文指标收敛——常量单一来源 + formatTokens 去重 + 删死代码 ContextPressureBadge（P0-5）`。

---

## 最终验证

- `npx vitest run src/__tests__/noNativeDialogs.guard.test.ts src/__tests__/tailwindBgTokens.guard.test.ts src/__tests__/tailwindPalette.guard.test.ts`
- `npx vitest run src/widgets src/pages src/components src/shared`
- `npx tsc --noEmit`
- `wc -l src/pages/Chat.tsx` ≤ 926
- `git status` 干净

## Self-Review 记录

- Spec 覆盖：P0 五项 ↔ Task 1–5 一一对应，无遗漏。
- 类型一致性：ActivityTray props 与 Chat.tsx 现有变量名（effectiveTaskBoard/currentAgentId/iteration/iterationOffset/streamingState）对齐；BackendBannerState 复用原 BannerState 联合；SystemStatusRegion 只消费已定义 hook。
- 未纳入（留待后续批次 B/C）：其余 30+ 组件的 audit*Governance 脚手架、P1/P2 项。
