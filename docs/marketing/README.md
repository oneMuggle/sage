# Sage 产品页（landing page）

对外宣传用的产品页物料：**纯静态、零构建、离线可看**。不是应用代码，不参与前端
构建（`vite build`）也不进 CI 测试；修改后直接刷新浏览器即可看到效果。

> 内容审计与待确认的文案修改建议见 [`content-audit.md`](./content-audit.md)。

## 目录结构

```
docs/marketing/
├── README.md            本文档（维护者文档）
├── content-audit.md     内容审计报告（对照当前项目事实的核对结论 + 修改建议）
├── site-config.json     运行期下载配置（page 加载时 fetch，覆盖 [data-download] 的 href）
├── landing-page.html    入口页：只含结构（header / sections / footer）；
│                        合并站点构建后作为站点首页（/）
├── css/
│   ├── base.css         设计 tokens（--color-* / --gradient-* / --radius-*）、reset、
│   │                    shared primitives（.container / .btn / .section-header / 动画 keyframes）
│   ├── layout.css       header/nav、hero、CTA、footer 及其中断点
│   └── sections.css     features、architecture、principles、slideshow、mock UI、
│                        demo video 及其中断点
├── js/
│   └── landing-page.js  滚动浮现（IntersectionObserver）+ 轮播控制 + 演示视频兜底
└── assets/              静态素材目录（约定位置：sage-demo.mp4，见下）
```

## 本地预览

```bash
# 方式 1：直接双击 / 文件管理器打开（file:// 即可，无任何构建步骤）
xdg-open docs/marketing/landing-page.html

# 方式 2：本地 HTTP（行为与部署一致，方便手机/局域网看响应式）
python3 -m http.server 8000 -d docs/marketing
# → http://localhost:8000/landing-page.html
```

## 页面结构与定位

| 区块 | HTML 位置（section） | 样式文件 | 内容要点 |
| --- | --- | --- | --- |
| 顶栏导航 | `<header>` | layout.css | 锚点：`#features` `#showcase` `#demo` `#architecture` + GitHub / 下载 |
| Hero | `section.hero` | layout.css | 标题、副标题、CTA、平台徽章（Badge 文案反映发布档位） |
| 核心能力 | `section#features` | sections.css | 13 张 `.feature-card`（与根 README「Sage 能做什么」表对应） |
| 亮点与特点 | `section#showcase` | sections.css | 5 个轮播 tab（`.slide-tab`）↔ 5 个 `.slide` |
| 本地优先架构 | `section#architecture` | sections.css | 三层架构条（桌面客户端 / Python 后端 / 数据层） |
| 设计原则 | `section.principles` | sections.css | 4 条原则（与 `PHILOSOPHY.md` 对应） |
| 底部 CTA | `section.cta-section` | layout.css | 下载 / Win7 LTS / GitHub |
| 页脚 | `<footer>` | layout.css | 许可证 + 链接（文档 → `guide/quickstart.html`） |

## 内容在哪改

- **功能卡文案**：`landing-page.html` 里 `section#features` 的 `.feature-card`（13 张，增删卡直接复制/删除整块）。
- **轮播幻灯片**：`landing-page.html` 的 `#slides` 内 `.slide` 块。⚠️ 增删 slide 时必须**四处同步**：
  1. `.slide`（含 `data-index`）
  2. `.slide-tab` 按钮（`data-slide`，tab 文案）
  3. `.slide-dot` 圆点（`data-slide`）
  4. `js/landing-page.js` 里的 `const totalSlides = 5;`
- **设计 token（配色/圆角/字体/阴影）**：`css/base.css` 的 `:root`。颜色请统一走变量，不要写死新色值。
- **导航锚点**：`<header>` nav 里的 `href="#..."` 必须指向存在的元素 `id`。
- **演示视频**：把 `sage-demo.mp4` 放进 `assets/` 即自动可播（`<source src="assets/sage-demo.mp4">`）。
  文件缺失时点击封面会弹出「演示视频尚未就绪」toast（`js/landing-page.js` 兜底逻辑，勿删）。

## 下载链接维护

宣传页上的下载按钮带 `data-download` 属性（`windows` / `linuxAppImage` / `linuxDeb` /
`windows7`），最终地址由 `site-config.json` 的 `downloads` 四个键覆盖（`js/landing-page.js`
加载时 `fetch('site-config.json')`，失败则静默回退到 HTML 内嵌的 `href` 默认值）。

来源直链（GitHub Release 资产）：

| 键 | 当前地址 |
| --- | --- |
| `windows` | `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-Setup-latest.exe` |
| `linuxAppImage` | `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/Sage-latest.AppImage` |
| `linuxDeb` | `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101/sage-latest_amd64.deb` |
| `windows7` | `https://github.com/oneMuggle/sage/releases/download/v0.4.9-alpha.101-win7/Sage-Setup-0.4.9-alpha.101-win7.exe` |

**发新版时**：同步更新 `site-config.json` 的四个地址 **和** `landing-page.html` 里各
`[data-download]` 链接的内嵌 `href` 默认值（JS 或 `site-config.json` 失败时的兜底）。

## 设计约束

- **单页单主题**：深色主题（`--color-bg: #0a0a0f`），无浅色模式；不引入框架/库/构建工具。
- **离线优先**：唯一外部请求是 Google Fonts（Inter / JetBrains Mono，`media=print onload` 异步加载样式）；
  离线时自动回退系统字体，不得为此阻塞渲染。新增资源禁止走 CDN。
- **零第三方 JS**：`js/landing-page.js` 只用浏览器原生 API（IntersectionObserver / scroll / keydown）。
- **Electron 无关**：本页面向普通浏览器，不要使用 `window.prompt()` 等 Electron 不支持的 API，
  也避免引入需要构建的语法（保持普通 `<script>` 即可执行）。
- **可访问性**：轮播按钮保留 `aria-label` / `role="tab"` / `aria-selected`。

## 内容审计基线

对外声称必须与项目事实一致，修改前先对照：

- 根 [`README.md`](../../README.md)「Sage 能做什么」表
- [`PHILOSOPHY.md`](../../PHILOSOPHY.md) 核心原则
- [`CHANGELOG.md`](../../CHANGELOG.md) 最近发布段（发布档位见其中 Release Tier Definitions）
- [`docs/technical/README.md`](../technical/README.md) 技术专题目录（现实能力清单）
- 代码事实：`package.json`（Electron/React/Vite 版本）、`backend/requirements*.txt`（数据层依赖）

⚠️ 已知坑：根 README 与本页曾共享同样的过时声称（Vite 5、ChromaDB），**以代码事实为准**，
不要因为「README 也这么写」就认定正确。历史核对结论见 `content-audit.md`。

## 双分支归属

`docs/marketing/` 在 `main` 与 `release/win7` 双分支均有（内容一致）。改动需双分支同步——
先在一个分支改完，再 cherry-pick / 同步 PR 到另一分支；页面本身不依赖分支差异内容。

## 验证清单（改完必过）

1. 直接打开 `landing-page.html`，无 console 报错（缺视频触发的 404 除外）。
2. 轮播：tab 点击 / 左右箭头 / 方向键 / 圆点 / 底部滚动，四个都可用且状态同步。
3. 演示视频封面点击：无视频时出现 toast，不跳页不报错。
4. 窄屏（≤768px）下：nav 隐藏、features 单列、slides 单列。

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
