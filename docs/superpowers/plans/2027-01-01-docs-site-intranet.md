# 文档站内网化 + 宣传页合并 + 下载直链 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 `docs/marketing` 宣传页与 `docs-site` VitePress 文档站合并为单一可内网托管站点（宣传页为首页），下载按钮改为 Releases 直链并支持运行时镜像覆盖，补全宣传页与文档站的能力介绍缺口。

**Architecture:** 方案 1 单 dist 组装——VitePress 照常 `vitepress build`（`base` 由 `SITE_BASE` 环境变量控制），随后 `docs-site/scripts/build-site.mjs` 把 `docs/marketing` 的页面/CSS/JS/资产/`site-config.json` 拷进 `docs-site/.vitepress/dist`（`landing-page.html` → `dist/index.html`，`assets` 逐文件合并）。宣传页保持原生 HTML/CSS/JS，JS 启动时 `fetch('site-config.json')` 覆盖下载 href，失败回退 HTML 内嵌默认。文档站新增 8 篇 guide。

**Tech Stack:** VitePress 1.6.4（docs-site 独立包，无新依赖）、原生 HTML/CSS/JS（docs/marketing）、Node ESM 构建脚本（`node:fs`/`node:path`/`node:url`）、GitHub Actions（docs.yml）。验证用仓库自带 Playwright + 本地静态服务。

**Spec:** `docs/superpowers/specs/2027-01-01-docs-site-intranet-design.md`

## Global Constraints

- 只在 worktree `/home/fz/project/sage/.worktrees/feat-docs-site-intranet`（分支 `feat/docs-site-intranet`）工作；**不动 `release/win7` 分支**。
- 不引入任何新 npm 依赖（docs-site 与根 package.json 都不加；不用 `cross-env`）。
- `docs-site/.vitepress/config.mts` 的 `base` 必须是 `process.env.SITE_BASE || '/sage/'`；`import process from 'node:process'`。
- 下载直链（与 spec §2 完全一致，**不可改为 `releases/latest`**——latest 落在旧 `v0.2.0-lts`）：
  - windows: `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-Setup-latest.exe`
  - linuxAppImage: `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-latest.AppImage`
  - linuxDeb: `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/sage-latest_amd64.deb`
  - windows7: `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101-win7/Sage-Setup-0.4.9-alpha.101-win7.exe`
- 宣传页能力卡最终 13 张（9 + 4 新卡），文档站新增 8 篇 guide。
- 新增 `.mjs`/`.js` 须对根 eslint 合规（脚本顶部 `/* global ... */` 注释补齐浏览器全局）。
- 文档内容中文；所有功能声称须与仓库权威文档/代码一致（先读源码/手册再写，不得编造）。
- 根 CI `eslint .` 会扫 docs-site 的 `.mts`/`.js`/`.mjs`；`.md` 不扫。

---

### Task 1: 单 dist 组装 + SITE_BASE + 站点导航打通

**Files:**
- Create: `docs/marketing/site-config.json`
- Create: `docs-site/scripts/build-site.mjs`
- Modify: `docs-site/package.json`
- Modify: `docs-site/.vitepress/config.mts`
- Delete: `docs-site/index.md`
- Modify: `docs/marketing/landing-page.html`（header nav 加「文档」+ footer「文档」链接）

**Interfaces:**
- Consumes: 无（首个任务）
- Produces: `npm run site:build`（默认 base `/sage/`）、`npm run site:build:intranet`（base `/`）、`npm run site:preview`；`docs/marketing/site-config.json` 的 `downloads` 键 `windows / linuxAppImage / linuxDeb / windows7`（Task 2 的 HTML/JS 消费）；`dist/index.html` = 宣传页；`data-download` 属性约定（Task 2 使用，Task 1 不写）。

**工作区准备（只做一次）**：worktree 首次使用需安装依赖：

```bash
cd /home/fz/project/sage/.worktrees/feat-docs-site-intranet
npm install                      # 根依赖（eslint/playwright；耗时几分钟）
cd docs-site && npm ci && cd ..  # docs-site 依赖（vitepress）
```

- [ ] **Step 1: 创建 `docs/marketing/site-config.json`**

```json
{
  "downloads": {
    "windows": "https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-Setup-latest.exe",
    "linuxAppImage": "https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-latest.AppImage",
    "linuxDeb": "https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/sage-latest_amd64.deb",
    "windows7": "https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101-win7/Sage-Setup-0.4.9-alpha.101-win7.exe"
  }
}
```

- [ ] **Step 2: 创建 `docs-site/scripts/build-site.mjs`**

```js
// 组装单站点产物：VitePress dist + 宣传页（landing 作为首页）
import {
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
} from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const docsSiteRoot = resolve(here, '..');
const repoRoot = resolve(docsSiteRoot, '..');
const marketing = join(repoRoot, 'docs', 'marketing');
const dist = join(docsSiteRoot, '.vitepress', 'dist');

function fail(message) {
  console.error(`[build-site] ${message}`);
  process.exit(1);
}

if (!existsSync(dist)) fail(`VitePress dist 不存在：${dist}（先运行 vitepress build）`);

copyFileSync(join(marketing, 'landing-page.html'), join(dist, 'index.html'));

for (const dir of ['css', 'js']) {
  cpSync(join(marketing, dir), join(dist, dir), { recursive: true });
}

// assets 与 VitePress 的 hash 资源同目录：逐文件合并，不做整目录覆盖
const marketingAssets = join(marketing, 'assets');
mkdirSync(join(dist, 'assets'), { recursive: true });
for (const name of readdirSync(marketingAssets)) {
  if (name === '.gitkeep') continue;
  cpSync(join(marketingAssets, name), join(dist, 'assets', name), { recursive: true });
}

copyFileSync(join(marketing, 'site-config.json'), join(dist, 'site-config.json'));

const indexHtml = readFileSync(join(dist, 'index.html'), 'utf8');
if (!indexHtml.includes('class="hero-cta"')) {
  fail('dist/index.html 不是宣传页（缺少 hero-cta 标记）');
}

console.log('[build-site] 单站点组装完成：dist/index.html = 宣传页，文档在 guide/ develop/ reference/');
```

- [ ] **Step 3: 修改 `docs-site/package.json` 的 scripts**

```json
  "scripts": {
    "docs:dev": "vitepress dev",
    "docs:build": "vitepress build",
    "docs:preview": "vitepress preview",
    "site:build": "vitepress build && node scripts/build-site.mjs",
    "site:build:intranet": "SITE_BASE=/ vitepress build && SITE_BASE=/ node scripts/build-site.mjs",
    "site:preview": "vitepress preview"
  },
```

- [ ] **Step 4: 修改 `docs-site/.vitepress/config.mts`**

顶部加 `import process from 'node:process'`；`base: '/sage/'` 改为 `base: process.env.SITE_BASE || '/sage/'`；`nav` 首位插入 `{ text: '首页', link: '/' }`：

```ts
import process from 'node:process'
import { defineConfig } from 'vitepress'

export default defineConfig({
  lang: 'zh-CN',
  title: 'Sage 文档',
  description:
    'Sage — 本地优先的记忆型 AI 桌面助手，能按格式要求直接交稿的 Office 写作代理。用户指南与开发者文档。',
  base: process.env.SITE_BASE || '/sage/',
  lastUpdated: true,
  themeConfig: {
    nav: [
      { text: '首页', link: '/' },
      { text: '指南', link: '/guide/quickstart' },
      { text: '开发', link: '/develop/architecture' },
      { text: '参考', link: '/reference/config' },
      { text: 'GitHub', link: 'https://github.com/oneMuggle/sage' },
    ],
```

- [ ] **Step 5: 删除 `docs-site/index.md`**

```bash
git rm docs-site/index.md
```

- [ ] **Step 6: 修改 `docs/marketing/landing-page.html` 的文档链接**

header nav：在 `<a href="https://github.com/oneMuggle/sage" target="_blank">GitHub</a>` 之前插入：

```html
        <a href="guide/quickstart.html">文档</a>
```

footer：把 `<a href="https://github.com/oneMuggle/sage/blob/release/win7/docs/README.md" target="_blank">文档</a>` 替换为：

```html
          <a href="guide/quickstart.html">文档</a>
```

（相对链接 `guide/quickstart.html` 在 base `/sage/` 与 `/` 下都正确解析。）

- [ ] **Step 7: 构建验证（默认 base）**

Run: `cd docs-site && npm run site:build`
Expected: 退出码 0；输出 `[build-site] 单站点组装完成`。然后：

```bash
grep -c 'class="hero-cta"' docs-site/.vitepress/dist/index.html        # 1
grep -c 'class="feature-card"' docs-site/.vitepress/dist/index.html    # 9（Task 3 后变 13）
test -f docs-site/.vitepress/dist/guide/quickstart.html && echo ok
test -f docs-site/.vitepress/dist/site-config.json && echo ok
test -f docs-site/.vitepress/dist/js/landing-page.js && echo ok
test -d docs-site/.vitepress/dist/css && echo ok
grep -c '"/sage/guide/' docs-site/.vitepress/dist/guide/quickstart.html   # ≥1（base 前缀生效）
grep -c '首页' docs-site/.vitepress/dist/guide/quickstart.html            # ≥1（nav 首页）
```

若 VitePress 因缺少 `index.md` 构建报错或死链误报：改为保留一个最小 `docs-site/index.md` 占位（如 `# Sage`），由 `build-site.mjs` 覆盖 `dist/index.html`（脚本已如此做），并在提交信息中注明采用兜底。

- [ ] **Step 8: 构建验证（内网 base `/`）**

Run: `cd docs-site && npm run site:build:intranet`
Expected: 退出码 0。然后：

```bash
grep -c 'href="/guide/' docs-site/.vitepress/dist/guide/quickstart.html   # ≥1（无 /sage 前缀）
grep -c '"/sage/' docs-site/.vitepress/dist/guide/quickstart.html || true # 应为 0
```

- [ ] **Step 9: 重新以默认 base 构建 + eslint**

Run: `cd docs-site && npm run site:build && cd .. && npx eslint docs-site`
Expected: eslint 0 error。

- [ ] **Step 10: Commit**

```bash
git add docs/marketing/site-config.json docs/marketing/landing-page.html \
  docs-site/scripts/build-site.mjs docs-site/package.json \
  docs-site/.vitepress/config.mts docs-site/index.md
git commit -m "feat(docs-site): 单 dist 组装宣传页为首页 + SITE_BASE 可配置 + 文档导航打通"
```

---

### Task 2: 下载按钮直链 + 运行时 site-config 覆盖

**Files:**
- Modify: `docs/marketing/landing-page.html`（header 下载 / hero 立即下载 / CTA 按钮组）
- Modify: `docs/marketing/js/landing-page.js`（fetch site-config 覆盖 href）

**Interfaces:**
- Consumes: `docs/marketing/site-config.json` 的 `downloads.{windows,linuxAppImage,linuxDeb,windows7}`（Task 1）
- Produces: HTML 中所有下载按钮带 `data-download="<key>"` 且 `href` 内嵌 GitHub 直链；JS 启动时用 `site-config.json` 覆盖（失败静默保持默认）。

- [ ] **Step 1: 修改 header nav「下载」按钮**

将（约第 30 行）：

```html
        <a href="https://github.com/oneMuggle/sage/releases" class="btn btn-primary" target="_blank">下载</a>
```

改为：

```html
        <a
          href="https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-Setup-latest.exe"
          data-download="windows"
          class="btn btn-primary"
          target="_blank"
        >下载</a>
```

- [ ] **Step 2: 修改 hero「立即下载」按钮**

将 hero-cta 里 `<a href="https://github.com/oneMuggle/sage/releases" class="btn btn-primary" target="_blank">` 改为：

```html
          <a
            href="https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-Setup-latest.exe"
            data-download="windows"
            class="btn btn-primary"
            target="_blank"
          >
```

（按钮内部 SVG 与「立即下载」文案保持不变。）

- [ ] **Step 3: 重写 CTA 按钮组**

将 `section.cta-section` 的 `<div class="cta-buttons">…</div>` 整块替换为：

```html
          <div class="cta-buttons">
            <a
              href="https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-Setup-latest.exe"
              data-download="windows"
              class="btn btn-primary"
              target="_blank"
            >
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                <polyline points="7 10 12 15 17 10"/>
                <line x1="12" y1="15" x2="12" y2="3"/>
              </svg>
              下载 Windows 版
            </a>
            <a
              href="https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-latest.AppImage"
              data-download="linuxAppImage"
              class="btn btn-secondary"
              target="_blank"
            >Linux (.AppImage)</a>
            <a
              href="https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/sage-latest_amd64.deb"
              data-download="linuxDeb"
              class="btn btn-secondary"
              target="_blank"
            >Linux (.deb)</a>
            <a
              href="https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101-win7/Sage-Setup-0.4.9-alpha.101-win7.exe"
              data-download="windows7"
              class="btn btn-secondary"
              target="_blank"
            >Windows 7 LTS</a>
            <a href="https://github.com/oneMuggle/sage" class="btn btn-secondary" target="_blank">
              在 GitHub 上查看
            </a>
          </div>
```

（footer 的「Releases」链接保留为 releases 列表页，属非下载按钮，不改。）

- [ ] **Step 4: 修改 `docs/marketing/js/landing-page.js`**

顶部 globals 注释补 `fetch`：

```js
/* global document, fetch, IntersectionObserver, requestAnimationFrame, setTimeout, clearTimeout */
```

在文件末尾追加：

```js
// Runtime download config: site-config.json overrides embedded GitHub direct links
// (intranet deployments can point downloads at an internal mirror by editing that file)
fetch('site-config.json')
  .then((res) => (res.ok ? res.json() : Promise.reject(new Error('site-config unavailable'))))
  .then((config) => {
    const downloads = config && config.downloads;
    if (!downloads) return;
    document.querySelectorAll('[data-download]').forEach((link) => {
      const target = downloads[link.dataset.download];
      if (typeof target === 'string' && target.trim() !== '') {
        link.setAttribute('href', target);
      }
    });
  })
  .catch(() => {
    // keep embedded defaults
  });
```

- [ ] **Step 5: 静态检查**

```bash
grep -o 'data-download=' docs/marketing/landing-page.html | wc -l   # 6
grep -c 'releases?q=tag%3Av' docs/marketing/landing-page.html      # 0
grep -c 'releases/download/v0.4.9-alpha.101' docs/marketing/landing-page.html  # ≥5
npx eslint docs/marketing/js/landing-page.js
```

Expected: 6 / 0 / ≥5 / eslint 无错（若该文件不在根 eslint 配置覆盖范围而报配置错误，改为 `node --check docs/marketing/js/landing-page.js` 语法检查即可）。

- [ ] **Step 6: 重建并检查产物**

Run: `cd docs-site && npm run site:build`
Expected: 退出码 0；`grep -c 'data-download' docs-site/.vitepress/dist/index.html` → 6。

- [ ] **Step 7: Commit**

```bash
git add docs/marketing/landing-page.html docs/marketing/js/landing-page.js
git commit -m "feat(marketing): 下载按钮改为 Releases 直链 + site-config 运行时镜像覆盖"
```

---

### Task 3: 宣传页能力卡补全（9 → 13 + 2 处补强）

**Files:**
- Modify: `docs/marketing/landing-page.html`（`section#features`）

**Interfaces:**
- Consumes: 无
- Produces: `.feature-card` 共 13 张（Task 7 冒烟断言）。

- [ ] **Step 1: 补强两张既有卡**

「编码与本地代理」的 `<p>` 改为：

```html
            <p>文件读写 / patch / bash / git / LSP 符号搜索 / 受控浏览器（站点授权、敏感操作确认）/ 子代理并行编排；危险操作需人工审批。</p>
```

「本地知识库」的 `<p>` 改为：

```html
            <p>本地 Wiki + RAG 服务 + 浏览器剪藏扩展，@ 引用文件/文档/表格进入对话；本地 OCR 与 ONNX embedding 模型，数据不出本机。</p>
```

- [ ] **Step 2: 在 9 张卡之后追加 4 张新卡**

在「人类在环的自演化」卡 `</div>` 之后、`features-grid` 闭合 `</div>` 之前插入：

```html
          <div class="feature-card">
            <div class="feature-icon">🎯</div>
            <h3>闲时目标（自主目标）</h3>
            <p>闲时自主目标生命周期：目标定义 → 检查点轮次 → 验证器与证据校验 → 结果收件箱一键处理；崩溃后自动对账恢复，历史可查。</p>
          </div>
          <div class="feature-card">
            <div class="feature-icon">⏰</div>
            <h3>定时任务与待办</h3>
            <p>定时任务支持自动执行或仅提醒；任务中心汇聚对话 / 编排 / 目标 / 待办等六类来源；待办含子任务、提醒、工作日志与日报周报。</p>
          </div>
          <div class="feature-card">
            <div class="feature-icon">👔</div>
            <h3>专家（数字员工）</h3>
            <p>从模板或向导创建专家角色，配置技能、工具能力与知识绑定；支持导入导出分发、版本历史回滚与质量评测。</p>
          </div>
          <div class="feature-card">
            <div class="feature-icon">🗂️</div>
            <h3>项目工作台</h3>
            <p>按项目组织对话 / 规则 / 知识 / 设置；规则中心统一管理全局规则与项目规则，Plan Mode 提供执行模式推荐、调研摘要与步骤确认。</p>
          </div>
```

- [ ] **Step 3: 验证**

```bash
grep -c 'class="feature-card"' docs/marketing/landing-page.html   # 13
cd docs-site && npm run site:build
grep -c 'class="feature-card"' .vitepress/dist/index.html         # 13
```

- [ ] **Step 4: Commit**

```bash
git add docs/marketing/landing-page.html
git commit -m "feat(marketing): 能力卡补全至 13 张（闲时目标/定时任务与待办/专家/项目工作台）"
```

---

### Task 4: 文档站新增 8 篇 guide + sidebar + links 注记

**Files:**
- Create: `docs-site/guide/goals.md`、`tasks.md`、`specialists.md`、`workbench.md`、`browser.md`、`local-models.md`、`selfhosted.md`、`console.md`
- Modify: `docs-site/.vitepress/config.mts`（sidebar「功能指南」组追加 8 项）
- Modify: `docs-site/reference/links.md`（加内网限制注记）

**Interfaces:**
- Consumes: 既有 guide 页风格（`--- title/description ---` frontmatter + `# 标题` + `##` 小节 + 表格/列表，见 `docs-site/guide/memory.md`）
- Produces: 8 个新路由 `/guide/goals` 等；sidebar 链接。

**通用写作要求（每篇都适用）**：
- 先读列出的权威源文件再写，声称须与源文件一致；不要编造 API/路径/设置项名称，不确定的细节宁可不写或注明「以设置页为准」。
- 篇幅与现有 guide 页相当（约 60–120 行），面向最终用户口吻，含操作步骤与 FAQ 要点。
- 不使用 GitHub 外链作为必需操作步骤。

- [ ] **Step 1: 写 `docs-site/guide/goals.md`（闲时目标 / 自主目标）**

源文件：`docs/technical/261-goal-lifecycle-p0.md`、`263-goal-lifecycle-p1.md`、`264-goal-lifecycle-p2.md`、`266-goal-lifecycle-p3.md`、`268-goal-lifecycle-p4.md`、`docs/user-manual/47-task-center.md`；API 路由以 `backend/api/autonomous_goals_router.py` 为准。

结构（frontmatter `title: 闲时目标（自主目标）` + description）：

```markdown
# 闲时目标（自主目标）

## 什么是闲时目标
（目标 = 聊天里的「闲时/自主目标」，Sage 在闲时持续推进，带确认与验收闭环）
## 生命周期
（提案 → 确认 → 检查点轮次 → 验收；检查点/漂移护栏、无进展提醒、轮内预算栅栏、LLM 收尾回合、自动 WAIT 生成/续期）
## 验证与证据
（验证器、外部证据契约、证据命令白名单 + 环境脱敏）
## 结果收件箱与恢复
（收件箱动作矩阵、崩溃对账恢复、恢复历史持久化）
## 触发条件
（定时触发 + 事件条件即时触发）
## 使用入口
（聊天里创建/管理目标、目标收件箱视图、任务中心中的目标来源；endpoint 从 router 抄准确路径）
```

- [ ] **Step 2: 写 `docs-site/guide/tasks.md`（定时任务、待办与任务中心）**

源文件：`docs/user-manual/40-scheduled-tasks.md`、`47-task-center.md`、`57-todo.md`、`62-todo-worklog-report.md`。

结构（`title: 定时任务、待办与任务中心`）：

```markdown
# 定时任务、待办与任务中心

## 定时任务
（自动执行 / 仅提醒两种模式；创建任务、任务卡片、查看执行结果、常用操作）
## 任务中心
（入口与 rail 徽章、六种任务来源、任务操作、系统通知）
## 待办事项
（对话提取/手动新增、子任务、提醒、三种状态切换、筛选、拖拽排序与拖成子任务）
## 工作日志与日报周报
（记工作日志、生成日报/周报、完成热力图与导出）
```

- [ ] **Step 3: 写 `docs-site/guide/specialists.md`（专家 / 数字员工）**

源文件：`docs/user-manual/36-specialist-persona.md`、`38-specialist-asset-hub.md`。

结构（`title: 专家（数字员工）`）：

```markdown
# 专家（数字员工）

## 创建专家
（从模板快速创建 / 从零创建向导；卡片界面、筛选搜索批量操作、最近使用与置顶、详情页）
## 技能与工具能力
（配置技能、向导第 3 步选工具能力、查看专家拥有的工具）
## 知识与记忆行为
（绑定知识、记忆行为）
## 在聊天中使用
## 分发：导入与导出
## 版本历史与回滚
## 质量评测
## 专家资产中心
（私有记忆、添加记忆、知识与技能）
```

- [ ] **Step 4: 写 `docs-site/guide/workbench.md`（项目工作台、规程与规则）**

源文件：`docs/user-manual/46-project-workbench.md`、`44-project-workbench-rules-center.md`、`23-global-rules.md`、`24-plan-mode-enhancement.md`。

结构（`title: 项目工作台、规程与规则`）：

```markdown
# 项目工作台、规程与规则

## 项目工作台
（项目列表页；对话 / 规则 / 知识 / 设置四章；知识章的项目资料/AI 记忆/外部引用/语义检索；设置章）
## 规则中心
（四类规则的读写、用 AI 修改规则、导出与导入、规程库增强、常见陷阱）
## 全局规则
（界面说明、字符预算与截断、安全扫描、符号链接、与项目级规则的关系）
## Plan Mode 增强
（执行模式推荐、调研摘要卡片、步骤确认对话框、何时弹出步骤确认）
```

- [ ] **Step 5: 写 `docs-site/guide/browser.md`（受控浏览器与网页访问）**

源文件：`docs/user-manual/54-browser-use.md`、`19-web-access.md`。

结构（`title: 受控浏览器与网页访问`）：

```markdown
# 受控浏览器与网页访问

## 受控浏览器
（何时使用、你会看到什么、手动操作页面）
## 暂停、接管与归还
## 站点授权与敏感操作
（站点策略、敏感操作确认、硬性阻止的操作、提示注入警告、隐私说明）
## 浏览器实例管理
（标题栏指示器、实例面板、多账号并行登录、并发上限、LRU 自动回收）
## 网页访问与登录态
（设置 → 网络 → 已登录的网站；登录态来源；日常浏览器扩展复用登录态；Win7 内置浏览器；知网等登录站点；常见错误与出路；剪藏扩展）
```

- [ ] **Step 6: 写 `docs-site/guide/local-models.md`（本地模型与 OCR）**

源文件：`docs/user-manual/50-local-ai-models.md`、`29-local-ocr.md`。

结构（`title: 本地模型与 OCR`）：

```markdown
# 本地模型与 OCR

## 涉及哪些功能
（本地 OCR 与语义检索 embedding）
## 检查模型是否可用
## 本地导入模型（内网 / 升级场景）
（目录里需要放什么——以 50-local-ai-models.md 为准）
## 本地 OCR
（启用前检查、设置项、在聊天中使用、引擎安装：推荐 RapidOCR、兼容 Tesseract、隐私与数据）
```

- [ ] **Step 7: 写 `docs-site/guide/selfhosted.md`（自建服务与内网部署）**

源文件：`docs/user-manual/60-selfhosted-services.md`、`docs/technical/231-server-deployment.md`、`docs/technical/233-webdav-mcp-and-mcp-secrets.md`。

结构（`title: 自建服务与内网部署`）：

```markdown
# 自建服务与内网部署

## 可接入的自部署服务
（MinerU 与 DrawIO）
## 配置 MinerU
## 用 AI 画图（DrawIO）
## 部署 DrawIO
## 内网服务器化
（SAGE_BACKEND_HOST 等启动方式与访问控制——以 231-server-deployment.md 为准）
## 文档站内网部署
（见下方说明；构建 `SITE_BASE=/ npm run site:build`，产物 `docs-site/.vitepress/dist` 交静态服务器托管，编辑 `site-config.json` 指向内网镜像下载）
```

- [ ] **Step 8: 写 `docs-site/guide/console.md`（Sage Console 终端模式）**

源文件：`docs/user-manual/66-sage-console.md`。

结构（`title: 终端模式（Sage Console）`）：

```markdown
# 终端模式（Sage Console）

## 什么时候用
## 启动
（安装版 Windows / 源码环境）
## 常用操作
（附件、多行与补全）
## 工具审批与提问
## 修复启动问题
## 功能范围
## 安全与常见问题
```

- [ ] **Step 9: 更新 sidebar**

`docs-site/.vitepress/config.mts` 的 `sidebar['/guide/']` 中「功能指南」`items` 末尾（`远程网关` 之后）追加：

```ts
            { text: '闲时目标', link: '/guide/goals' },
            { text: '定时任务与待办', link: '/guide/tasks' },
            { text: '专家（数字员工）', link: '/guide/specialists' },
            { text: '项目工作台', link: '/guide/workbench' },
            { text: '受控浏览器', link: '/guide/browser' },
            { text: '本地模型与 OCR', link: '/guide/local-models' },
            { text: '自建服务与内网部署', link: '/guide/selfhosted' },
            { text: '终端模式（Console）', link: '/guide/console' },
```

- [ ] **Step 10: `docs-site/reference/links.md` 加内网限制注记**

在标题下加一行：

```markdown
> 注：内网部署环境下，以下 GitHub 链接不可达（已知限制）；完整仓库文档请以离线副本为准。
```

- [ ] **Step 11: 构建验证（含 dead-link 检查）**

Run: `cd docs-site && npm run site:build`
Expected: 退出码 0（VitePress dead-link 检查全过）。然后：

```bash
for p in goals tasks specialists workbench browser local-models selfhosted console; do
  test -f docs-site/.vitepress/dist/guide/$p.html || echo "MISSING $p"
done
# 无 MISSING 输出
```

- [ ] **Step 12: Commit**

```bash
git add docs-site/guide/goals.md docs-site/guide/tasks.md docs-site/guide/specialists.md \
  docs-site/guide/workbench.md docs-site/guide/browser.md docs-site/guide/local-models.md \
  docs-site/guide/selfhosted.md docs-site/guide/console.md \
  docs-site/.vitepress/config.mts docs-site/reference/links.md
git commit -m "docs(guide): 新增 8 篇功能指南（闲时目标/任务/专家/工作台/浏览器/本地模型/自建服务/Console）"
```

---

### Task 5: 维护者文档（内网部署 + 结构更新）

**Files:**
- Modify: `docs/marketing/README.md`

**Interfaces:**
- Consumes: Task 1–4 的构建命令与产物路径
- Produces: 内网部署操作说明（维护者）。

- [ ] **Step 1: 更新 README 的结构/功能卡数量/入口说明**

- 目录结构块（`README.md` 内）补 `site-config.json` 与 `landing-page.html` 现作为合并站点首页的说明。
- 「页面结构与定位」表：「页脚」行与「核心能力」行改：`9 张 .feature-card` → `13 张`；页脚描述改为「许可证 + 链接（文档 → `guide/quickstart.html`）」。
- 「内容在哪改」的「功能卡文案」9 张 → 13 张。
- 新增「下载链接维护」小节：`site-config.json` 的 `downloads` 四键与来源直链
  （windows=`v0.4.9-alpha.101` 的 `Sage-Setup-latest.exe`、linuxAppImage/linuxDeb 同理、
  windows7=`v0.4.9-alpha.101-win7` 带版本号资产）；发新版时同步更新 `site-config.json`
  **和** `landing-page.html` 内嵌 `href` 默认值（JS 失败兜底）。

- [ ] **Step 2: 追加「合并站点构建与内网部署」小节**

```markdown
## 合并站点构建与内网部署

宣传页与 `docs-site` 文档站合并为一个站点：宣传页为首页（`/`），文档在
`guide/` `develop/` `reference/`。站点源在 `docs-site/`，构建时由
`docs-site/scripts/build-site.mjs` 把 `docs/marketing/` 拷进 VitePress dist。

```bash
cd docs-site && npm ci
npm run site:build            # 默认 base '/sage/'（GitHub Pages）
SITE_BASE=/ npm run site:build  # 内网根路径构建（等价：npm run site:build:intranet）
# 产物：docs-site/.vitepress/dist/ —— 整个目录拷到内网静态服务器
```

本地验证（不要直接双击 open html——`fetch('site-config.json')` 在 file:// 下不可用）：

```bash
cd docs-site/.vitepress/dist && python3 -m http.server 8080
# → http://127.0.0.1:8080/
```

nginx 最小配置示例：

```nginx
server {
    listen 80;
    server_name sage.intranet;
    root /var/www/sage;   # dist 内容拷到这里
    index index.html;
    location / { try_files $uri $uri/ =404; }
}
```

内网镜像下载：部署后直接编辑部署目录下的 `site-config.json`，把 `downloads`
四个地址改成内网镜像 URL 即可，**无需重新构建**；文件缺失/损坏时页面回退到 HTML 内嵌的
GitHub 直链。

注意事项：

- Google Fonts 外链为非阻塞加载，内网断网时自动降级系统字体。
- 站点内 GitHub 外链（GitHub 导航、editLink、`reference/links.md`）在内网不可达，属已知限制。
- `docs-site/` 仅存在于 main 分支（win7 分支无此目录）。
```

- [ ] **Step 3: 验证**

```bash
grep -c '13 张' docs/marketing/README.md      # ≥1
grep -c 'SITE_BASE=/' docs/marketing/README.md # ≥1
```

- [ ] **Step 4: Commit**

```bash
git add docs/marketing/README.md
git commit -m "docs(marketing): 合并站点构建与内网部署说明 + 下载链接维护"
```

---

### Task 6: CI（docs.yml）

**Files:**
- Modify: `.github/workflows/docs.yml`

**Interfaces:**
- Consumes: `npm run site:build`（Task 1）
- Produces: GitHub Pages 工作流构建合并站点。

- [ ] **Step 1: 修改 `on.push.paths`**

```yaml
    paths:
      - 'docs-site/**'
      - 'docs/marketing/**'
      - '.github/workflows/docs.yml'
```

- [ ] **Step 2: 修改构建步骤**

将：

```yaml
      - name: Build docs
        working-directory: docs-site
        run: npm run docs:build
```

改为：

```yaml
      - name: Build site
        working-directory: docs-site
        run: npm run site:build
```

（顶部注释里的站点说明同步改为「宣传页 + 文档站合并站点」。）

- [ ] **Step 3: 语法检查**

Run: `python3 -c "import yaml; yaml.safe_load(open('.github/workflows/docs.yml'))" && echo ok`
Expected: `ok`。

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/docs.yml
git commit -m "ci(docs): 合并站点构建（site:build）+ marketing 路径触发"
```

---

### Task 7: 端到端验证（双 base + Playwright 冒烟）+ 收尾

**Files:**
- 无源码改动（若冒烟发现问题则回到对应 Task 修复）

**Interfaces:**
- Consumes: 全部前序任务产物
- Produces: 通过验证的站点产物 + PR 就绪状态。

- [ ] **Step 1: 内网 base 构建 + 根路径静态服务**

```bash
cd /home/fz/project/sage/.worktrees/feat-docs-site-intranet/docs-site
npm run site:build:intranet
python3 -m http.server 8080 --directory .vitepress/dist &
curl -sf http://127.0.0.1:8080/ | grep -c 'class="hero-cta"'   # 1
curl -sf http://127.0.0.1:8080/guide/quickstart.html | grep -c '首页'  # ≥1
```

- [ ] **Step 2: Playwright 冒烟（从主仓库运行，复用其 node_modules）**

```bash
cd /home/fz/project/sage
node -e '
const { chromium } = require("playwright");
(async () => {
  const errors = [];
  const browser = await chromium.launch({ args: ["--no-sandbox"] });
  const page = await browser.newPage();
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  await page.goto("http://127.0.0.1:8080/", { waitUntil: "networkidle" });
  const cards = await page.locator(".feature-card").count();
  const dl = await page.locator("[data-download]").evaluateAll((els) =>
    els.map((e) => ({ key: e.dataset.download, href: e.getAttribute("href") })));
  await page.locator("header a", { hasText: "文档" }).click();
  await page.waitForURL(/guide\/quickstart\.html$/);
  const homeHref = await page.locator("nav a", { hasText: "首页" }).first().getAttribute("href");
  await page.locator("nav a", { hasText: "首页" }).first().click();
  await page.waitForSelector(".hero-cta");
  await page.goto("http://127.0.0.1:8080/guide/goals.html", { waitUntil: "networkidle" });
  const goalsTitle = await page.title();
  console.log(JSON.stringify({ cards, dl, homeHref, goalsTitle, errors }, null, 2));
  if (cards !== 13) throw new Error("cards != 13: " + cards);
  if (homeHref !== "/") throw new Error("homeHref: " + homeHref);
  for (const d of dl) {
    if (!d.href.startsWith("https://github.com/oneMuggle/sage/releases/download/"))
      throw new Error("href not direct: " + JSON.stringify(d));
  }
  await browser.close();
})();
'
```

Expected: `cards=13`；`dl` 6 项全部是 `releases/download/…` 直链；`homeHref="/"`；`goalsTitle` 含「闲时目标」；`errors` 仅可能含 `sage-demo.mp4` 相关 404（忽略），其它为空。

- [ ] **Step 3: site-config 覆盖与回退冒烟**

```bash
cd /home/fz/project/sage/.worktrees/feat-docs-site-intranet/docs-site/.vitepress/dist
cp site-config.json /tmp/site-config.bak
python3 - <<'PY'
import json
p = 'site-config.json'
c = json.load(open(p))
c['downloads']['windows'] = 'https://mirror.intranet/sage/Sage-Setup.exe'
json.dump(c, open(p, 'w'))
PY
```

在 Playwright（cwd=/home/fz/project/sage）打开 `http://127.0.0.1:8080/`，断言
`[data-download="windows"]` 的 href 全部为 `https://mirror.intranet/sage/Sage-Setup.exe` 且其它键仍为 GitHub 直链。
然后 `mv site-config.json /tmp/x &&` 刷新页面（或删除该文件后返回 404 场景）断言按钮 href 仍为内嵌 GitHub 直链且无阻塞报错；最后恢复 `cp /tmp/site-config.bak site-config.json` 并删除临时文件。

- [ ] **Step 4: 默认 base（GitHub Pages）构建回归**

```bash
cd /home/fz/project/sage/.worktrees/feat-docs-site-intranet/docs-site
npm run site:build
grep -c '"/sage/guide/' .vitepress/dist/guide/quickstart.html   # ≥1
mkdir -p /tmp/sage-pages-root && ln -sfn "$PWD/.vitepress/dist" /tmp/sage-pages-root/sage
python3 -m http.server 8082 --directory /tmp/sage-pages-root &
curl -sf http://127.0.0.1:8082/sage/ | grep -c 'class="hero-cta"'   # 1
curl -sf http://127.0.0.1:8082/sage/guide/quickstart.html | grep -c '首页'  # ≥1
```

（Playwright 侧再确认 `header a`「文档」→ `/sage/guide/quickstart.html`、nav 首页 href = `/sage/`。）

- [ ] **Step 5: eslint + 工作区检查**

```bash
cd /home/fz/project/sage/.worktrees/feat-docs-site-intranet
npx eslint docs-site
git status --short   # 仅应有 .env.local（worktree 脚本自动生成，已被忽略）无其他杂物
```

Expected: eslint 0 error；无未跟踪构建产物（dist 已被 docs-site/.gitignore 忽略）。

- [ ] **Step 6: 清理本地服务 & 临时目录**

```bash
pkill -f "http.server 8080" || true
pkill -f "http.server 8082" || true
rm -rf /tmp/sage-pages-root /tmp/site-config.bak
```

- [ ] **Step 7: 推送分支并开 PR**

```bash
git push -u origin feat/docs-site-intranet
gh pr create --title "feat(docs): 文档站内网化 + 宣传页合并首页 + 下载直链" --body "$(cat <<'EOF'
## Summary
- 合并站点：`docs-site` VitePress + `docs/marketing` 宣传页单 dist 组装（宣传页为首页，文档 /guide /develop /reference）
- `SITE_BASE` 支持内网根路径构建；`docs.yml` 改 `site:build` 并加入 `docs/marketing/**` 触发
- 下载按钮改为 Releases 直链 + 运行时 `site-config.json` 镜像覆盖（失败回退内嵌默认）
- 宣传页能力卡 9→13；文档站新增 8 篇功能指南
- `docs/marketing/README.md` 增内网部署说明

## Test plan
- [ ] `npm run site:build`（base /sage/）与 `npm run site:build:intranet`（base /）均通过
- [ ] Playwright 冒烟：首页 13 卡 / 文档入口 / 首页返回 / 下载直链 / site-config 覆盖与回退
- [ ] `npx eslint docs-site` 通过
- [ ] 不动 release/win7 分支
EOF
)"
```

（PR 标题/正文中英文混排可按仓库习惯调整；如需中文正文保持如上。）

---

## 附：实施完成后的记忆更新点（可选）

- 更新 memory `sage-docs-site-vitepress.md`：站点已扩展为合并站点（宣传页首页 + 文档）、`site:build` / `SITE_BASE`、`site-config.json`、8 篇新 guide、win7 资产无稳定名直链需钉 tag。
