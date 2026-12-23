# Sage 文档站（docs-site）设计

- 日期：2026-12-23
- 状态：已实施（2026-12-23）
- 参考：https://deepseek-harness.github.io/deepseek-harness/guide/quickstart（VitePress 结构：guide / develop / reference）

## 背景与目标

Sage 已有大量仓库内文档（`docs/technical` 244 篇、`docs/user-manual` 68 篇），但它们是内部
维护文档形态，没有面向开发者/使用者的**文档站**。本设计新增一个独立 VitePress 文档站，
发布到 GitHub Pages（`https://onemuggle.github.io/sage/`），面向：

- 新用户：快速开始 → 各功能指南（Guide）
- 开发者/贡献者：架构、插件、SKILL.md、MCP、工具权限、贡献流程（Develop）
- 速查：配置项、CLI、深水区外链索引（Reference）

非目标：不上传现有 244 篇技术专题/68 篇手册（站内 reference/links.md 给 GitHub 链接）；
不做英文版（VitePress locales 结构预留，不新建）；不做 win7 独立站点。

## 决策记录

| 决策 | 选择 | 理由 |
|---|---|---|
| 内容范围 | 新建精选文档站（~20 篇新写/浓缩） | 244+68 篇内部记录风格不适合对外；精选信息密度高 |
| 框架 | VitePress（1.x） | 参考站同款；Vite 底座；内置本地搜索与 dead-link 检查 |
| 包管理 | `docs-site/` 独立 package.json + lockfile | 不碰根 lockfile，依赖审计/CI 审计不受影响 |
| 发布 | GitHub Pages，main 分支 Actions 构建 | 免 gh-pages 分支；`base: '/sage/'` |
| 语言 | 中文（lang: zh-CN） | 仓库文档语言；英文后续可加 locales |

## 目录结构

```
docs-site/
├── package.json            vitepress 唯一 devDep；scripts: docs:dev/docs:build/docs:preview
├── package-lock.json       独立 lockfile
├── .gitignore              node_modules/.vitepress/cache/.vitepress/dist
├── .vitepress/
│   └── config.mts          站点配置（base、nav、sidebar、本地搜索、editLink、dead-link 检查默认开）
├── index.md                首页（hero + 特性入口）
├── guide/                  使用指南 11 篇
│   ├── quickstart.md
│   ├── installation.md
│   ├── models.md
│   ├── office.md
│   ├── research.md
│   ├── memory.md
│   ├── knowledge.md
│   ├── skills.md
│   ├── orchestration.md
│   ├── remote.md
│   └── troubleshooting.md
├── develop/                开发者文档 6 篇
│   ├── architecture.md
│   ├── plugin.md
│   ├── skill-authoring.md
│   ├── mcp-server.md
│   ├── tools-permissions.md
│   └── contributing.md
└── reference/              参考 3 篇
    ├── config.md
    ├── cli.md
    └── links.md
```

## 内容取材（事实来源）

每篇从仓库权威文档浓缩，声称须与代码一致（参考 `docs/marketing/content-audit.md` 的教训）：

- `README.md`（定位/功能表/双轨发布/源码运行）
- `docs/user-manual/`：09-office、21-plugin-development、04-skill-md-authoring、57-agent-orchestration、
  68-research-pipeline、16-project-context、20-settings、11-sage-doctor、67-sage-console、14-update-providers、19-web-access 等
- `docs/technical/`：02-architecture（六边形）、18-hexagonal、34-mcp、75-allowed-paths、229-permission-snapshot-approval-lease、243-memory、244-research-capability-matrix 等
- `PHILOSOPHY.md`、`CHANGELOG.md`（发布档位）
- 代码事实：`package.json`（Electron 21 / React 18 / Vite 7）、`backend/requirements*.txt`（sqlite-vec、ONNX）

## 部署（.github/workflows/docs.yml）

- 触发：`push` 到 `main`（`paths: docs-site/**`、`.github/workflows/docs.yml`）+ `workflow_dispatch`
- 步骤：checkout → setup-node（22）→ `npm ci`（docs-site）→ `npm run docs:build` →
  `actions/configure-pages` → `actions/upload-pages-artifact`（`docs-site/.vitepress/dist`）→ `actions/deploy-pages`
- permissions：`pages: write`、`id-token: write`；concurrency group `docs-pages`（不取消进行中的 deployment）
- 仓库须将 Pages Source 设为 GitHub Actions（`gh api -X POST repos/oneMuggle/sage/pages -f build_type=workflow`，无权限则文档指引手工开启）

## 兼容约束（不破坏现有 CI 门禁）

- 根 CI `eslint .` 会扫 `docs-site/.vitepress/config.mts` → 写成 eslint-clean；本地 `npx eslint docs-site` 验证。
  `eslint.config.js` 受 config-protection hook 保护不改。
- 依赖审计脚本只读根 `package-lock.json`（`--package-lock` 默认根路径）；`count-lines.sh` 只扫 `src backend electron` → 均不受影响。
- 根 `.gitignore` 的 `node_modules/` 已全局覆盖；docs-site 内自带 .gitignore 忽略 cache/dist。
- 站点 workflow 与主 CI 互不干扰（独立 concurrency）。

## 验证

1. `cd docs-site && npm ci && npm run docs:build` 通过（VitePress 构建期 dead-link 检查）。
2. `npm run docs:preview` + Playwright 冒烟：首页、侧边栏导航、本地搜索、窄屏。
3. 推送后 `docs.yml` workflow 绿；启用 Pages 后访问 `https://onemuggle.github.io/sage/`。

## 风险

- **Pages 权限**：`gh api` 可能无 admin 权限启用 Pages → 手工开启指引兜底。
- **内容过时**：文档站与代码漂移 → 各页遵循"以代码事实为准"，reference/links.md 指向权威章节。
- **npm 依赖新增**（vitepress）→ 独立 lockfile 不进依赖审计；若日后纳入审计需单独评估豁免。

## 实施记录（2026-12-23）

- `docs-site/` 建成：VitePress 1.6.4，首页 + guide 11 篇 + develop 6 篇 + reference 3 篇（20 页）
- 本地验证：`npm run docs:build` 通过（dead-link 全过）；Playwright 冒烟通过
  （首页 6 特性卡、hero/侧边栏/导航跳转、本地搜索 `PRISMA` 命中、375px 无横向溢出、零 console 报错）
- `.github/workflows/docs.yml` 就绪（build → deploy-pages，node 22.12，独立 concurrency `docs-pages`）
- GitHub Pages 已通过 API 启用（`build_type: workflow`，https://onemuggle.github.io/sage/）
- 备注：根 `.gitignore` 的 `reference/` 非锚定规则会忽略 `docs-site/reference/`，
  已在 `docs-site/.gitignore` 用 `!reference/` 覆盖
- 备注：`docs-site/postcss.config.js` 空插件隔断根 Tailwind postcss 配置向子目录传播
