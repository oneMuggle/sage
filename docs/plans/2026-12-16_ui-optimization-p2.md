# Sage UI 优化批次 3（P2 精选）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 落地 2026-12-14 UI 优化建议中 P2 批次的 4 个真实缺口：CSS 主题首屏快照预注入（主题防闪烁闭环）、命令面板会话 ID 直达 + 面板 chrome i18n、Welcome 页 + 聊天空态 i18n 补齐、PanelShell 收口 ModelCatalog 详情/快照审核侧栏（migrationBatch C 首块）。

**Architecture:** 全部改动限定在 `src/` 前端 + `index.html`。Task 1 延续批次 2 的 `preloadSnapshot.ts` 快照模式（新增 CSS 主题快照 + `ThemeProvider` 同步 effect + `index.html` 预注入 `<style id="theme-<id>">` 复用 `injectPersistedStyle` 的 id 约定）；Task 2/3 延续批次 2 的 i18n 方案（`chatAndSider.ts` 词典 + `useI18n`）；Task 4 用既有 `shared/ui/PanelShell` 替换 ModelCatalog 两处内联侧栏。

**Tech Stack:** React 18 + TS + Vite、vitest + @testing-library/react（jsdom）、`shared/ui/PanelShell`、轻量 i18n 词典。

**Spec/依据:** 2026-12-14 UI 优化建议：P1-8（CSS 主题防闪烁收尾）、P1-6（命令会话直达轻量版，参考 opencode 命令面板会话 ID 搜索）、P1-14（i18n 续作）、P1-7（PanelShell 收口）。已核实无需做：transcript 虚窗（`MessageList` 已有 `effectiveWindow` 渐增窗口化）、reduced-motion（`index.css:470` 已有全局降级）、模型上下文窗口（`welcome/ModelPicker` 已展示 `contextTokens`）。

**范围说明：** 不做（留后续）：调色板 929 处存量清理、隐藏审计 DOM 清理（13 文件 + 8 测试依赖，单独批次）、三套右栏中 chat RightPanel 的完整 PanelShell 迁移（wiki 面板布局为双段堆叠不适用单壳）、Quick Chat 浮窗。

## Global Constraints

- **工作区**：worktree `/home/fz/project/sage/.worktrees/feat-ui-optimization-p2`，分支 `feat/ui-optimization-p2`（基线 `origin/main@3d882d335`）。
- **不新增依赖**；样式只用语义 token。
- **架构棘轮**（`node scripts/architecture-check.mjs` 必须通过）：`locales/{zh,en}/chatAndSider.ts` 当前已按批次 2 补账到 990/1026，本轮新增 i18n key 后按棘轮协议再次仅补该两文件的条目；`CommandPalette.tsx` / `ModelCatalog.tsx` 当前不在 baseline（不得超 800 行）。
- **i18n**：新增 key zh/en 双份；zh 值必须与原硬编码字符串**逐字一致**（否则既有中文断言测试失败）。
- **测试**：`export PATH="/home/fz/.nvm/versions/node/v25.9.0/bin:$PATH" && npx vitest run <paths>`；`npm run typecheck`；`npm run lint`；`node scripts/architecture-check.mjs`。TDD：先写失败测试 → 实现 → 跑绿 → commit。

---

### Task 1: CSS 主题首屏快照预注入（主题防闪烁闭环）

**为什么**：批次 2 只覆盖 preset 源（`sage-theme-snapshot`）。激活自定义 CSS 主题时，样式 `<style>` 由 `ThemeProvider.loadCssThemes()` 异步拉取后才注入 → 启动首帧闪默认配色。把激活 CSS 主题文本快照到 localStorage，`index.html` 首屏直接注入 `<style id="theme-<id>">`（与 `injectPersistedStyle` 的 `theme-${id}` 约定一致：后续注入复用同一元素，不产生重复 style）。

**Files:**
- Modify: `src/entities/theme/preloadSnapshot.ts`（新增 CSS 快照导出）
- Modify: `src/app/providers/ThemeProvider.tsx`（同步 CSS 快照 effect）
- Modify: `index.html`（首屏脚本预注入 style）
- Test: `src/entities/theme/__tests__/preloadSnapshot.test.ts`（追加）、`src/app/providers/__tests__/ThemeProvider.cssTheme.test.tsx`（追加）

**Interfaces（追加导出）：**
```ts
export const CSS_THEME_PRELOAD_SNAPSHOT_KEY = 'sage-theme-css-snapshot';
export interface CssThemePreloadSnapshot { id: string; css: string; }
export function saveCssThemePreloadSnapshot(id: string, css: string): void;
export function readCssThemePreloadSnapshot(): CssThemePreloadSnapshot | null;
export function clearCssThemePreloadSnapshot(): void;
```

- [x] **Step 1: 写失败测试**
  - `preloadSnapshot.test.ts` 追加：
    ```ts
    it('css theme snapshot save/read/clear round-trips and rejects malformed', () => {
      expect(readCssThemePreloadSnapshot()).toBeNull();
      saveCssThemePreloadSnapshot('neon', ':root{--color-bg:#000}');
      expect(readCssThemePreloadSnapshot()).toEqual({ id: 'neon', css: ':root{--color-bg:#000}' });
      clearCssThemePreloadSnapshot();
      expect(readCssThemePreloadSnapshot()).toBeNull();
      localStorage.setItem(CSS_THEME_PRELOAD_SNAPSHOT_KEY, JSON.stringify({ id: 1, css: '' }));
      expect(readCssThemePreloadSnapshot()).toBeNull();
    });
    it('index.html pre-paint script injects the css theme snapshot style before bundle', () => {
      const html = readFileSync(join(process.cwd(), 'index.html'), 'utf8');
      expect(html).toContain(CSS_THEME_PRELOAD_SNAPSHOT_KEY);
      expect(html).toContain("'theme-' +");
    });
    ```
  - `ThemeProvider.cssTheme.test.tsx` 追加：mock `themeCssClient.list` 返回 `[{ id:'neon', css:'body{color:red}' }]`、localStorage `sage-active-css-theme='neon'`，render 后 waitFor 断言 `readCssThemePreloadSnapshot()` 等于 `{id:'neon', css:'body{color:red}'}`；切回 preset（`setPresetId('indigo')`）后快照被 clear。
- [x] **Step 2: 实现 preloadSnapshot 追加** —— 参照同文件 `saveThemePreloadSnapshot` 的 try/catch 风格；read 校验 `typeof id === 'string' && typeof css === 'string'` 且非空。
- [x] **Step 3: ThemeProvider 同步 effect**（import 三函数）：
  ```ts
  // CSS 主题首屏快照：与 activeSource/cssThemes 保持同步（非 CSS 源或主题已删除 → 清空）
  useEffect(() => {
    if (activeSource.kind !== 'css') {
      clearCssThemePreloadSnapshot();
      return;
    }
    const theme = cssThemes.find((t) => t.id === activeSource.id);
    if (theme) saveCssThemePreloadSnapshot(theme.id, theme.css);
    else clearCssThemePreloadSnapshot();
  }, [activeSource, cssThemes]);
  ```
- [x] **Step 4: index.html 首屏脚本**（在 preset 快照回放块之后、ES5 风格）：
  ```js
  try {
    var cssRaw = localStorage.getItem('sage-theme-css-snapshot');
    if (cssRaw) {
      var cssSnap = JSON.parse(cssRaw);
      if (cssSnap && typeof cssSnap.css === 'string' && typeof cssSnap.id === 'string') {
        var themeStyle = document.createElement('style');
        themeStyle.id = 'theme-' + cssSnap.id;
        themeStyle.textContent = cssSnap.css;
        document.head.appendChild(themeStyle);
      }
    }
  } catch (e3) {
    // CSS 主题快照不可用：ThemeProvider 异步加载后会补注入
  }
  ```
- [x] **Step 5: 跑绿 + 提交**：`npx vitest run src/entities/theme src/app/providers`；`npm run typecheck && npm run lint`；commit `feat(theme): CSS 主题首屏快照预注入，完成主题防闪烁闭环`。

---

### Task 2: 命令面板会话 ID 直达 + 面板 chrome i18n

**为什么**：① 用户拿到/粘贴会话 ID 时无法从命令面板直达（opencode 命令面板支持会话 ID 搜索）；`useStore.sessions` 已含全部会话。② 命令面板 chrome（标题/placeholder/分组标题/底部提示等）仍是硬编码中文（批次 2 只做了 nav/action 命令条目）。

**Files:**
- Modify: `src/widgets/command/CommandPalette.tsx`
- Modify: `src/shared/lib/i18n/locales/zh/chatAndSider.ts`、`en/chatAndSider.ts`
- Test: 新建 `src/widgets/command/__tests__/CommandPalette.sessionId.test.tsx`；既有 `CommandPalette` 测试保持通过

**Interfaces:** 无新导出；行为：搜索词（≥2 字符，去 `#` 前缀后）为十六进制/连字符且长度 ≥4 时，用 `useStore` 的 `sessions` 做 id 前缀匹配（忽略大小写，最多 5 条），在结果顶部渲染「会话 ID 命中」分组，选中 `handleOpenSession(s.id)`。

- [x] **Step 1: 失败测试** —— 渲染 CommandPalette（参考既有测试的 provider 包装：I18nProvider + MemoryRouter；mock 后端搜索为空），在 store 里预置 2 个会话（id 如 `abc12345-…` / `zzz99999-…`），输入 `#abc1` 后断言出现「会话 ID 命中」分组与标题，点击该项后断言 `handleOpenSession` 效果（`setCurrentSessionId` 被调用且面板 `onOpenChange(false)`）。
- [x] **Step 2: 实现**
  ```ts
  const sessionIdQuery = search.trim().replace(/^#/, '').toLowerCase();
  const sessionIdMatches = useMemo(() => {
    if (sessionIdQuery.length < 4 || !/^[0-9a-f-]+$/.test(sessionIdQuery)) return [];
    return sessions.filter((s) => s.id.toLowerCase().startsWith(sessionIdQuery)).slice(0, 5);
  }, [sessionIdQuery, sessions]);
  ```
  在 `{search.length >= 2 && ...}` 结果区最前渲染该分组（`Command.Item` value=`session-id-${s.id}`，显示 mono 8 位 id 前缀 + 标题 + 消息数），`onSelect={() => handleOpenSession(s.id)}`。
- [x] **Step 3: chrome i18n** —— 把 CommandPalette 中所有用户可见硬编码中文接入 `t(...)`：`label="命令面板"`、placeholder、无匹配结果、分组 heading（导航/操作/项目/知识范围/最近会话/会话/记忆/知识库/设置/技能）、默认（最近打开）/知识搜索跟随最近打开的 wiki 项目/全部最近 wiki 项目/跨项目合并搜索（{n} 个）、新对话、{n} 个会话、{n} 条消息、搜索中…、底部提示（↑↓ 导航 / ⌘1-9 跳转 / ↵ 选择 / esc 关闭）、新增「会话 ID 命中」。新增 key 统一 `commandPalette.chrome.*` / `commandPalette.session_id_group`；zh 值逐字等于现有文案（`{n}` 用 `.replace('{n}', String(n))`）。审计 sr-only 节点文案可保留中文（非用户可见）。
- [x] **Step 4: 跑绿 + 提交**：`npx vitest run src/widgets/command src/__tests__/navLabels.i18n.test.ts`；typecheck/lint/architecture-check（locale 文件超基线则按棘轮协议仅补该两文件条目）；commit `feat(command): 命令面板会话 ID 直达 + 面板文案 i18n`。

---

### Task 3: Welcome 页 + 聊天空态 i18n 补齐

**为什么**：en 用户首屏（Welcome）仍大量中文：`Welcome` 建议提示/错误 toast、`welcome/{ModelPicker,ProjectPicker,WorktreePicker}`、`MessageList` 空态（「欢迎使用 Sage」「开始一段新对话吧」+ 4 条建议）。

**Files:**
- Modify: `src/pages/Welcome.tsx`、`src/widgets/welcome/ModelPicker.tsx`、`ProjectPicker.tsx`、`WorktreePicker.tsx`、`src/widgets/chat/MessageList.tsx`
- Modify: `src/shared/lib/i18n/locales/zh/chatAndSider.ts`、`en/chatAndSider.ts`
- Test: `src/__tests__/navLabels.i18n.test.ts` 追加 `welcome.` / `chat.empty` 前缀检查；既有 Welcome/MessageList 测试（zh 默认）保持通过

**要点（zh 值逐字等于现有文案）：**
- Welcome.tsx：5 条 suggestion prompts（'根据资料写一份可交付的报告…' 等）、4 条 toast 模板（'创建会话失败: {message}' 等，含 `{message}` 占位替换）、543/550 的 locale 三元改 `t('welcome.workbench.project'/'welcome.workbench.office')`。内部审计 markdown 生成函数保持中文不动。
- ModelPicker：`AUTO_MODEL_LABEL` 改 `t('welcome.model.auto_route')`（原 `'自动路由（按任务选择模型）'`，先 grep 导出引用）；`TIER_GROUPS` 标签改 key（快速/均衡/强力/未分类 → `welcome.model.tier_*`）；aria-label/placeholder '选择模型'、'跟随全局'、'（未设置）'、'暂无可用模型' → `welcome.model.*`。
- ProjectPicker：'选择项目'（aria/placeholder）、'搜索项目...'、'默认工作区（~/Sage/）'、'暂无可用项目'、'未找到匹配的项目' → `welcome.project.*`。
- WorktreePicker：'Worktree 选项'、'不创建'、'新建 worktree'、'使用已有'、'选择分支'、'无可用分支'、'选择 worktree'、'无可用 worktree' → `welcome.worktree.*`。
- MessageList 空态：'欢迎使用 Sage'、'开始一段新对话吧'、4 条建议（'帮我写一段代码' 等）→ `chat.empty.*`；audit 中文保留。

- [x] **Step 1: 先加 zh/en 词典 key**（`chatAndSider.ts`，zh 文案逐字复制自现状）
- [x] **Step 2: 逐文件替换为 `t(...)`（zh 行为不变）**
- [x] **Step 3: 测试**：`npx vitest run src/pages/__tests__/Welcome* src/widgets/welcome src/widgets/chat/__tests__/MessageList* src/__tests__/navLabels.i18n.test.ts`；typecheck/lint/architecture-check（棘轮补账）；commit `feat(i18n): Welcome 页与聊天空态文案补齐 zh/en 词典`。

---

### Task 4: PanelShell 收口 ModelCatalog 详情 + 快照审核侧栏（migrationBatch C 首块）

**为什么**：`panelRegistry.ts` 的 `model-catalog-detail`（migrationBatch C）仍是 `ModelCatalog.tsx` 内联 `w-96` / `w-[480px]` 两段手写侧栏；`shared/ui/PanelShell` 已就绪且尚未被任何面板使用。将其迁入验证壳层契约（统一 header/body/滚动/边框）。

**Files:**
- Modify: `src/pages/ModelCatalog.tsx`
- Modify: `src/features/app-panels/panelRegistry.ts`（`model-catalog-detail` 的 `currentOwner` 注释更新为 PanelShell 落点，注明「已迁移」）
- Test: 既有 `src/pages/__tests__/ModelCatalog.test.tsx`（及 p171）保持通过；如有必要补一条 testid 断言

**要求：**
- **详情栏**（原 `<div className="w-96 border-l border-border p-4 overflow-auto bg-surface"><ModelDetails .../></div>`）→ 外层保留宽度容器 `<div className="w-96">`，内嵌 `<PanelShell testId="model-catalog-detail">`（若 ModelDetails 自带头部则 PanelShell 不传 title/actions，仅用其 section+滚动体；scroll 由 PanelShell body 提供，内层 `<div className="p-4">` 保留 padding）。确认 `model-catalog-*` 既有 testid 全部保留、无布局回归。
- **快照审核栏**（原 `<aside className="w-[480px] border-l border-border bg-bg overflow-auto" data-testid="model-catalog-review">` + sticky header '快照审核' + 关闭按钮）→ `<div className="w-[480px]"><PanelShell testId="model-catalog-review" title={…'快照审核'} actions={关闭按钮（保留 data-testid="model-catalog-review-close" 与 aria/文案 '关闭审核'/'关闭 (Esc)'）}>{<SnapshotReview …/>}</PanelShell></div>`；Esc 关闭逻辑（现有 window keydown）不动。
- 面板内文案可顺手走 `t`（新增 `modelCatalog.review.*` key）或保留原文（zh 测试逐字一致即可）。
- [x] **Step 1: 阅读 `ModelCatalog.test.tsx` 现状断言**，确认要保留的 testid/交互。
- [x] **Step 2: 迁移两处侧栏到 PanelShell**（保留宽度容器与全部既有 testid/aria）。
- [x] **Step 3: 跑绿 + 提交**：`npx vitest run src/pages/__tests__/ModelCatalog* src/shared/ui/__tests__/PanelShell.test.tsx`；typecheck/lint/architecture-check；commit `refactor(model-catalog): 快照审核/模型详情侧栏收口到 PanelShell`。

---


## 执行记录（2026-12-16）

- Task 1 `e6ef135e0`：`preloadSnapshot.ts` 增 CSS 快照 5 导出；`ThemeProvider` 同步 effect（非 CSS 源清空）；`index.html` ES5 预注入 `<style id="theme-<id>">`（复用 `injectPersistedStyle` 的 `theme-${id}` 约定）。
- Task 2 `bcf7a6ab6`：CommandPalette 会话 ID 前缀匹配分组（`#` 前缀/hex≥4 位 → 本地 sessions 前缀命中 ≤5 条）+ 全部 chrome 文案 i18n（30 key）；locale 基线首次补账 990/1026→1020/1056。
- Task 3 `353c3240d`：Welcome 4 条 toast + workbench 按钮、ModelPicker（AUTO_MODEL_LABEL 改 `t`、TIER_GROUPS labelKey、followGlobal 拼接）、ProjectPicker、WorktreePicker、MessageList 空态与 load-earlier i18n（39 key）；新增 `useOptionalT()`（无 I18nProvider 时回退 zh 词典——避免改 7 个既有单测文件）；locale 基线二次补账 1020/1056→1060/1095。建议项 testid 改为索引型 `chat-suggestion-${idx}`（无测试依赖旧值）。
- Task 4 `84ed29105`：ModelCatalog 详情栏（`PanelShell testId="model-catalog-detail"`，保留 `w-96` 容器 + 内层 `p-4`）与快照审核栏（`PanelShell testId="model-catalog-review" title="快照审核"` + 关闭按钮保留 `model-catalog-review-close`）；`panelRegistry` currentOwner 注释更新。ModelCatalog+PanelShell 测试 53 通过。

## 批次收尾

- [ ] 全量 `npx vitest run src/` 无回归
- [ ] `npm run lint && npm run typecheck && node scripts/architecture-check.mjs`
- [ ] push + PR + 5 代理检阅 → 修复 → 合并 main → win7 cherry-pick → 技术手册归档（main/win7 各自下一编号）并删除计划文件

## 自查记录

- **Spec 覆盖**：P1-8 CSS 主题首屏 → Task 1；P1-6 会话直达 + chrome i18n → Task 2；P1-14 续作 → Task 3；P1-7 PanelShell 首块 → Task 4。已核实无需做：transcript 虚窗（`effectiveWindow` 渐增窗口化已有）、reduced-motion（index.css:470 已有全局规则）、模型上下文窗口（ModelPicker 已展示 contextTokens）。
- **已知风险**：① `ModelPicker` 的 `AUTO_MODEL_LABEL` 若是被导出的常量，直接改 `t()` 会破坏 import 方（实现前 grep 确认，改成内部 `t` 或保留导出不改）；② CommandPalette `shouldFilter={search.length < 2}` 已在搜索模式关闭 cmdk 过滤，新增本地分组不会被吞；③ i18n zh 文案逐字复制防既有中文断言测试失败；④ locale 文件行数再次触棘轮（按协议补账）；⑤ PanelShell 默认 `bg-surface` 与原审核栏 `bg-bg` 有细微底色差异——以统一进 PanelShell 为准，确认测试无 class 断言。
