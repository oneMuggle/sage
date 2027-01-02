# 265 — UI 去杂乱 P0 批次（ActivityTray / 挂起交互单一出口 / 状态横幅单槽 / 隐形审计 DOM 清理 / 上下文指标收敛）

> 对标：`/home/fz/project/agent` 的界面组织方式（运行态面板收口、单条通知、focus-lock 抑制）。本批次为纯前端（`src/`）改造，不触后端；原方案 P1/P2 批次不在本批次范围。
> 交付：main PR #4101（squash `b4604a022`）；win7 同步 PR #4103（cherry-pick `f71b21902` + `architecture-baseline.json` 冲突按 win7 侧实值解决）。

## 1. 背景

Chat 页存在五类界面杂乱：

- **底部面板堆叠**：ActiveAgentIndicator / WaveBar / SubagentLivePanel / RunSummaryPanel 四个面板在输入框下方常驻叠放（Chat.tsx），运行中/空闲时占位不一
- **挂起交互重复出口**：approval 同时出现在 ApprovalDock 与 PendingInteractionBanner；step_confirm 同时出 StepConfirmDialog 与 banner；窗口聚焦时仍发 OS 通知
- **全局横幅无序叠加**：BackendStatusBanner（fixed + 硬编码浅色 CSS，深色主题刺眼）、EndpointStatusBanner、StartupStatusIndicator 三处可同屏叠多条；UpdateDialog 为阻塞模态
- **隐形审计 DOM / 脚手架**：ErrorState / LoadingState / AttnBadge 渲染隐藏 copy snapshot spans + `audit*Governance` 导出；MessageList 尾部 sr-only 审计 spans；Chat.tsx 尾部审计导出；默认中文文案硬编码不走 i18n
- **上下文指标冗余**：ContextPressureBadge 死代码；ContextMeter / SessionUsageBadge / SessionModelPicker 三处各自维护 `formatTokens`；0.7/0.9 阈值散落；展示文案冗长

## 2. 改动

### 2.1 P0-1 ActivityTray（新 `src/widgets/chat/ActivityTray.tsx`）

- 四个底部面板收口为一行可折叠胶囊（默认折叠）：运行中显示 spinner + 「运行中 · 第 N 轮」（`iteration + iterationOffset`），空闲显示「本次运行：完成 done/total (+ 失败 N)」
- run 结束（running→idle 且有 board）自动展开一次展示摘要；新 run 开始自动收回；手动展开后同 run 内保持
- 展开区按原样复挂 ActiveAgentIndicator / WaveBar / SubagentLivePanel / RunSummaryPanel（`role="region"` + `aria-label`）
- Chat.tsx 原四处挂载点整块替换为 `<ActivityTray … />`；i18n 新增 `activityTray.*`（zh/en 同步，chatAndSider 词典）

### 2.2 P0-2 挂起交互单一出口

- `PendingInteractionBanner`：让位逻辑按 kind 泛化 —— approval 在 `usePermissionState.dockSessionId === sessionId` 时让位；question 既有让位保持；step_confirm 在 `selectSessionSlots(s, sessionId).stepConfirm` 非空（StepConfirmDialog 已渲染）时让位
- `ApprovalDialog` notify effect：`document.hasFocus()` 为真（窗口聚焦）时跳过 OS 通知
- `ApprovalDock`：补倒计时行（`interactionsFromPermissions` + `displayRemainingMs` / `formatInteractionCountdown` / `useInteractionNow(active, 1000)`），信息不因 banner 让位而丢失

### 2.3 P0-3 SystemStatusRegion 单槽横幅 + BackendStatusBanner 主题化 + UpdateDialog 非阻塞

- 三个状态组件拆为 hook/view：`useBackendBannerState`/`BackendBannerView`、`useStartupStatusState`/`StartupStatusView`、`useEndpointBannerState`/`EndpointBannerView`（组合壳保留原导出名，测试零破坏）
- 新 `src/widgets/system/SystemStatusRegion.tsx`：按严重度单槽渲染 —— backend auth_failed/failed 100 > backend starting/reconnecting 90 > endpoint 80 > startup degraded 70 > startup warming 60 > backend recovered 50；其余折叠为「另有 N 条状态提示」toggle（`statusRegion.more` / `statusRegion.collapse`）
- `App.tsx` 删 BackendStatusBanner 挂载、`Layout.tsx` 两处挂载合并为 `<SystemStatusRegion />`
- `BackendStatusBanner` 主题 token 化（`bg-error/10 text-error border-error/30` 等）并删除 `BackendStatusBanner.css`（修复深色主题刺眼）
- `UpdateDialog` 由居中阻塞模态改为右下角非阻塞 notice：去 `aria-modal`、加关闭按钮（`update-dialog-close`，`updateDialog.close` i18n）与 Esc 关闭（handleDefer），删 mount 自动聚焦

### 2.4 P0-4 隐形审计 DOM 清理 + 默认文案 i18n

- `ErrorState` / `LoadingState` / `AttnBadge`：删隐藏 copy snapshot spans、clipboard 逻辑与 `format*AuditSnapshot/Json` / `audit*Governance` 导出；默认文案改走 `useOptionalT`（`common.error_title` / `common.retry` / `common.loading` / `attn.pending_count`）
- `ConfirmDialogHost`：cancelLabel/confirmLabel 默认走 `common.cancel` / `common.confirm`
- `MessageList`：删 auditSnapshot/auditJson/handleCopySnapshot/handleCopyJson/auditControls 与 `data-message-list-audit` 属性和尾部 audit 导出
- `Chat.tsx`：删尾部 `auditChatPageGovernance` 导出 + eslint-disable
- 删除 P143/P149 审计脚手架测试文件（Chat.p143 / ErrorState.p149 / LoadingState.p149 / AttnBadge.p149），相关既有测试同步改写（无隐藏 spans / en 本地化用例 / 非审计选择器）
- i18n 新键：`common.error_title`（'出错了' / 'Something went wrong'）、`attn.pending_count`（'{count} 项待处理' / '{count} pending'）

### 2.5 P0-5 上下文指标收敛

- 新 `src/widgets/chat/contextMetrics.ts`：`CONTEXT_WARN_RATIO = 0.7`、`CONTEXT_ERROR_RATIO = 0.9`、`formatTokens`（999→'999' / 1500→'1.5k' / 2_000_000→'2.0M'）——阈值与格式化的单一来源
- ContextMeter / SessionUsageBadge / SessionModelPicker 三处本地 formatTokens 删除改 import；toneClass 与百分比着色用常量
- ContextMeter 文案精简：「按上一轮 provider 实报校准的估算」/「本地估算（未校准）」/「暂无分类明细」/「已记录的来源与预算统计（非发送前预览）」
- 删除死代码 `ContextPressureBadge.tsx` 及其 2 个测试文件（零引用）

## 3. 测试与门禁

- 新增：`ActivityTray.test.tsx`（6 例）、`SystemStatusRegion.test.tsx`（3 例）、`contextMetrics.test.ts`（2 例）；扩写 PendingInteractionBanner / ApprovalDialog.notify / ApprovalDock / UpdateDialog / ErrorState / LoadingState / AttnBadge / MessageList 相关用例
- 全量前端回归：929 文件 / 4977 用例通过（3 skipped）；guard 测试（noNativeDialogs / tailwindBgTokens / tailwindPalette）3/3 通过；`npx tsc --noEmit` 0 error；eslint 0 error（仅既有 react-refresh warning）
- 棘轮：`Chat.tsx` 877 ≤ 926（不升）；`src/shared/lib/i18n/locales/en/settingsAndModels.ts` 随新增 i18n 键增至 803 行 → `architecture-baseline.json` 按惯例补账（main `06cae4366`）+ chatAndSider en 1072 / zh 1106 基线随升
- CI：main PR #4101 全绿（14 checks + 2 win7-only skipping）；win7 同步 PR #4103 全绿（cherry-pick 仅 `architecture-baseline.json` 冲突，按 win7 侧实值解决：保留 `electron-api.d.ts: 1081`，补 en/settingsAndModels 803）

## 4. 遗留 / 后续

- P1 批次：其余 30+ 组件的 `audit*Governance` 脚手架清理、Message 气泡/工具卡密度等
- P2 批次：方案文档中的其余项（见原方案计划，文档随本归档删除）
