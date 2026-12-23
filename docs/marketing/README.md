# Sage 产品页（landing page）

对外宣传用的产品页物料：**纯静态、零构建、离线可看**。不是应用代码，不参与前端
构建（`vite build`）也不进 CI 测试；修改后直接刷新浏览器即可看到效果。

> 内容审计与待确认的文案修改建议见 [`content-audit.md`](./content-audit.md)。

## 目录结构

```
docs/marketing/
├── README.md            本文档（维护者文档）
├── content-audit.md     内容审计报告（对照当前项目事实的核对结论 + 修改建议）
├── landing-page.html    入口页：只含结构（header / sections / footer）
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
| 核心能力 | `section#features` | sections.css | 9 张 `.feature-card`（与根 README「Sage 能做什么」表对应） |
| 亮点与特点 | `section#showcase` | sections.css | 5 个轮播 tab（`.slide-tab`）↔ 5 个 `.slide` |
| 本地优先架构 | `section#architecture` | sections.css | 三层架构条（桌面客户端 / Python 后端 / 数据层） |
| 设计原则 | `section.principles` | sections.css | 4 条原则（与 `PHILOSOPHY.md` 对应） |
| 底部 CTA | `section.cta-section` | layout.css | 下载 / Win7 LTS / GitHub |
| 页脚 | `<footer>` | layout.css | 许可证 + 链接 |

## 内容在哪改

- **功能卡文案**：`landing-page.html` 里 `section#features` 的 `.feature-card`（9 张，增删卡直接复制/删除整块）。
- **轮播幻灯片**：`landing-page.html` 的 `#slides` 内 `.slide` 块。⚠️ 增删 slide 时必须**四处同步**：
  1. `.slide`（含 `data-index`）
  2. `.slide-tab` 按钮（`data-slide`，tab 文案）
  3. `.slide-dot` 圆点（`data-slide`）
  4. `js/landing-page.js` 里的 `const totalSlides = 5;`
- **设计 token（配色/圆角/字体/阴影）**：`css/base.css` 的 `:root`。颜色请统一走变量，不要写死新色值。
- **导航锚点**：`<header>` nav 里的 `href="#..."` 必须指向存在的元素 `id`。
- **演示视频**：把 `sage-demo.mp4` 放进 `assets/` 即自动可播（`<source src="assets/sage-demo.mp4">`）。
  文件缺失时点击封面会弹出「演示视频尚未就绪」toast（`js/landing-page.js` 兜底逻辑，勿删）。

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
