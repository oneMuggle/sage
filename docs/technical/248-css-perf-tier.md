# 软件渲染 CSS 性能档：backdrop-blur 收口 + 动画降级 + 消息项 content-visibility

> 2026-12-24 新增（§246 后续路线第 2 项）。依赖 §247 GPU 决策作为性能档来源。
> main / win7 对应 PR 同内容。

## 一、定位

「软件渲染性能档」（下称**软件档**）＝ 主进程 GPU 决策
`hardwareAcceleration === false`（legacy Windows 默认、`SAGE_DISABLE_GPU`、
安全模式 / compat L1+、unclean 自动回落、设置页关闭、平台默认关闭）。
该档位 UI 走 CPU 软件合成，`backdrop-filter`、持续动画/过渡、离屏内容布局与
绘制都会直接放大卡顿。本批在**不动硬件档视觉**的前提下提供软件档降级。

不在本次范围：长会话虚拟化（ZCode live-tail 模式）——单列后续项。

## 二、性能档传递链路

```
main.ts createMainWindow
  └─ webPreferences.additionalArguments =
       buildRendererAdditionalArguments(isDemoProcess(), gpuDecision.hardwareAcceleration)
       → 软件档注入 `--sage-perf-tier=software`（与 demo 的 `--sage-demo-mode=1` 同机制）
preload.ts
  └─ electronAPI.perfTier = process.argv.includes('--sage-perf-tier=software') ? ... （内联字面量）
renderer main.tsx（createRoot 前）
  └─ initRendererPerfTier() → software 时 document.documentElement.dataset.perf = 'software'
       （硬件档 / web 端不设属性；删除残留属性）
index.css
  └─ html[data-perf='software'] 规则集生效
```

- `electron/rendererPerfTier.ts`（纯逻辑）：`PERF_TIER_SOFTWARE_ARG` /
  `DEMO_MODE_ARG` / `buildRendererAdditionalArguments`。
- `src/shared/lib/perfTier.ts`：`resolveRendererPerfTier` /
  `applyRendererPerfTier` / `initRendererPerfTier`。
- `electron-api.d.ts`：`perfTier?: 'software' | 'hardware'`（可选；web / 旧 preload 缺省）。
- preload 内联 argv 字面量判断（`process.argv.includes('--sage-perf-tier=software')`）：
  **sandboxed preload 不支持相对 require**，不能 import 本模块（此前尝试运行时
  import 导致 preload 整体失败、`electronAPI` 缺失）；字面量与
  `PERF_TIER_SOFTWARE_ARG` 的一致性由 `electron/__tests__/rendererPerfTier.test.ts`
  守护（含「preload 不运行时 import rendererPerfTier」断言）。

## 三、CSS 规则（`src/index.css` 末尾「软件渲染性能档」段）

1. **backdrop-blur 收口**：`--sage-backdrop-filter-{sm,md,xs}` 变量
   （`blur(4px)` / `blur(8px)` / `blur(1px)`），软件档在
   `html[data-perf='software']` 覆写为 `none`；工具类
   `.sage-backdrop-{sm,md,xs}` 设 `-webkit-backdrop-filter` + `backdrop-filter`。
   6 处 Tailwind `backdrop-blur*` 已迁移：
   `ShikiCodeBlock.tsx`（sticky 代码头 + 展开按钮 → sm）、`ContextMeter.tsx`
   （popover → sm）、`SessionUsageBadge.tsx`（popover → sm）、`Settings.tsx`
   （sticky 顶栏 → md）、`PipelineProgress.tsx`（遮罩 → xs）。
2. **动画 / 过渡降级**：`html[data-perf='software'] *`（含 `::before`/`::after`）
   `animation-duration: 0.01ms !important; animation-iteration-count: 1 !important;
   transition-duration: 0.01ms !important`（对齐既有 `prefers-reduced-motion`
   规则并额外停掉无限循环动画：思考 shimmer、stream-cursor 闪烁等）。
3. **消息项 content-visibility**：`Message.tsx` 根节点（已有 `mb-5` 的 flex
   容器）加 `sage-cv-item`；软件档下
   `.sage-cv-item { content-visibility: auto; contain-intrinsic-size: auto 160px; }`
   （长会话离屏消息跳过布局/绘制；`auto` 关键字保留上次实际高度）。
   挂在 Message 根节点而非 MessageList 包装层：content-visibility 会附加 BFC
   语义，包装层会让内部 `mb-5` 不再与 `space-y-4` 折叠（间距 20→36px）；挂根节点
   后自身 margin 照常与兄弟折叠，消息间距与硬件档一致。

## 四、测试与门禁

- `electron/__tests__/rendererPerfTier.test.ts`（6 例：additionalArguments 组合 /
  preload 沙箱约束 + 字面量一致性断言）。
- `src/shared/lib/__tests__/perfTier.test.ts`（8 例：resolve/apply/init 语义 +
  index.css 软件档规则块内断言（sm/md/xs none、动画降级、cv-item、anchor-flash
  回退）+ 全量扫描 src 非测试源码无 Tailwind `backdrop-blur` 残留 +
  Message/入口/主进程/preload 接线断言）。
- 回归：MessageList×4 / Shiki / Mermaid / settings guards / Chat.auto-scroll 等通过。
- 基线：`electron/main.ts` 保持 3966（helper 外置 + 注释压缩净减）；
  `electron/preload.ts` 1085→1084（压缩 demoMode 注释换 perfTier 字段 + helper import）。

## 五、风险与回滚

- `content-visibility` 与查找高亮 / 滚动锚点：仅软件档启用；查找跳转
  `scrollIntoView` 会触发渲染；估算高度 160px + `auto`。
- 软件档 0.01ms 动画语义与 `prefers-reduced-motion` 一致；如观感需保留加载态
  动效，可将 `animation-iteration-count` 或 `animate-pulse` 单独豁免。
  `.settings-anchor-flash`（设置搜索锚点高亮，可见态只在 keyframes 中间帧）在
  软件档配同款静态回退：`animation: none; background-color:
  rgba(var(--color-primary-rgb), 0.14)`。
- 范围：仅主窗口 renderer。桌宠 / 启动屏窗口未注入 `--sage-perf-tier=software`
  （其 CSS 动画在软件档仍运行）——后续如需可复用同一 argv 约定。
- 回滚：删 `index.css` 末尾段 + `main.tsx` 调用即可恢复（`data-perf` 属性无副作用）。
