# 工具卡折叠状态机：autoOpen/自动收起 + 按 call id 记忆 + 大 body 延迟挂载（P1-2）

> 2026-12-18 · 第五轮对标（round5）未交付 P1 —— 「工具卡折叠状态机」。借鉴
> OpenCode disclosure-machine、ZCode `autoCollapseOnComplete` + per-toolId
> open state + delayed unmount、deepseek `useDisclosure`。

## 背景与目标

现状：`ToolCallCard`（Bash / FileRead / FileWrite / Search / WebSearch / Fetch 等
专用渲染器共用的外壳）折叠状态是局部 `useState(defaultCollapsed)`：

- **无状态机**：完成后是否收起只由各 renderer 初次挂载的 `defaultCollapsed` 决定
  —— 运行中已展开的卡在成功完成后不会自动收起；失败/等待审批不会自动展开；
- **无记忆**：用户手动展开/收起的选择不按 `tool_call_id` 持久化，remount / 流刷新后
  丢失；
- **大 body 立即挂载**：展开时同步挂载 body，长会话里大 payload 卡顿。

目标：抽纯状态机 + hook：

- 初始状态：用户记忆（`savedOverride`）优先；否则 running / waiting / error 自动展开、
  其余按 `defaultCollapsed`；
- 状态跃迁：waiting / error / aborted 自动展开；`running|waiting → success` 边沿自动收起
  （`autoCollapseOnComplete` 可配置，默认开）；用户手动 toggle 后 `userOverridden=true`，
  后续状态跃迁不再覆盖；
- 用户 toggle 按 `callId` 持久化到模块级 zustand store（有界 LRU 200）；
- 大 body（`tc.result` 序列化 > 8000 字符）展开后延迟 300ms 挂载 body（轻量占位），
  收起立即卸载。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `src/widgets/chat/toolRenderers/toolDisclosure.ts`（新） | 纯逻辑：`ToolDisclosureState{open,userOverridden,lastStatus}`；`initialToolDisclosureState(status, defaultCollapsed, savedOpen?)`；`reduceToolDisclosure(state, event, {autoCollapseOnComplete})`（event: `toggle` / `set` / `status`）；`isAutoCollapseOnCompleteEnabled()`（localStorage `sage:toolCard:autoCollapseOnComplete`，`0/false` 关闭，默认开）；`isLargeToolBody(tc)`；常量 `LARGE_TOOL_BODY_CHARS=8000` / `DEFERRED_BODY_DELAY_MS=300` / `MAX_DISCLOSURE_OVERRIDES=200` |
| `src/widgets/chat/toolRenderers/toolDisclosureStore.ts`（新） | zustand store：`overrides: Record<callId, boolean>` + `order` 有界 LRU（200）；`setOverride` / `clear` |
| `src/widgets/chat/toolRenderers/useToolDisclosure.ts`（新） | hook：`useToolDisclosure(tc, {status, defaultCollapsed})` → `{open, toggle, bodyMounted, bodyDeferredPending}`；status 跃迁 effect（读 autoCollapse 配置）；toggle 持久化 effect；大 body 延迟挂载 timer（收起即清） |
| `src/widgets/chat/toolRenderers/ToolCallCard.tsx` | 去掉局部 `useState(defaultCollapsed)`，改用 `useToolDisclosure`；header toggle 不变（`aria-expanded`）；body 渲染按 `bodyMounted`，延迟期间渲染轻量占位（`data-testid="tool-call-body-deferred"`） |
| `src/widgets/chat/toolRenderers/__tests__/toolDisclosure.test.ts`（新） | 纯状态机测试 |
| `src/widgets/chat/toolRenderers/__tests__/ToolCallCard.disclosure.test.tsx`（新） | 组件集成测试（auto-collapse / error open / 用户记忆 / 延迟挂载 / timer 清理） |
| `docs/technical/239-tool-disclosure-state-machine.md` + README | 技术章节（main §239，按合并时现状确认；win7 按现状顺延） |
| `architecture-baseline.json` | `ToolCallCard.tsx` 实值（若受棘轮约束） |

## 数据与契约

- `ToolDisclosureState{open, userOverridden, lastStatus}`；事件 `{type:'toggle'}`
  / `{type:'set', open}` / `{type:'status', status}`。
- 常量：`LARGE_TOOL_BODY_CHARS = 8000`、`DEFERRED_BODY_DELAY_MS = 300`、
  `MAX_DISCLOSURE_OVERRIDES = 200`。
- localStorage 键 `sage:toolCard:autoCollapseOnComplete`（`0`/`false` 关闭；默认开）。
- 持久化键 = `tc.id`（缺省不持久化，仅局部状态）。
- 不改 `ToolCallCard` 既有 props / `aria-expanded` / header 结构；专用 renderer 无需改动。

## 实施步骤

- [x] 步骤 1：`toolDisclosure.ts` 纯状态机 + `toolDisclosureStore.ts` + 单测。
- [x] 步骤 2：`useToolDisclosure.ts` hook + `ToolCallCard.tsx` 接线 + 组件测试
  （auto-collapse、error 自动展开、用户记忆跨 remount、大 body 延迟挂载与占位、
  timer 清理、既有 waiting 测试不回归）。
- [ ] 步骤 3：文档 §239 + README + baseline；全量门禁（tsc / eslint / prettier /
  vitest 定向 / architecture）；独立 subagent code review 并按发现修复。
- [ ] 步骤 4：main PR → CI 绿 → squash merge → win7 cherry-pick → CI 绿 → merge
  → 计划删除 docs PR 双分支 → 清理 → 更新记忆。

## 风险评估与依赖

- **行为变化（有意）**：running 卡首次挂载即展开（此前 FileRead 等 defaultCollapsed=true
  的卡运行中收起）；error 自动展开；成功后自动收起。均符合「按状态展开进度与错误」目标。
- **兼容性**：`ToolCallCard` props 不变；无 `tc.id` 的旧数据不持久化。
- **性能**：大 body 展开延迟 300ms 挂载；overrides LRU 上限 200 条防增长。
- **架构棘轮**：`ToolCallCard.tsx` 体量不大（<300 行）；新文件小模块。
- 依赖：无新表/无迁移；仅前端。
