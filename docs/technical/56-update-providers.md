# 可插拔更新源系统（Pluggable Update Providers）

> **创建日期**: 2026-09-11
> **状态**: ✅ 已交付（Phase 1 #588 + Phase 2 #613 + Phase 3 #616/#617/#618/#619 + Phase 4 #620 完整闭环）
> **关联分支**: `feat/pluggable-update-providers` → 5 个独立 PR

---

## 1. 总览

把"硬编码 `https://updates.sage.app`"的更新源解耦成 4 平台 pluggable provider 系统：

- **github**：**内置官方源**（`oneMuggle/sage`，公开仓库无需 token，私有用 Bearer；下载完整性用 asset `digest` 的 sha256 校验）
- **generic-http**：用户可自建的通用 HTTP 源（RSA-SHA256 签名 manifest；旧版内置源走此路径，现已不带内置）
- **gitee**：码云 Releases API v5（`?access_token=` query string）
- **gitlab**：GitLab Releases API v4（`PRIVATE-TOKEN` header，支持自建 baseUrl）

用户可在 Settings → 更新源 tab 添加、设为默认、测试连接、删除自定义源；内置官方源（GitHub `oneMuggle/sage`）作为不可删除的兜底（不落 store，`id='__builtin__'` 纯内存标识）。

> **2026-12 变更**：内置默认源从 `https://updates.sage.app`（generic-http，域名已失效）切换为 GitHub Releases（`oneMuggle/sage`）。`updates.sage.app` 仅保留在 legacy manifest 路径（provider 缺失时的兜底），且当前 DNS 不可解析。修复细节见 §6.2。

### 阶段交付

| Phase | 内容 | PR |
|---|---|---|
| Phase 1 | 抽象层骨架（`UpdateProvider` interface + `ProviderRegistry` + `ProviderStore` + `providerIpc` + 4 平台骨架） | #588 |
| Phase 2 | UI（Settings ProvidersManager）+ preload API + token 加密安全审计 + feature flag 入口 | #613 |
| Phase 3.1 | GitHub provider 完整实现 | #616 |
| Phase 3.2 | Gitee provider 完整实现 | #617 |
| Phase 3.3 | GitLab provider 完整实现（自建 baseUrl 支持） | #618 |
| Phase 3.4 | feature flag 全开（dev/prod 默认 ON） | #619 |
| Phase 4.1 | E2E 旅程（hermetic Playwright） | #620 |
| Phase 4.4 | CHANGELOG + alpha tag | 待发 |

---

## 2. 架构图

```
┌─────────────────────────────────────────────────────────────────┐
│                       Renderer (React)                           │
│  Settings → Providers tab → ProvidersManager.tsx                 │
│  - 列表 / 设为默认 / 测试连接 / 删除 / 添加                        │
│  - 调用 window.electronAPI.providers.{list,get,add,setDefault,…}  │
└─────────────────────────┬───────────────────────────────────────┘
                          │  preload bridge (contextBridge)
┌─────────────────────────▼───────────────────────────────────────┐
│                    Main (Electron)                                │
│  providerIpc (ipcMain.handle)                                    │
│   ├─ providers.list/get   → ProviderStore                       │
│   ├─ providers.add        → ProviderStore + ProviderRegistry    │
│   ├─ providers.setDefault → ProviderStore                       │
│   ├─ providers.remove     → ProviderStore                       │
│   └─ providers.test       → provider.checkForUpdates() / ping() │
└─────────────────────────┬───────────────────────────────────────┘
                          │
       ┌──────────────────┼──────────────────────┐
       ▼                  ▼                      ▼
┌─────────────┐   ┌────────────────┐    ┌──────────────────┐
│ ProviderStore│   │ ProviderRegistry│    │  UpdateManager    │
│ (electron-   │   │ - generic-http │    │  (status state    │
│  store +     │   │ - github       │    │   machine)        │
│ safeStorage) │   │ - gitee        │    └─────────┬──────────┘
└─────────────┘   │ - gitlab       │              │
                  └────────┬───────┘              │
                           │                       │
                           ▼                       │
                  ┌────────────────────┐            │
                  │ UpdateProvider     │            │
                  │  (platform impl)   │            │
                  │  - checkForUpdates │◄───────────┘
                  │  - downloadAsset   │
                  │  - ping            │
                  └─────────┬──────────┘
                            │ HTTPS
       ┌────────────────────┼──────────────────────┐
       ▼                    ▼                      ▼
  updates.sage.app    github.com/api/v3       gitee.com/api/v5   gitlab.com/api/v4
  (generic-http,      releases                releases           releases
   RSA-SHA256)         (Bearer opt)            (?access_token)    (PRIVATE-TOKEN)
```

---

## 3. 模块清单

### 3.1 类型层（`electron/update/`）

| 文件 | 职责 |
|---|---|
| `providerConfig.ts` | `GithubConfig` / `GiteeConfig` / `GitlabConfig` / `GenericHttpConfig` 4 个 discriminated union；`isXxxConfig` 类型守卫 |
| `providers/base.ts` | `UpdateProvider` interface（`checkForUpdates` / `downloadAsset` / `ping`），`NormalisedRelease` / `ProviderChannel` / `ProviderError` |
| `providers/registry.ts` | `ProviderRegistry` — 工厂注册表 (`register(type, factoryFn)`) |
| `providers/genericHttp.ts` | generic-http 实现（RSA-SHA256 签名校验 + 进度回调 + 错误映射） |
| `providers/github.ts` | GitHub Releases API（**统一** `/releases?per_page=10` 列表端点 + 按 `prerelease` 布尔客户端过滤 + `excludeTagPatterns` 正则排除 + asset `digest`→sha256 checksum 填充 + 资产排序） |
| `providers/gitee.ts` | Gitee Releases API v5（access_token query string） |
| `providers/gitlab.ts` | GitLab Releases API v4（PRIVATE-TOKEN header + URL-encoded projectId + upcoming_release 字段） |
| `providerStore.ts` | electron-store + safeStorage 加密存储（token 等敏感字段） |
| `providerIpc.ts` | IPC handlers + `maskToken()` 阻止 raw token 泄露到 renderer |
| `featureFlag.ts` | `ENABLE_UPDATE_PROVIDERS_UI()` — 默认 ON，env `SAGE_EXPERIMENTAL_PROVIDERS=0` 强制关闭 |

### 3.2 主进程挂载（`electron/main.ts`）

```ts
// Phase 3 完整版（provider 注册块）
providerRegistry.register('generic-http', (cfg) => createGenericHttpProvider({...}));
providerRegistry.register('github',       (cfg) => createGithubReleasesProvider({...}));
providerRegistry.register('gitee',        (cfg) => createGiteeReleasesProvider({...}));
providerRegistry.register('gitlab',       (cfg) => createGitlabReleasesProvider({...}));
updateManager = new UpdateManager({ providerStore, providerRegistry });
if (ENABLE_UPDATE_PROVIDERS_UI()) {
  cleanupProviderIpc = registerProviderIpc(ipcMain, { providerStore, updateManager });
}
```

### 3.3 渲染层（`src/`）

| 文件 | 职责 |
|---|---|
| `src/shared/types/electron-api.ts` | `ProviderConfigSummary` 类型 + `window.electronAPI.providers` shape |
| `src/shared/updateFeatureFlag.ts` | renderer 端 flag（默认 ON，`window.__DISABLE_PROVIDERS__=true` 强制关闭） |
| `src/pages/settings/ProvidersManager.tsx` | UI（表格 + 添加按钮 + 操作列），所有 testid 暴露给 E2E |
| `src/pages/settings/Settings.tsx` | tab 容器 — `ENABLE_UPDATE_PROVIDERS_UI() && activeTab === 'providers'` 时挂载 |

### 3.4 测试覆盖

| 类型 | 文件 | 数量 |
|---|---|---|
| Unit (main) | `electron/update/__tests__/*.test.ts` | 12 文件, 40 测试 |
| Unit (provider) | `electron/update/__tests__/providers/{genericHttp,github,gitee,gitlab}.test.ts` | 4 文件, 19 测试 |
| Unit (renderer) | `src/pages/settings/__tests__/ProvidersManager.test.tsx` | 1 文件 |
| E2E (hermetic) | `e2e/hermetic/providers-manager.e2e.ts` | 1 文件, 2 journey（tab 可见 + 完整闭环） |

---

## 4. 接口契约

### 4.1 `UpdateProvider` 接口

```ts
interface UpdateProvider {
  readonly type: 'generic-http' | 'github' | 'gitee' | 'gitlab';
  readonly id: string;
  readonly displayName: string;
  readonly channels: ProviderChannel[];

  checkForUpdates(channel: string, opts?: { signal?: AbortSignal }): Promise<NormalisedRelease | null>;
  downloadAsset(release: NormalisedRelease, assetId: string, opts?: { signal?: AbortSignal; onProgress?: (received: number, total: number) => void }): Promise<string>;
  ping(opts?: { signal?: AbortSignal }): Promise<{ ok: boolean; latencyMs: number; error?: string }>;
}
```

### 4.2 `NormalisedRelease`

```ts
interface NormalisedRelease {
  version: string;             // 去掉前缀 'v'
  channel: string;             // 'stable' | 'beta' | 'alpha'
  publishedAt: string;         // ISO8601
  releaseNotes?: string;
  assets: Array<{
    id: string;
    name: string;              // 平台过滤: .exe/.dmg/.AppImage 或 'Setup'
    size: number;
    downloadUrl: string;
    signature?: string;        // generic-http RSA 签名（GitHub 路径不使用）
    checksum?: {               // GitHub 路径由 asset.digest 填充
      algo: 'sha256' | 'sha512';
      value: string;
    };
  }>;
  raw: unknown;                // 原始响应（调试用）
}
```

### 4.3 `channelMap` 语义（统一所有平台）

`channelMap` 的值表示 **该 channel 是否允许 prerelease**。GitHub provider **统一走列表端点** `GET /releases?per_page=10`，客户端按 `prerelease` 布尔过滤（不再用 `/releases/latest`——后者在当前"全部版本都是 prerelease"的现实下会命中远古 stable）：

| channel | channelMap 值 | 平台行为 |
|---|---|---|
| `stable` | `false`（默认，用户自建源） | `/releases?per_page=10` + 过滤 `prerelease !== true` |
| `alpha`/`beta` | `true` | `/releases?per_page=10` + 含 prerelease |

GitHub / Gitee 用 `prerelease` 布尔字段区分；GitLab 用 `upcoming_release` 字段区分。

> **内置 GitHub 源**：`BUILTIN_GITHUB_CONFIG.channelMap = { stable: true, beta: true, alpha: true }`。因为官方发布全部是 prerelease 形态（`v0.4.9-alpha.N`），把三条通道都映射到 prerelease 集合，默认通道（stable）才能拿到最新官方构建。用户自建 GitHub provider 仍可用 `channelMap` 做严格通道隔离。

### 4.4 IPC 命令（`window.electronAPI.providers.*`）

| 命令 | 入参 | 返回 | 备注 |
|---|---|---|---|
| `list()` | — | `ProviderConfigSummary[]` | 全部源（内置 + 用户），token 已 mask |
| `get(id)` | `id: string` | `ProviderConfigSummary \| null` | |
| `add(payload)` | `Omit<ProviderConfigSummary, 'id' \| 'createdAt' \| 'updatedAt'>` | `ProviderConfigSummary` | id 后端生成 |
| `remove(id)` | `id: string` | `{ status: 'ok' }` | 内置源 (`__builtin__`) 拒绝删除 |
| `setDefault(id)` | `id: string` | `{ status: 'ok' }` | 唯一默认 |
| `test(id)` | `id: string` | `{ ok: boolean; latencyMs: number; error?: string }` | 走 provider 的 `checkForUpdates()` + `ping()` |

### 4.5 错误信封（`ProviderError`）

```ts
class ProviderError extends Error {
  constructor(message: string, public readonly status?: number) { ... }
}
```

- HTTP 401/403 → `凭证无效（HTTP {status}）`
- HTTP 404 → `{仓库/项目}不存在`
- 其他 5xx → `平台返回 HTTP {status}`
- 网络错 → fetch reject 透传

---

## 5. 安全设计

### 5.1 token 加密

`ProviderStore` 用 Electron `safeStorage`（macOS Keychain / Windows DPAPI / Linux kwallet/gnome-libsecret）加密 token 字段，写入 electron-store 的 JSON 文件前先 encrypt。读取时 decrypt，且 IPC 返回前 `maskToken()` 把 `config.token` 字段替换成 `'***masked***'` —— renderer 永远不接触 raw token。

### 5.2 IPC contextBridge 隔离

`providers.*` 命令经 preload 的 `contextBridge.exposeInMainWorld('electronAPI', { providers: { … } })` 暴露，不绕过 sandbox。

### 5.3 输入校验

`providerConfig.ts` 的 4 个 `isXxxConfig` 类型守卫在 IPC handler 入口处校验 payload；任意 type-confusion 攻击都会被类型守卫拦截（type guard + 字段必填检查 + 类型断言）。

### 5.4 路径沙箱

`downloadAsset` 写入 `cache/sage-update-{version}.tmp`（相对路径），不走绝对路径构造；后续 UpdateManager 接 file path 后由 Electron `app.updateFromFile()` 处理（已存在流程，未在本系统重复）。

---

## 6. 与现有 UpdateManager 的集成

- `UpdateManager.checkForUpdate()` 调用 → `providerRegistry.create(config.type).checkForUpdates(channel)`
- `UpdateManager.applyUpdate(asset)` → `provider.downloadAsset(release, assetId, { onProgress })` → file path → 现有 electron-updater 链路
- `UpdateManager.currentProviderId` 决定下次走哪个 provider；切换 provider 不需重启
- `providerStore` 是 single source of truth，所有 provider 实例从它派生

### 6.1 channelMap 实际使用

```ts
// 用户添加 GitHub provider:
{
  channelMap: { stable: false, beta: true, alpha: true }
}
```

实现：

```ts
const wantPrerelease = cfg.channelMap[channel] ?? false;
// 1) 拉取 /releases?per_page=10（GitHub 按 created_at desc 返回）
// 2) 按 excludeTagPatterns 正则排除 tag（如 '-win7$'）
// 3) 过滤：wantPrerelease ? 全部 : prerelease !== true
// 4) 取首个候选（GitHub 默认已排序）
```

- `wantPrerelease === false`：过滤 `prerelease !== true`
- `wantPrerelease === true`：含 prerelease，取最新一条

### 6.2 内置 GitHub 源与 v2 修复（2026-12）

内置默认源改为 GitHub `oneMuggle/sage`（`featureFlag.ts:BUILTIN_GITHUB_CONFIG`），修掉真机实测发现的可插拔链路 5 处断点：

| 断点 | 修复 |
|---|---|
| 内置源指向死域名 `updates.sage.app` | `init()` 无用户默认 provider 时回退到内置 GitHub provider |
| stable 通道命中 2022 年 `v0.2.0-lts` | 统一列表端点 + 客户端 prerelease 过滤（不再用 `/releases/latest`） |
| provider 路径缺版本比较（会推降级） | `performProviderCheck` 增加 `isNewerVersion(release.version, currentVersion)` 守卫；解析失败静默按"无更新"处理 |
| alpha 通道给 main 用户推 win7 包 | `GithubConfig.excludeTagPatterns=['-win7$']` 排除 win7 LTS 构建（win7 分支同步时该字段语义相反，见工作树备注） |
| GitHub provider 无完整性校验 | 解析 asset `digest`→sha256 `checksum`；下载后校验，不匹配删除临时文件并拒绝；无 checksum 且 `requireArtifactSignature` → fail-closed 拒绝 |

**下载完整性**：`performProviderDownload` 对 `type==='github'` 的活跃 provider 生效。`requireArtifactSignature` 解析顺序：用户 store 配置的 github 源取自身值；内置源取 `BUILTIN_GITHUB_CONFIG.config.requireArtifactSignature`（`true`）。generic-http 源仍走 RSA 签名校验（其 manifest 不带 checksum）。

**资产排序**（`normalise` 的 `rankAssets`）：完整版（含版本号、无 `-core`/`-cython`/`-latest`）> 变体（`-core`/`-cython`）> `-latest` 别名，避免把 win7-core 或 latest 别名当正式包交付。

---

## 7. 失败模式与降级

| 场景 | 行为 |
|---|---|
| `ENABLE_UPDATE_PROVIDERS_UI()` 关 | `providerIpc` 不挂载 → 调用 `window.electronAPI.providers.*` 直接 undefined → UI 静默（Settings tab 不显示） |
| Provider 注册失败（`create(cfg)` throw） | `UpdateManager.init()` catch 后 log error + 切到内置 GitHub 兜底（`oneMuggle/sage`） |
| provider checkForUpdates 返回 401/403/404 | `ProviderError` 抛出 → UI 显示 "凭证无效" 弹窗，**不**自动回退到内置源（让用户主动修） |
| provider checkForUpdates 返回 null | UI 显示 "已是最新" |
| 多个用户源 + 默认源被删 | `setDefault` 自动迁移到第一个 enabled user source；都没有 → 退回内置 |

---

## 8. Feature flag 与回滚

```bash
# 关闭 UI（紧急回滚）
SAGE_EXPERIMENTAL_PROVIDERS=0 ./node_modules/.bin/electron --no-sandbox .

# renderer 端也可单独关闭（preload 注入 --sage-disable-providers-ui=1）
```

回滚后用户看到的是 1.0 时代的更新流程（无 ProvidersManager tab，无 pluggable UI）。

---

## 9. E2E 覆盖范围

`e2e/hermetic/providers-manager.e2e.ts`（Playwright `e2e-root` project）：

1. **Tab 可见** — feature flag 全开后，`Settings → 更新源` 出现，内置 Official 行可见
2. **完整闭环** — Add GitHub（mock prompt 链）→ SetDefault（默认标记迁移）→ Test（ok alert）→ Remove（confirm dialog）→ 行消失

mock 通过 `page.addInitScript` 注入 `window.electronAPI.providers.{list,get,add,remove,setDefault,test}` 全部 6 个方法，模拟主进程行为；IPC 调用序列被记录到 `window.__providersCalls` 供断言。

---

## 10. 后续可扩展点

- **Wizard UX** — 当前 `ProvidersManager.onAdd()` 仍用 `window.prompt()` 串 6 步（type/displayName/owner/repo/token/...）。Phase 4 wizard 计划：用 `<input type="password">` + 4 步引导，token 不再 echo。
- **provider 健康度周期巡检** — 当前仅在用户点 "测试连接" 时触发；后续可加 7-day 自动 ping + 在 Settings 顶部 banner 提示失败。
- **离线 cache** — ProviderStore 可加 24h 缓存 manifest，避免每次启动都拉网络。
- **provider hot-swap** — UpdateManager 已支持，但 IPC 路径在 runtime 切换 provider 时需要 rebuild state machine；目前仅在 init 时建一次。

---

## 11. 自动更新调度与更新日志拉取（2026-12-22）

仓库公开后补齐"自动更新 + 更新日志"两块缺口，同时把默认行为改保守：

### 11.1 默认策略 = manual

- `ConfigManager` 默认 `updateStrategy` 从 `auto-download` 改为 **`manual`**（`electron/updateConfig.ts`、`electron/updateState.ts` 默认状态、`settingsRegistry` 元数据同步）。
- **自动下载与静默升级默认都不勾选**，一切自动动作需用户在 设置 → 更新 显式开启；已持久化的用户配置不回写。

### 11.2 provider 路径状态机对齐 + 自动策略接通

- `UpdateManager.performProviderCheck` 此前只返回 CheckResult **不写 UpdateState**（弹窗永不弹出、重启即丢）。现与 legacy 路径对齐：写入 `lastCheckTime / updateAvailable / availableUpdate{version, releaseNotes}` → `setState` → `notifyStateChange`；写回前重读最新状态只合并检查字段（避免网络请求期间的并发写入被旧快照覆盖）；检查失败保留既有 `availableUpdate`，只刷新 `lastCheckTime`。
- 检查到更新后按 `config.updateStrategy` 触发 `runProviderAutomaticUpdate`：`auto-download` 自动下载（幂等：`pendingUpdate.version` 相同且 `userData/update-cache/` 中安装包仍在且 sha512 校验通过才跳过，否则重下）；`auto-install` 仅 Windows 执行静默安装（NSIS `/S --force-run`），非 Windows 降级为仅下载。`installUpdate` 在 provider 路径下若 `providerInstallerPath` 为空（跨重启）会先按 `pendingUpdate` 的 sha512 从 `update-cache` 恢复，恢复失败直接拒绝（保持状态可重试，绝不落入 `updater.quitAndInstall()` 空路径）。
- 新增 `update:get-state` IPC（`UpdateManager.getState()`）+ preload `updates.getState()`；`UpdateDialog` 挂载时拉一次初始状态 hydration（事件可能先到时不覆盖）。

### 11.3 定时/启动自动检查调度器

`electron/update/scheduler.ts` 的 `UpdateScheduler`：

| 行为 | 说明 |
|---|---|
| 首查 | `start()` 后延迟 `initialDelayMs`（默认 60s），避开启动/健康检查竞争 |
| 周期 | 每次检查后按 `config.checkIntervalHours` 重排（默认 24h） |
| 禁用 | `checkIntervalHours <= 0` 时整体不调度 |
| 重排 | 订阅 `UpdateManager.onConfigChange()`（`setStrategy/setChannel/setConfigPatch` 触发） |
| 失败 | 仅 `logger.warn`，不抛错、不弹窗；与手动检查经 `checkPromise` 合流 |

装配点：`electron/main.ts` `registerIpcHandlers()`（`registerUpdateIpc` 之后，`compatAppFeatures.updateCheck=false` 时不启动）；`before-quit` 清理处 `stop()`。

### 11.4 更新日志拉取（远端 CHANGELOG）

`electron/remoteChangelog.ts` 的 `ChangelogService`：

- **来源**：`https://raw.githubusercontent.com/{owner}/{repo}/main/CHANGELOG.md`；`owner/repo` 解析自当前 active GitHub 更新源（`UpdateManager.getActiveGithubRepo()`；内置默认 `oneMuggle/sage`）；active provider 非 GitHub 类型直接走本地。
- **缓存**：`userData/changelog-cache.json` = `{ etag?, fetchedAt, content }`；TTL 6h，过期后带 `If-None-Match`（304 → 刷新 fetchedAt）。
- **校验**：响应 ≤ 2MB、包含 `## [` 版本段。纯文本读取，无执行面。
- **降级顺序**：新鲜缓存 → 远端 → 过期缓存（`stale: true`）→ 打包内本地 `CHANGELOG.md`。
- **IPC/前端**：`sage:changelog:read-remote` → `{ source: 'remote'|'cache'|'local', content, fetchedAt?, stale? }`（`sage:changelog:read` 保留为本地兜底）；payload `{force: true}`（preload `changelogAPI.readRemote(true)`）跳过 TTL 短路供手动刷新；`ChangelogTab` 改走远端，来源栏显示来源/更新时间 + 刷新按钮（force 刷新），`readRemote` 缺失时回退 `read()`。

### 11.5 链路修复

- `github.ts` `downloadAsset` 落点由相对路径 `cache/` 改为 `userData/update-cache/sage-update-<version>.tmp`（打包后 cwd 可能只读）。
- `ProvidersManager` 添加表单新增 **排除 tag 正则**（逗号分隔，GitHub 类型，如 `-win7$`）与 **要求资产签名校验** 开关（新源默认 `true` fail-closed）；`providerIpc` 在 `provider:add` / `provider:update` 校验 `excludeTagPatterns`（字符串数组且正则可编译）与 `requireArtifactSignature`（布尔）。
- 发布侧配合：alpha 阶段内置 `channelMap` 维持三渠道 `true`；首个正式版发布时把 `stable` 切 `false`。macOS 仍无构建产物、Linux 不支持自动安装（不在本轮范围）。

### 11.6 用户友好 release-notes 发布面接线（2026-12-28）

双层更新日志（`release-notes/v{version}.md` 用户说明 + `CHANGELOG.md` 技术明细）此前只在应用内可见，发布面三处补齐：

- **GitHub Release 正文**：`scripts/build-release-body.mjs` 组合 `tier 提示 + release-notes`（win7 变体保留 Downloads 表/Win7 前置/风险声明模板），`release.yml`（main）与 `release-win7.yml`（win7 分支）发布 step 改用 `body_path`；`generate_release_notes: true` 保留，自动 PR 列表追加在正文之后作技术附录。
- **时序缺口**：说明草稿由 tag push 后的 `generate-release-notes.yml` PR 合入，赶不上本次构建——`release.yml` / `release-win7.yml` 在 electron-builder 之前加 **Ensure user-friendly release notes exist**：tag 提交缺本版说明时用 `generate-release-notes.mjs` 即时生成草稿，随 extraResources 打进安装包（Help 页当前版本才有说明）；组合 body 步骤在说明仍缺失时退回最小模板，不阻断发布。
- **更新弹窗优先级**：`UpdateDialog` Phase 1 改为 `本地 release-notes || 远端 releaseNotes`（本地友好说明优先；远端 body 历史版本是通用模板 + PR 列表），版本切换时先清空旧 `localReleaseNotes` 并取消未完成读取（防旧版本残留）。
- **生成器小修**：`generate-release-notes.mjs` `featureName()` 兼容中文破折号 `——`（无空格）与全角冒号切分，修复 H3 标题被截断（`…`）/正文重复。

---

## 12. 文件索引

| 路径 | 行数（approximate） | 说明 |
|---|---|---|
| `electron/update/providerConfig.ts` | ~80 | 4 平台配置类型 + 类型守卫 |
| `electron/update/providers/base.ts` | ~50 | UpdateProvider interface |
| `electron/update/providers/registry.ts` | ~30 | 工厂注册表 |
| `electron/update/providers/genericHttp.ts` | ~250 | 通用 HTTP 源（RSA-SHA256；用户自建，非内置） |
| `electron/update/providers/github.ts` | ~205 | GitHub API（内置官方源；列表端点 + 排除 + checksum + 排序） |
| `electron/update/providers/gitee.ts` | ~140 | Gitee API |
| `electron/update/providers/gitlab.ts` | ~140 | GitLab API |
| `electron/update/providerStore.ts` | ~150 | electron-store + safeStorage |
| `electron/update/providerIpc.ts` | ~160 | IPC + maskToken + github 配置校验 |
| `electron/update/scheduler.ts` | ~110 | 周期更新检查调度器（2026-12-22） |
| `electron/remoteChangelog.ts` | ~170 | 远端 CHANGELOG 拉取（TTL 缓存/ETag/降级链，2026-12-22） |
| `electron/update/featureFlag.ts` | ~40 | env-based flag |
| `src/shared/updateFeatureFlag.ts` | ~25 | renderer 端 flag |
| `src/pages/settings/ProvidersManager.tsx` | ~200 | UI |
| `src/pages/settings/__tests__/ProvidersManager.test.tsx` | ~80 | UI unit |
| `e2e/hermetic/providers-manager.e2e.ts` | ~237 | E2E journey |

---

## 13. 关联章节

- [`./20-electron.md`](./20-electron.md) — Electron 桌面壳（含 UpdateManager 启动流程）
- [`./30-release-tiers.md`](./30-release-tiers.md) — alpha/beta/stable 渠道定义（channelMap 直接对应 stable/alpha/beta 三个 channel）
- [`./44-bash-tool.md`](./44-bash-tool.md) — 类似的 plugin/registry 架构参考
- [`./47-git-worktree-workflow.md`](./47-git-worktree-workflow.md) — 本系统的 5 个 PR 都在 worktree 下完成