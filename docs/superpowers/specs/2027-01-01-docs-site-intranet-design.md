# 文档站内网化 + 宣传页合并 + 下载直链 设计

- 日期：2027-01-01
- 状态：设计已确认，待实施
- 前置：`docs/superpowers/specs/2026-12-23-docs-site-design.md`（docs-site VitePress 文档站）
- 分支：`feat/docs-site-intranet`（worktree `.worktrees/feat-docs-site-intranet`）

## 背景与目标

当前存在两套独立的对外页面：

1. `docs-site/`（VitePress 文档站，20 页）——只发布到 GitHub Pages（`https://onemuggle.github.io/sage/`），
   内网环境不可访问；页面均为面向 GitHub 的外链（editLink、深水区索引等）。
2. `docs/marketing/`（原生 HTML/CSS/JS 宣传页）——下载按钮全部指向 GitHub Releases **列表页**
   （`github.com/oneMuggle/sage/releases`），不是实际安装包地址；页脚「文档」链到
   `release/win7` 分支的旧 README；能力介绍相对 `docs/user-manual` 67 章与近期功能（闲时目标
   生命周期 P0–P4、定时任务、任务中心、专家、项目工作台等）存在明显缺口。

目标：

1. 把宣传页 + 文档站**合并为一个独立站点**：宣传页做首页，文档在 `/guide` `/develop` `/reference`，
   一个构建产物；支持内网静态服务器托管（nginx/IIS/`http.server` 等），不依赖 GitHub Pages。
2. 宣传页所有下载按钮指向**实际安装包地址**（GitHub Releases 直链），并支持部署时通过
   运行期配置文件切换为内网镜像地址（无需重新构建）。
3. 补全宣传页与文档站的能力介绍缺口（宣传页 + 文档站都补）。

非目标：不改 win7 分支（docs-site 仅 main 有）；不重写宣传页为 Vue/VitePress 组件；
不做英文版；不做在线服务端逻辑；不自动探测新版本（配置文件手工/CI 维护）。

## 决策记录

| 决策 | 选择 | 理由 |
|---|---|---|
| 内网部署形态 | 内网静态服务器托管（`SITE_BASE=/`） | 不走 file://（fetch / 相对路径 / module 约束多）；静态托管最通用 |
| 下载链接 | GitHub 直链为默认 + 运行时 `site-config.json` 覆盖为内网镜像 | 公网开箱可用；内网改配置即可，无需重构建 |
| 站点结构 | 合并成一个站（宣传页为首页 + VitePress 文档） | 单产物、单入口，内网只需部署一个目录 |
| 合并方案 | 方案 1：单 dist 组装 | 宣传页保持原生 HTML/CSS/JS，构建脚本把 marketing 拷进 VitePress dist；不引入 Vue 重写 |
| 内容补全 | 宣传页 + 文档站都补 | 宣传页补 4 张能力卡 + 2 处补强；文档站补 8 篇 guide |
| 站点 base | `process.env.SITE_BASE \|\| '/sage/'` | 默认行为与 GitHub Pages 完全兼容；内网构建传 `SITE_BASE=/` |

## 关键事实（调研结论，实施时以实测为准）

- **`releases/latest` 不可用**：所有 alpha 发布均标记为 Pre-release，`releases/latest`
  落在旧 `v0.2.0-lts`；因此不能用 `releases/latest/download/...`，必须钉具体 tag 的直链。
- **main 通道** `v0.4.9-alpha.101` 资产（含稳定名）：
  - `Sage-Setup-latest.exe`（Windows）
  - `Sage-latest.AppImage`（Linux AppImage）
  - `sage-latest_amd64.deb`（Linux deb）
  - 另有带版本号同名资产（`Sage-Setup-0.4.9-alpha.101.exe` 等）
- **win7 通道** `v0.4.9-alpha.101-win7`：**无稳定名资产**，只有带版本号的
  `Sage-Setup-0.4.9-alpha.101-win7.exe`（另有 `-core` / `-cython` 变体、
  `embedding-bge-small-zh-1.0.0-win7.sagepkg`、`ocr-models-ppocr-1.0.0-win7.sagepkg`、
  `components-index.json`）。Win7 按钮直链必须带版本号，升级版本时同步改 `site-config.json` 与
  HTML 内嵌默认值。
- **VitePress dist 链接形态**：页面间链接为 `<base>/guide/xxx.html` 绝对路径（带 `.html`），
  静态资源在 `<base>/assets/`（带 hash 文件名）。`base` 必须与实际部署路径一致。
- **Google Fonts**（landing-page.html 第 8–12 行）为非阻塞加载（`media="print" onload`），
  内网加载失败时自动降级系统字体，不需要改动。
- 根 `.gitignore` 非锚定 `reference/` 会忽略 `docs-site/reference/` → 已由
  `docs-site/.gitignore` 的 `!reference/` 覆盖（现状，不动）。
- 根 `eslint .` 会扫 `docs-site` 的 `.mts` / `.js` / `.mjs`（`.md` 不扫）→ 新增脚本须 eslint-clean。

## 设计方案

### 1. 单 dist 组装（构建）

新增 `docs-site/scripts/build-site.mjs`（Node ESM，仅用 `node:fs` / `node:path` / `node:url`）：

- 在 `vitepress build` 之后执行（npm script 串联），把 `docs/marketing/` 的静态内容并入
  `docs-site/.vitepress/dist/`：
  - `landing-page.html` → `dist/index.html`（替换 VitePress 首页）
  - `css/` → `dist/css/`
  - `js/` → `dist/js/`
  - `assets/` → **逐文件合并**进 `dist/assets/`（该目录已有 VitePress 的 hash 资源，不可整目录覆盖；
    marketing 资产为未 hash 的命名，如 `sage-demo.mp4`，无冲突）
  - `site-config.json` → `dist/site-config.json`
- 拷贝完成后校验 `dist/index.html` 含宣传页标记（如 `class="hero-cta"`），缺失/异常则非零退出
  （防止 VitePress 无 `index.md` 行为变化导致首页丢失）。

`docs-site/.vitepress/config.mts`：

- `base: process.env.SITE_BASE || '/sage/'`（`import process from 'node:process'`，
  保持 eslint-clean）
- `nav` 首位新增 `{ text: '首页', link: '/' }`（VitePress 会拼上 base，指向合并后的宣传页首页）
- `sidebar` 的「功能指南」组追加 8 个新页面入口（见 §3）

`docs-site/index.md`：**删除**（首页让位宣传页；VitePress 无 index.md 时仍可正常构建。
若实测 VitePress 构建对缺 index.md 报错或 dead-link 误报，则实施时改用「保留最小占位 +
build-site.mjs 覆盖」的兜底方案并在实施记录中注明）。

`docs-site/package.json` scripts：

| script | 命令 | 用途 |
|---|---|---|
| `site:build` | `vitepress build && node scripts/build-site.mjs` | 默认 base `/sage/`（GitHub Pages） |
| `site:build:intranet` | `SITE_BASE=/ vitepress build && SITE_BASE=/ node scripts/build-site.mjs` | 内网根路径构建 |
| `site:preview` | `vitepress preview` | 本地预览产物 |

保留原有 `docs:dev` / `docs:build` / `docs:preview`（单文档站开发/调试用）。

> 注：`SITE_BASE=/ npm run site:build` 的 POSIX shell 前缀写法在 Linux/macOS 下可用；
> CI 与内网服务器均以 Linux 为主。不引入 `cross-env` 新依赖；README 同时给出该等价写法。

### 2. 下载直链

新增 `docs/marketing/site-config.json`（源文件，构建时拷到 dist 根）：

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

`docs/marketing/landing-page.html`：

- 各下载按钮：`href` 直接内嵌上述 GitHub 直链（JS 未运行 / fetch 失败时的兜底），并加
  `data-download="<key>"` 属性：
  - header nav「下载」→ `windows`
  - hero「立即下载」→ `windows`
  - CTA 区：primary「下载 Windows 版」→ `windows`；secondary「Linux (.AppImage)」→ `linuxAppImage`；
    secondary「Linux (.deb)」→ `linuxDeb`；secondary「Windows 7 LTS」→ `windows7`；
    「在 GitHub 上查看」保持指向仓库不变
- 移除对 `releases?q=tag%3Av*-lts` 列表页的指向；footer「Releases」保留为 GitHub Releases 链接
- header nav 新增「文档」→ `guide/quickstart.html`（相对链接，两种 base 下均正确解析：
  `/sage/guide/quickstart.html` 或 `/guide/quickstart.html`）；footer「文档」由 win7 旧 README
  改为同一链接

`docs/marketing/js/landing-page.js` 新增启动逻辑：

- `fetch('site-config.json')`（相对路径，两 base 通用）→ 解析 `downloads` →
  对每个 `[data-download]` 设置 `href = downloads[key]`（仅当对应 key 为非空字符串时）
- 失败（内网无此文件/网络错误/JSON 非法）静默回退到 HTML 内嵌默认
- 顶部 globals 注释补充 `fetch`

内网覆盖方式：部署后直接编辑 `dist/site-config.json` 的下载地址即可，无需重新构建。

### 3. 内容补全

#### 3.1 宣传页（`docs/marketing/landing-page.html`）

`section#features` 9 张 → **13 张**能力卡（新增 4 张，沿用 `.feature-card` 结构）：

| 新卡 | 要点（须与仓库权威文档/代码一致） |
|---|---|
| 闲时目标（自主目标） | 闲时自主目标生命周期：目标定义→检查点轮次→验证器/证据校验→收件箱回收→崩溃对账/恢复历史（`docs/technical/261–268`、手册 47） |
| 定时任务与待办 | 定时任务（自动执行/仅提醒）、任务中心六源汇聚、待办全生命周期（手册 40/47/57/62） |
| 专家（数字员工） | 专家角色配置与委派（手册 36/38） |
| 项目工作台 | 项目工作台/规程/规则中心（全局规则）/Plan Mode（手册 44/46/23/24） |

既有卡片补强（不新增卡）：

- 「编码与本地代理」补「受控浏览器 / 网页访问登录态」（手册 54/19）
- 「本地知识库」补本地 OCR / 本地 ONNX embedding（手册 29/50）

涉及轮播/布局改动时同步检查 js `totalSlides` 与 slide 结构（本次不动轮播）。

#### 3.2 文档站新增 8 篇 guide 页（`docs-site/guide/`）

均加入「功能指南」sidebar 组（排在现有引导页之后、排障之前），每篇以仓库权威文档浓缩，
声称须与代码一致：

| 新页 | 内容来源 |
|---|---|
| `guide/goals.md` 闲时目标（自主目标） | `docs/technical/261–268-goal-lifecycle-p*.md`、手册 47 任务中心 |
| `guide/tasks.md` 定时任务、待办与任务中心 | 手册 40-scheduled-tasks、47-task-center、57/62 待办 |
| `guide/specialists.md` 专家（数字员工） | 手册 36/38 |
| `guide/workbench.md` 项目工作台、规程与规则 | 手册 44/46/23/24（含 Plan Mode） |
| `guide/browser.md` 受控浏览器与网页访问 | 手册 54/19 |
| `guide/local-models.md` 本地模型与 OCR | 手册 29/50 |
| `guide/selfhosted.md` 自建服务与内网部署 | 手册 60（MinerU/DrawIO）、技术 §231 服务器化、§233 WebDAV MCP |
| `guide/console.md` Sage Console 终端模式 | 手册 66 |

`reference/links.md` 的 GitHub 深水区外链不改（内网不可达属已知限制，文档中注明）。

### 4. 内网部署说明（`docs/marketing/README.md` 追加一节）

- 构建：`cd docs-site && npm ci && SITE_BASE=/ npm run site:build`，产物为
  `docs-site/.vitepress/dist/`，把整个目录拷到内网静态服务器根（如 `/var/www/sage/`）
- 本地快速验证：`cd dist && python3 -m http.server 8080` 后访问 `http://127.0.0.1:8080/`
- nginx 最小配置示例（`root <部署目录>; index index.html; try_files $uri $uri/ =404;`）
- 内网镜像下载：编辑部署目录下 `site-config.json` 的 `downloads` 各地址即可，无需重构建
- 注意事项：
  - Google Fonts 外链非阻塞，内网断网时自动降级系统字体
  - 站点内 GitHub 外链（GitHub 导航、editLink、`reference/links.md`）在内网不可达，属已知限制
  - docs-site 仅存在于 main 分支（win7 分支无此目录）

### 5. CI（`.github/workflows/docs.yml`）

- `paths` 增加 `docs/marketing/**`（宣传页改动也触发 Pages 重新部署）
- build 步骤由 `npm run docs:build` 改为 `npm run site:build`（默认 base `/sage/`，GitHub Pages 行为不变）

## 涉及文件

| 文件 | 动作 |
|---|---|
| `docs-site/scripts/build-site.mjs` | 新增（dist 组装） |
| `docs-site/package.json` | 修改（site:build / site:build:intranet / site:preview） |
| `docs-site/.vitepress/config.mts` | 修改（SITE_BASE、nav 首页、sidebar 8 项） |
| `docs-site/index.md` | 删除 |
| `docs-site/guide/{goals,tasks,specialists,workbench,browser,local-models,selfhosted,console}.md` | 新增 8 篇 |
| `docs/marketing/site-config.json` | 新增 |
| `docs/marketing/landing-page.html` | 修改（下载按钮直链 + data-download、文档链接、4 新卡 + 2 补强） |
| `docs/marketing/js/landing-page.js` | 修改（site-config fetch 覆盖） |
| `docs/marketing/README.md` | 修改（内网部署说明） |
| `.github/workflows/docs.yml` | 修改（paths + site:build） |
| `docs/superpowers/plans/2027-01-01-docs-site-intranet.md` | 新增（实施计划，writing-plans 生成） |

## 验证

1. `cd docs-site && npm run site:build`：默认 base 构建通过，`dist/index.html` 为宣传页，
   `dist/guide/quickstart.html` 等文档页存在，`dist/site-config.json` 存在。
2. `SITE_BASE=/ npm run site:build`：内网 base 构建通过，`dist/index.html` 内链接为
   `/guide/...` 形态。
3. 本地静态服务 + 仓库自带 Playwright（`--no-sandbox`）冒烟（两种 base 各一轮）：
   - 首页渲染宣传页（hero、13 张能力卡）
   - 点「文档」进入 `guide/quickstart.html`，文档站 nav 点「首页」回宣传页
   - 下载按钮 href 为 GitHub Releases 直链（非 releases 列表页）
   - 修改 `dist/site-config.json` 后刷新，按钮 href 变为配置地址（镜像覆盖生效）
   - 移除/损坏 `site-config.json` 时按钮保持内嵌默认、无 console 报错阻塞
4. `npx eslint docs-site`（源文件）通过；根 CI 相关门禁不受影响。
5. 不改动 `release/win7` 分支。

## 风险

- **VitePress 无 `index.md`**：若构建/死链检查对首页缺失报错，兜底为最小占位 + 构建脚本覆盖
  （见 §1）。
- **资产版本漂移**：win7 直链含版本号，发新版后需人工更新 `site-config.json` 与 HTML 默认值
  （文档中写明维护点；后续可考虑发布流程顺带更新）。
- **dist/assets 合并**：marketing 资产与 VitePress hash 资产同目录，需逐文件复制且不做删除，
  避免误删 VitePress 资源。
- **fetch 在 file:// 下不可用**：已决策走静态服务器托管，README 中注明不要直接双击打开 html。
