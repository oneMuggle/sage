# UI 优化批次 1（P0）：原生弹窗清零、对话框快捷键、思考耗时、工具调用分组

> 2026-12-15 · 2026-12-14 UI 优化建议（参考 `/home/fz/project/agent` 8 个 AI 代理项目的 UI 调研）P0 批次。
> main PR #3797（squash `c8eb83a16`）/ win7 同步 PR #3802（squash `e902a4481`）。

## 1. 背景

2026-10 三轮 UI 审计之后，以下短板在 2026-12 仍然存在或回潮：

- **原生阻塞弹窗回潮**：14 处 `window.confirm` + 5 处裸 `alert()`（`ConstraintManager.tsx`）。Electron 渲染进程不支持 `window.prompt()`（会直接抛错，PR #3786）；`confirm/alert` 阻塞主线程且不适配主题。
- **审批/提问对话框纯鼠标**：`ApprovalDialog` 只有 `Esc=拒绝` 键盘路径；`QuestionDialog` 只有 `Esc=空提交`。且两对话框仅在 `document.activeElement === body` 时才夺取焦点——聊天输入框聚焦时异步到来的弹窗收不到任何键盘事件。
- **思考面板无耗时感知**：面板头只有「思考过程 (N 字)」。流结束时 `useChat.finishStream` 先 `replaceMessageId`（按 `message.id` 为 key 的组件在 `isStreaming` 仍为 true 时被卸载）再 `clearStream`，任何组件局部计时都会丢。
- **工具调用流式平铺**：既有 `canGroupToolCalls` 是一刀切阈值 toggle（且 `isStreaming` 直接禁用），流式中连续 bash/read/edit 会铺满整屏。

对照调研结论（ZCode `execute/changes-tool-call-grouping`、`reasoning-streaming-auto-collapse`、`interaction-behavior`；hermes 唯一 `ConfirmDialog` + 审批注意力优先级；openclaw 审批四键/键帽；minimax `permission-picker`）落地本批次。

## 2. 实现

### 2.1 原生弹窗清零 + 源码守卫门禁

- 14 处 `window.confirm` → `confirmDialog()`（`Agents` / `Specialists` / `EndpointsTab` / office rules ×4 / `PlaybookCard` ×3 / `PlaybookLibraryPanel` / `DesignProjectsList` / `LegacyDraftEditor` / `MaterialsPanel`）；5 处 `alert()` → `toast.error()`（`ConstraintManager`）。危险删除统一 `danger: true`。
- 新增 **`src/__tests__/noNativeDialogs.guard.test.ts`**（vitest 源码守卫，仿既有的 `tailwindBgTokens.guard.test.ts`，随全量测试在 CI 生效）：
  - 去注释后扫描 `window.confirm/alert/prompt` 与裸 `alert(`；
  - 去字符串字面量后扫描裸 `prompt(` / `confirm(`（逐行文案里的 "prompt (…)" 不误报；`BARE_CONFIRM_ALLOWLIST` 放行 `AddProjectDialog` 本地 `confirm()` 回调与 `worklogClient.confirm()` 方法定义）。
  - 注：原计划用 ESLint `no-restricted-properties/globals`，但 `eslint.config.js` 被 everything-claude-code 的 `config-protection` PreToolUse hook 保护禁止修改，故以 vitest 守卫等效替代。
- 相关测试的 spy 目标从 `window.confirm` 迁移到 `confirmService.confirmDialog`；`architecture-baseline.json` 的 `PlaybookCard.tsx` 856→860 棘轮补账。

### 2.2 审批 / 提问对话框键盘与焦点

- **`ApprovalDialog`**：`Ctrl/Cmd+Enter` = 允许；焦点在拒绝反馈 `textarea` 内时同一快捷键改为**提交拒绝（携带 reason）**，防止打拒绝理由时反向批准；`Esc` = 拒绝（既有）；IME 组合态不触发；按钮加 `<kbd>` 键帽（`⌘/Ctrl+↵`、`Esc`）+ i18n title。
- **`QuestionDialog`**：1-9 数字键切换选项（忽略组合键与长按重复；`<kbd>` 数字徽标只渲染前 9 个选项）；`Enter` 提交（自定义单行输入框/普通焦点；checkbox/radio/button 交还原生键盘行为；IME 守卫）；底部快捷键提示文案。
- **焦点**：两个模态框在 `requestId` 变化时主动 `focus()` 遮罩层——聊天输入框聚焦状态下弹窗的快捷键（含既有 Esc）不再失效。
- `isTextEntryTarget` 抽到 **`src/shared/lib/isTextEntryTarget.ts`** 供两对话框复用（textarea / 文本类 input / contentEditable 属文本录入，checkbox/radio/button 不算）。

### 2.3 思考面板耗时

- 新增 **`src/widgets/chat/thinkingTimingStore.ts`**：内存 `Map<内容哈希, 耗时 ms>`，上限 500 条 FIFO 淘汰；`formatThinkingDurationMs`（<1s 不显示，其余四舍五入到秒）。页面刷新后无缓存 → 降级不显示。
- **`ThinkingPanel`（`MessageMarkdownParts.tsx`）**：
  - 流式期间每秒 tick；**在 effect cleanup 中冻结并落缓存**——覆盖真实流结束路径（`replaceMessageId` 先卸载旧实例，`isStreaming` 翻转路径只存在于中间步骤）；
  - 缓存键用**不带 `mode` 前缀**的 `thinkingExpansionKey(reasoning)`（耗时与展示档位无关）；
  - 非流式渲染期直接读缓存（档位切换/重挂载后仍可恢复；key 不匹配的旧值丢弃）；
  - 面板头显示 `思考过程 (N 字) · 12s`。
- result 档流式期间 `ThinkingPanel` 未挂载（`showThinkingPanel: false`），无计时来源 → 不显示耗时（可接受降级）。

### 2.4 工具调用按类别连续分组

- 新增 **`src/widgets/chat/toolCallGrouping.ts`**（纯函数）：
  - 类别：`explore`（read_file/list_dir/grep_search/glob_search/glob）、`execute`（bash/terminal/run_shell/repl/runtime_exec）、`changes`（write_file/edit_file/apply_patch）；
  - 特殊调用（`blockReason`/`imageData`/`mediaRefs`/`richMedia`/产物 chip/`agent`/`dispatch_subagents`/`subagent:`）永远逐条展示并**打断**连续分组（"审批不聚合"）；
  - 连续同类别 ≥2 条合并为组；`summarizeRunStatus` 优先级 running > error > aborted > success（`waiting` 由组件层覆盖——`inferToolStatus` 不产出 waiting）。
- 新增 **`src/widgets/chat/ToolRunGroupCard.tsx`**：父组卡 = 类别图标 + 数量 + 状态图标 + 折叠态最新一条 humanize 摘要；运行中/等待审批默认展开、全部完成自动收起（**用户手动切换过则不再自动收起**）；等待审批态由 `permissionState.pendingBySession` 按 `tool_call_id` 精确匹配（延续 #3561 语义）；i18n 键 `chat.toolGroup.*`（zh/en 双份）。
- **`Message.tsx` 接线**：agent 分组路径（`AgentToolGroup`）保持原样；**verbose 档不分组**（遵守 displayMode 契约「完整明细不做工具分组」）；外层 `ToolGroupToggle` 展开或 result 汇总条展开（`resultDetailExpanded`）时内组 `defaultExpanded=true`，保证「一次点击就地展开完整明细」。
- 新语义说明：detail/trace 档对连续 ≥2 同类调用做类别分组（**含流式期间**），完成后默认折叠——取代此前"流式中一律平铺"的展示。

## 3. 测试

- 新增测试：`noNativeDialogs.guard.test.ts`、`thinkingTimingStore.test.ts`、`ToolRunGroupCard.test.tsx`、`toolCallGrouping.test.ts`、`Message.toolGrouping.test.tsx`；`ApprovalDialog`/`QuestionDialog`/`ThinkingPanel` 追加快捷键、输入框守卫、复选框 Enter、真实卸载路径落缓存等用例。
- 全量 `npx vitest run src/`：1435 文件 / 7449 通过（唯一 `ArenaAccounts.test.tsx` 失败为既有负载性 flake，隔离重跑 8/8 通过）；`npm run typecheck`、`npm run lint`、`node scripts/architecture-check.mjs` 通过；PR #3797 CI 全绿（14 pass / 2 skipping）。
- **多代理代码检阅**（5 路：CLAUDE.md 合规 / 浅层 bug / git 历史 / 既往 PR / 注释契约）发现 8 项问题并在第二轮 commit `8251be44a` 修复：审批 `Ctrl+Enter` 拒绝框误批准、工具分组 verbose 契约回归、思考耗时真实卸载路径不落缓存 + 缓存键含 mode、等待审批态丢失、QuestionDialog 复选框 Enter 误提交/数字键缺修饰键保护、richMedia 漏判、弹窗未抢焦点、守卫漏检裸 prompt/confirm。
- win7 同步（PR #3802）：cherry-pick + 适配 win7 特有文件 `src/pages/settings/ComponentsTab.tsx` 残留的 1 处 `window.confirm` → `confirmDialog()`；py3.8 LTS / Electron build / smoke / Frontend 全绿。

## 4. 风险与后续

- **行为变更**：detail/trace 档多工具消息的类别组完成后默认折叠（历史消息重新加载时若外层汇总条已展开则内组跟随展开）；依赖"多工具卡全部可见"的视觉断言请用 `tool-run-group-toggle` 展开。
- **耗时缓存**：前端内存级（页面刷新不显示）；流式中途重挂载会从新实例重新计时（耗时会偏短，边缘场景）。
- **后续批次（P1/P2）**：单一命令注册表 + 可定制快捷键（捕获/冲突检测）、三套右栏（chat/wiki/ModelCatalog）PanelShell 收口、906 处硬编码 Tailwind 调色板 token 门禁、transcript 虚拟化 + 流式性能守则、全局快捷浮窗等。
