# Release Notes 发布面补全（GitHub Release body + 时序 + 弹窗优先级）

- 日期：2026-12-28
- 分支：`fix/release-notes-surfacing`
- 关联：用户反馈「发布新版本时的用户友好更新日志没有体现」

## 背景与目标

「用户友好 release-notes 双层系统」（#3397 / #3416 / #3435）已实现应用内展示，
但发布面有三个缺口导致用户感知不到：

1. **GitHub Release 正文没有接入用户友好说明**——`release.yml` / `release-win7.yml`
   的发布 step 是硬编码模板 + `generate_release_notes: true`（自动 PR 列表），
   α.95~α.101（含 win7）Release 页面全是 "What's Changed" 技术列表。
2. **时序缺口**——说明草稿 PR 由 tag push 后触发才合并，tag 提交里没有本版本
   `release-notes/v{version}.md`（实测 alpha.101 tag 缺失），导致打包进安装包的
   extraResources 永远缺"自己这版"的说明；Help 页当前版本无说明可显示。
3. **更新弹窗优先级反了**——`UpdateDialog` 是 `远端 releaseNotes || 本地 release-notes`，
   只要 GitHub release body 非空（永远是），本地友好说明就永远被通用模板压住。

目标：发布新版本时，GitHub Release 页面顶部展示用户友好说明；安装包自带本版说明；
更新弹窗优先展示本地友好说明；并补正已发布的 alpha.101（main + win7）。

## 技术方案

### 1. 新增 `scripts/build-release-body.mjs`

把「release body 模板 + release-notes 内容」的组合逻辑收进一个可测试的 Node 脚本：

```
node scripts/build-release-body.mjs --tag v0.4.9-alpha.101 [--variant main|win7]
    [--repo oneMuggle/sage] [--notes-file <path>] [--out <path>]
```

- variant 缺省按 tag 是否含 `-win7` 推断；
- notes 默认 `release-notes/v{version}.md`，缺失时 exit 1（由 workflow 前置步骤补生成）；
- 去掉 notes 自带 H1 标题后拼进模板：
  - main：`## 🧪 Sage <tag>` + 级别提示（ALPHA/BETA/RC/STABLE 文案与原模板一致）+ notes 正文；
  - win7：沿用现有 win7 模板（Downloads 三变体表 / Win7 前置 / 启动失败排查 / 风险声明）
    + `---` + notes 正文（下载表等全部保留）；
- 模板中的 `${{ }}` 表达式改由脚本按 tag 推导（tier/文案/repo 链接）。

### 2. `scripts/generate-release-notes.mjs` 小修

- `featureName()` 切分正则兼容中文破折号 `——`（无空格）与全角冒号，
  修复 alpha.101 草稿里 H3 标题被截断（`…`）且与正文重复的问题。

### 3. `release.yml`（main）

- 在 `Setup Node.js` 后加 **Ensure user-friendly release notes exist**：
  若 tag 提交缺 `release-notes/v{version}.md`，用 `generate-release-notes.mjs`
  即时生成草稿（放在 `npm run electron:build` 之前 → 安装包 extraResources 自带本版说明）。
- 发布 step 前加 **Build GitHub Release body** 调 `build-release-body.mjs --variant main --out release-body.md`；
  `softprops/action-gh-release` 的 `body: |` 模板替换为 `body_path: release-body.md`，
  保留 `generate_release_notes: true`（PR 列表作为技术附录追加在底部）。

### 4. `release-win7.yml`（release/win7 分支，另行 PR）

- `build-windows` / `build-windows-cython` 两个 build job 各加同样的 Ensure 步骤（electron-builder 之前）；
- `upload-release` job 增加 checkout + setup-node + Ensure + Build body 步骤，
  `body: |` 模板替换为 `body_path: release-body.md`（保留 `generate_release_notes: true`）。

### 5. `UpdateDialog.tsx` 优先级

- `effectiveReleaseNotes = localReleaseNotes || releaseNotes || null`（本地友好说明优先）；
- 版本切换时先清空 `localReleaseNotes`（防上一版本残留 + 取消竞态），远端仍作加载期 fallback。

### 6. 已发布 alpha.101 补正（main + win7）

用 `build-release-body.mjs` 生成组合 body 后 `gh release edit --notes-file` 覆写两端正文
（win7 模板的 Downloads 表等保留）。顺带修正 alpha.101 说明文件里的截断/重复条目。

### 7. 文档

- `release-notes/README.md`：发布流程改为「CHANGELOG PR 一并写说明（推荐）/ tag 时 CI 自动兜底」，
  说明 GitHub Release body 由 `build-release-body.mjs` 组合，补充已发布后的补正命令；
- `docs/technical/56-update-providers.md` §11 补一段：release body 组合 + 弹窗本地优先。

## 涉及文件

- 新增 `scripts/build-release-body.mjs`、`scripts/__tests__/build-release-body.test.mjs`
- 修改 `scripts/generate-release-notes.mjs`、`scripts/__tests__/generate-release-notes.test.mjs`（新增）
- 修改 `.github/workflows/release.yml`
- 修改 `src/components/UpdateDialog.tsx`、`src/components/__tests__/UpdateDialog.test.tsx`
- 修改 `release-notes/v0.4.9-alpha.101.md`（内容小修）
- 修改 `release-notes/README.md`、`docs/technical/56-update-providers.md`
- release/win7 分支：`release-win7.yml` + cherry-pick 本 PR

## 实施步骤

- [x] 步骤 1：`build-release-body.mjs` + 单测（spawn 脚本，断言 main/win7 组合与缺失报错）
- [x] 步骤 2：`generate-release-notes.mjs` 破折号切分修复 + 单测
- [x] 步骤 3：`UpdateDialog.tsx` 本地优先 + 版本切换清空 + 单测
- [x] 步骤 4：`release.yml` 接线（ensure + build body + body_path）
- [ ] 步骤 5：本地运行脚本生成 alpha.101 body 并 `gh release edit` 补正（main + win7）
- [ ] 步骤 6：文档更新 + 提 PR → CI 绿 → 合并
- [ ] 步骤 7：cherry-pick 到 release/win7 + 改 win7 的 release-win7.yml 并提 PR

## 风险评估

- `body_path` 与 `generate_release_notes: true` 组合：GitHub API 会在 body 之后追加
  自动生成的 "What's Changed"（与现有行为一致，已验证现有 release body 即此形态）。
- 自动生成的 draft 未经人工润色会直接进 release body——可接受（当前为纯 PR 列表，
  草稿已是用户视角文案）；后续若人工润色合并，可用 README 中 `gh release edit` 命令回写。
- win7-sync 夜间同步会合并 main → release/win7：`release-win7.yml` 两边本就独立演进，
  本次 main 侧不动它，避免制造新冲突。
