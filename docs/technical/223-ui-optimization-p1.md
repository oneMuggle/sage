# UI 优化批次 2（P1 精选）：主题首屏预注入、调色板棘轮守卫、长文本粘贴转附件、i18n 补齐

> 2026-12-15 · 2026-12-14 UI 优化建议（参考 `/home/fz/project/agent` 8 个 AI 代理项目的 UI 调研）P1 批次精选。
> main PR #3815（squash `082f56a49`）/ win7 同步 PR #3817。

## 1. 背景

批次 1（P0：PR #3797 / #3802，技术手册 main §217 / win7 §220）交付后复查 P1 建议：P1-10（Mermaid 放大预览，`MermaidDiagram.tsx` 已有 zoom/pan/fullscreen）与 P1-11（设置项级搜索 `settingsSearchIndex` + `jumpToItem`）已在既有代码落地；真实缺口为：

- **主题预设首屏闪烁**：`index.html` 首屏脚本只预置 `data-theme`/`.dark`；非默认预设的 `--color-*` 变量要等 `ThemeProvider` 挂载后才写 → 首帧先渲染默认 indigo 配色再跳变。且 `ThemeProvider` 的 `loadThemePreset` 只 `setPresetIdState` 不更新 `activeSource`（既有缺陷），重启后预设颜色本身也会丢。
- **硬编码 Tailwind 调色板无门禁**：2026-10 审计 558 处 → 2026-12 涨到 930 处 / 130 文件仍在增长（违背 `DESIGN.md`「只用语义 token」）。
- **大段文本粘贴灌满输入框**：`useFileUpload.handlePaste` 只处理剪贴板文件/图片，长文本直接落 textarea。
- **导航/命令面板/Knowledge 硬编码中文**：`Sidebar` 仅 `agents` 有 `labelKey`；`commandItems.ts` 的导航/操作命令与 `Knowledge.tsx` 的 `VIEW_TITLES` 全为硬编码中文 → en 界面仍显示中文。

## 2. 实现

### 2.1 主题预设首屏快照预注入

- 新增 `src/entities/theme/preloadSnapshot.ts`：
  - `buildPresetVars(colors)`：camelCase 键 → `--color-*`；非 rgba 且为 6 位 hex 的值附带 `-rgb` 三元组。
  - `buildThemePreloadSnapshot(resolved, presetId)`：默认预设/CSS 主题 → `vars: {}`；否则取对应亮/暗色组。
  - `saveThemePreloadSnapshot` / `readThemePreloadSnapshot`：localStorage 键 `sage-theme-snapshot`，JSON `{mode: 'light'|'dark', vars}`；损坏或 mode 非法返回 null。
- `ThemeProvider.tsx`：
  - `applyThemeColors` 改为复用 `buildPresetVars`；预设/模式 effect 同时落快照（CSS 主题与默认预设写 `vars: {}` 保留 mode，防陈旧配色）。
  - **首挂载竞态修复**：初始 `presetId`/`activeSource` 从新增的 `storage.readCachedThemePresetSync()` 同步恢复（避免首轮 effect 按默认 indigo 走 `resetThemeColors()` 并把刚回放的快照覆盖为空）；`loadThemePreset` 结果同步 `activeSource`（`ACTIVE_CSS_THEME_KEY` 存在时不覆盖，由 CSS 主题恢复 effect 接管）。
- `index.html` 首个内联脚本（ES5）：解析 `resolved` 后读取快照，`snap.mode === resolved` 时把 `--color-*` vars 经 `style.setProperty` 回放；快照缺失/损坏/模式不一致时静默跳过。

### 2.2 硬编码调色板棘轮守卫

- 新增 `src/__tests__/tailwindPalette.guard.test.ts`（与 `tailwindBgTokens.guard.test.ts` 同族，随全量 vitest 进 CI）：
  - 扫描 `src` 生产源码（跳过 `__tests__`/`*.test.*`/`*.spec.*`），**先 `stripComments`**（保留换行，注释里的示例如 `Button.tsx` 的 `bg-red-500` 不计入）再匹配
    `<utility>-<palette>-<shade>`（utility: bg/text/border/ring/fill/stroke/divide/outline/shadow/accent/caret/placeholder/from/via/to；22 个调色板族；50–950 色阶）。
  - 断言总量 ≤ `BASELINE` —— 当前 **929 处 / 129 文件**（去注释后）；超限时断言消息列出 Top10 热点文件。清理存量时同步下调基线（只降不升）。

### 2.3 长文本粘贴转文本附件

- `src/shared/lib/hooks/useFileUpload.ts` 新增导出：
  - `LONG_PASTE_CHAR_THRESHOLD = 2000`、`LONG_PASTE_LINE_THRESHOLD = 20`；
  - `shouldConvertPasteToAttachment(text)`：trim 后为空 false；字符 ≥2000 或行数 ≥20 为 true；
  - `buildPastedTextFileName(existing, baseName)`：`<base>.txt` → `<base>-2.txt` → … 去重。
- `handlePaste`：剪贴板无文件时取 `text/plain`（`clipboardData.getData` 做 function 守卫）；超阈值 → 构造 `text/plain` File（文件名 `translateStatic('chat.pasted_text_attachment_name')`：zh `粘贴文本` / en `pasted-text`）→ **先 `preflightAttachment` 预检**（附件已满 10 个或超 25MB 时回退默认文本粘贴，不 `preventDefault`、不丢内容）→ 通过才 `preventDefault()` + `addFile`。短文粘贴与带文件/图片粘贴行为不变。

### 2.4 i18n 补齐（侧栏导航 / 命令面板 / Knowledge 视图标题）

- `Sidebar.tsx`：`NavItem.labelKey` 由仅 `'sidebar.nav.agents'` 放宽为必填 `TranslationKey`；`NavGroupDef` 加 `labelKey`；18 个导航项 + 3 个分组 + 设置项全部走 `t(labelKey)`（`toNavData`、锁定提示 title、group label、设置项 Tooltip/aria-label/sr-only）；zh 值逐字等于原中文（既有中文断言测试不破）。
- `commandItems.ts`：`NavCommand.labelKey`、`ActionCommand.labelKey/descriptionKey`（保留 `label`/`description` 作为 zh 兜底）；`CommandPalette.tsx` 渲染与 cmdk `value` 全部 `t(...)`，⌘1-9 的数组 index 映射不变。
- `Knowledge.tsx`：`VIEW_TITLES` → `VIEW_TITLE_KEYS: Record<string, TranslationKey>`（9 视图）；标题前缀与「当前视图」走 `knowledge.title` / `knowledge.current_view`。
- 词典：`locales/{zh,en}/chatAndSider.ts` 新增 ~50 key（`sidebar.nav.*` 12、`sidebar.group.*` 3、`commandPalette.nav.*` 13、`commandPalette.action.*` 20、`knowledge.*` 11、`chat.pasted_text_attachment_name` 1）；`architecture-baseline.json` 补账（en 936→990 / zh 973→1026）；新增 `src/__tests__/navLabels.i18n.test.ts`：按前缀遍历全部 key 断言 zh/en 非空且 en 不回落 key 名，并校验 `commandItems` 每条命令的 labelKey/descriptionKey。

## 3. 测试

- 新增 `preloadSnapshot.test.ts`、`tailwindPalette.guard.test.ts`、`navLabels.i18n.test.ts`；`useFileUpload.test.ts` +6 用例（长文本转附件/短文不变/重名去重/带文件不变/数量上限回退/getData 缺失不抛错）；`ThemeProvider.test.tsx` 新增「持久化预设恢复 activeSource 且快照不被清空」回归用例。
- 全量 `npx vitest run src/`：1439 文件 / 7493 通过 / 3 skipped；`npm run typecheck`、`npm run lint`、`node scripts/architecture-check.mjs` 通过；PR #3815 CI 全绿。
- **多代理代码检阅**（CLAUDE.md / 浅层 bug / git 历史 / 既往 PR / 注释契约）发现并修复（`892bd74f1`）：
  - ThemeProvider 首挂载竞态：首轮 effect 走默认 preset 分支清掉首屏快照 + 覆盖为空快照；`loadThemePreset` 不同步 `activeSource`（既有缺陷）导致非默认预设重启丢色 —— 修复并补回归测试；
  - 长文本粘贴先 `preventDefault` 后预检，附件满/超限时丢内容 —— 改为预检通过才拦截；
  - `clipboardData.getData` 类型守卫 + 接口 JSDoc 同步；
  - 调色板守卫去注释扫描（基线 930→929 / 130→129）；
  - navLabels 测试对齐文件头声明（前缀全量遍历 + en 不回落 + descriptionKey 校验）。
- win7 同步 PR #3817：cherry-pick 仅 `architecture-baseline.json` 冲突（保留 win7 侧 `electron-api.d.ts: 1047`，locale 两行取合并后 990/1026）。

## 4. 风险与后续

- 主题快照仅覆盖 preset 源；自定义 CSS 主题（异步 `<style>` 注入）仍可能首帧闪默认色（后续可把激活 CSS 文本一并快照化）。
- 长文本粘贴阈值（2000 字 / 20 行）可能偏敏感，可在 `useFileUpload.ts` 常量处调整。
- 调色板存量 929 处待专项清理（守卫只防增长，清理时同步下调 `BASELINE`）。
- 后续批次：transcript 虚拟化、命令注册表 + 可定制快捷键、右栏 PanelShell 收口、Quick Chat 全局浮窗、CSS 主题首屏预注入等。
