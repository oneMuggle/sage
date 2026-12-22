# 应用内「数据存储位置」设置实施计划（M2 批次）

> 日期：2026-12-22
> 分支：`feat/in-app-data-dir-relocation`
> 状态：实施中
> 前置：main #3962 `0a48ba52d` / win7 #3963 `1594069a5`（安装可选数据目录 + 卸载可选清理，已合并）

## 1. 背景与目标

上一轮交付了安装期选择用户数据目录 + 卸载期可选清理（指针 `HKCU\Software\Sage\UserDataDir`，`electron/bootstrapUserData.ts` 启动最早期读取并 `app.setPath('userData')` + `SAGE_HOME`）。
遗留项：**安装之后想换数据位置只能重装**。本轮参照 ZCode 的 `updateDataBaseDir` 模式，做应用内设置：

1. 设置页「数据存储位置」：显示当前数据目录（userData）+ 配置目录（`.sage`），可「更改位置…」/「恢复默认位置」。
2. 迁移流程：校验目标 → 复制现有数据（userData 排除 Chromium 缓存；`.sage` 整树复制到 `<新目录>\.sage`）→ 成功才写指针 → 提示重启（可一键重启）。
3. 失败不写指针（原位置不受影响）；目标必须为空目录或不存在。
4. 指针读写扩展：Windows 继续用注册表；非 Windows 用指针文件 `<appData>/sage-data-dir`（bootstrap 同步支持，Linux 也能用）。
5. 顺带清理：删除已完成的旧计划文档 `docs/plans/2026-12-21_user-data-dir-lifecycle.md`；修正 `docs/technical/26-packaging-matrix.md` §6.3 的 `${isUpdated}` 措辞（实现为自带 `IsUpdatedParam` 匹配 `--updated`）。

**不在本轮**：文件级进度事件（用不确定态 spinner + 完成后汇总文件数/字节数）；跨盘优化（复制即是最多一次读写）。

## 2. 涉及的文件与模块

### 新增

| 文件 | 职责 |
|---|---|
| `electron/userDataMigration.ts` | 纯迁移核心（可注入 fs）：`MIGRATION_CACHE_EXCLUDES`、`migrateUserData({currentUserDataDir, currentHomeDir, targetDir, fs?})` 递归复制（跳过符号链接）、错误时清理已创建的目标 |
| `electron/dataDirIpc.ts` | IPC 模块（参照 `updateIpc.ts`）：`data-dir:get-state` / `data-dir:migrate` / `data-dir:relaunch`，全部 `isTrustedRenderer` 守卫；单飞锁 |
| `electron/__tests__/userDataMigration.test.ts` | tmp 目录：排除项、`.sage` 复制、目标非空拒绝、符号链接跳过、部分失败清理 |
| `electron/__tests__/dataDirIpc.test.ts` | get-state/migrate/relaunch 分支（fake app/fs/pointer writer）、非信任 renderer 拒绝 |
| `src/pages/settings/DataDirSection.tsx` | 设置页 section：状态加载、更改位置（selectDirectory + 确认 + 迁移 + 重启）、恢复默认、失败提示；web 模式（无 electronAPI.dataDir）隐藏 |
| `src/pages/settings/__tests__/DataDirSection.test.tsx` | 渲染/更改成功→重启按钮/失败提示/恢复默认/web 隐藏 |

### 修改

| 文件 | 改动 |
|---|---|
| `electron/bootstrapUserData.ts` | `readUserDataDirPointer` 非 win32 读 `<appData>/sage-data-dir` 指针文件；新增 `writeUserDataDirPointer(dir \| null)`（win32 reg add/reg delete，posix 写/删文件）；记录 `getDefaultUserDataDir()`（setPath 前的默认 userData）供 get-state 显示 |
| `electron/__tests__/bootstrapUserData.test.ts` | 补 posix 指针文件读取 / 写删指针用例 |
| `electron/preload.ts` | `electronAPI.dataDir = { getState, migrate, relaunch }`；`selectDirectory` opts 增加可选 `title`/`buttonLabel` |
| `electron/main.ts` | `sage:dialog:select-directory` 支持 opts.title/buttonLabel；注册 `registerDataDirIpc(...)`（+2 行，bump baseline） |
| `architecture-baseline.json` | bump `electron/main.ts`、`electron/preload.ts`、`src/pages/settings/settingsSearchEntries.ts` |
| `src/shared/types/electron-api.d.ts` | `DataDirElectronApiBridge` 类型（d.ts 有 42 行余量） |
| `src/pages/settings/BasicTab.tsx` | 挂载 `<DataDirSection />`（DemoModeSection 之后） |
| `src/pages/settings/settingsSearchEntries.ts` | 新增 `dataDir` 搜索条目（tab: basic） |
| `src/shared/lib/i18n/locales/{zh,en}/settingsUi.ts` | `settings.dataDir.*` 键（zh/en 双语） |
| `docs/technical/26-packaging-matrix.md` | 修 §6.3 措辞；新增 §6.7 应用内修改数据存储位置 |
| `docs/user-manual/01-desktop.md` | 「配置文件位置」自定义位置段补设置页入口 |
| 删除 `docs/plans/2026-12-21_user-data-dir-lifecycle.md` | 已并入技术手册/用户手册，按规则删除 |

## 3. 技术方案

### 3.1 指针读写（`bootstrapUserData.ts`）

- `readUserDataDirPointer({platform, registryQuery, appDataDir})`：
  - win32 → 现有 `reg query HKCU\Software\Sage /v UserDataDir`；
  - 其他平台 → 读 `join(appDataDir, 'sage-data-dir')`（trim 单行文本，空/不存在 → null）。
- `writeUserDataDirPointer(dir | null, {platform, execFile, appDataDir})`：
  - win32：`reg add HKCU\Software\Sage /v UserDataDir /t REG_SZ /d <dir> /f`；`dir=null` → `reg delete ... /v UserDataDir /f`（忽略不存在错误）；
  - 其他平台：`dir=null` → unlink（忽略 ENOENT），否则写单行文件（mkdir -p appDataDir）。
- 模块内 `defaultUserDataDir`：import 时（`applyConfiguredUserDataDir` 之前）记录 `app.getPath('userData')`，导出 `getDefaultUserDataDir()`；`bootstrapReport` 机制不变。
- `applyConfiguredUserDataDir` 的指针读取改走 `readUserDataDirPointer`（不再仅 win32）。

### 3.2 迁移核心（`userDataMigration.ts`）

```ts
export const MIGRATION_CACHE_EXCLUDES: ReadonlySet<string> = new Set([
  'Cache', 'Code Cache', 'GPUCache', 'DawnCache', 'DawnGraphiteCache',
  'DawnWebGPUCache', 'GrShaderCache', 'ShaderCache', 'Crashpad',
]);

export interface MigrationOptions {
  currentUserDataDir: string;
  currentHomeDir: string;   // 当前 .sage 根（自定义时 = <userData>/.sage，默认 = ~/.sage）
  targetDir: string;
  fs?: MigrationFs;         // lstat/mkdir/readdir/copyFile/rm/symlink —— 测试注入
}

export interface MigrationResult {
  files: number;
  bytes: number;
  skippedSymlinks: number;
  copiedHome: boolean;
}

export async function migrateUserData(opts: MigrationOptions): Promise<MigrationResult>;
```

- 目标必须不存在或为空（仅允许已有 `.sage-userdata` marker 文件，视为已存在的空 Sage 目录）→ 否则抛 `MigrationTargetNotEmptyError`。
- userData → target：递归 `copyFile`，顶层跳过 `MIGRATION_CACHE_EXCLUDES`；符号链接跳过并计数（`lstat.isSymbolicLink()`）。
- home → `target/.sage`：存在则整树复制（无排除项）；若 `currentHomeDir` 与 target 重叠则跳过（防自复制）。
- 任意错误：若 target 由本次创建则 `rm -rf target` 后重新抛出。
- 返回 `files/bytes/skippedSymlinks/copiedHome`。

### 3.3 IPC（`dataDirIpc.ts`，参照 `updateIpc.ts` 结构）

- `data-dir:get-state` → `{ isPackaged, currentUserDataDir, currentHomeDir, defaultUserDataDir, isCustom, envOverride: boolean }`
  - `currentUserDataDir = app.getPath('userData')`；`currentHomeDir = process.env.SAGE_HOME ?? (isCustom ? join(currentUserDataDir, '.sage') : join(os.homedir(), '.sage'))`；
  - `envOverride = Boolean(process.env.SAGE_USER_DATA_DIR)`（env 优先时禁止应用内迁移，UI 显示只读提示）。
- `data-dir:migrate`（payload `{ targetDir: string }`）→
  1. `envOverride` → `{ ok: false, error: 'env-override' }`；
  2. `validateCustomUserDataDir(targetDir, {defaultUserDataDir, userProfile, installDir, platform, env})`（复用 bootstrap 校验；`same-as-default` → 走「恢复默认」分支写 null 指针）；
  3. 单飞锁（进行中再次调用 → `{ ok: false, error: 'in-flight' }`）；
  4. `migrateUserData(...)`；成功 → `writeUserDataDirPointer(target === default ? null : target)` → `{ ok: true, targetDir, restartRequired: true, files, bytes }`；异常 → `{ ok: false, error: message }`（不写指针）。
- `data-dir:relaunch` → `app.relaunch(); app.quit();`（before-quit 已做 clean-exit 记录与后端关闭，无需 preventDefault 干预）。
- 全部 handler `isTrustedRenderer(event.sender)` 守卫（与非信任窗口一致性）。
- 依赖注入：`registerDataDirIpc(ipcMain, deps)` 返回 cleanup（removeHandler），与 updateIpc 同构。

### 3.4 preload + 类型

```ts
dataDir: {
  getState: () => ipcRenderer.invoke('data-dir:get-state') as Promise<DataDirState>;
  migrate: (targetDir: string) => ipcRenderer.invoke('data-dir:migrate', { targetDir }) as Promise<DataDirMigrateResult>;
  relaunch: () => ipcRenderer.invoke('data-dir:relaunch') as Promise<{ ok: boolean }>;
}
```

- `selectDirectory` opts 扩展 `{ intent; defaultPath?; title?; buttonLabel? }`（旧调用方不受影响）。
- `electron-api.d.ts` 增加 `DataDirElectronApiBridge` 并在 `ElectronAPI` 接口挂 `dataDir`。
- 新增 IPC 通道均为直接通道（非 `sage:invoke`），不进 COMMAND_ROUTES / ipc-manifest（与 `update:*`、`skills:*` 同列）。

### 3.5 设置页 UI（`DataDirSection.tsx`）

- 位置：`BasicTab`，`<DemoModeSection />` 之后。
- `window.electronAPI?.dataDir` 不存在（web 模式/旧 preload）→ 渲染 `null`（不显示）。
- 卡片内容：标题 + 说明；两行只读路径（数据目录 / 配置目录），自定义时有「自定义」徽标；
  - 自定义时显示「恢复默认位置」按钮；env 覆写时禁用并说明；
  - 「更改位置…」：`selectDirectory({intent:'create', defaultPath: currentUserDataDir, title:'选择新的用户数据目录', buttonLabel:'选择'})` → 页内确认态（按钮切换为「确认迁移：<路径>」+ 取消，避免 window.confirm）→ `dataDir.migrate(path)`；
  - 迁移中：文案「正在复制数据，请勿关闭应用…」（禁用按钮）；
  - 成功：内联成功条 + 「立即重启」（调用 `dataDir.relaunch()`）+ 提示旧目录保留为备份可手动删除；重新拉取 state；
  - 失败：红色错误文案（错误码映射 i18n）。
- i18n 键 `settings.dataDir.*`（zh/en 各 ~15 键）。
- 搜索索引条目：`key: 'dataDir'`, `tab: 'basic'`, `label: '数据存储位置'`, `labelEn: 'Data storage location'`, `keywords: 'data dir userdata sage home 数据目录 存储位置 迁移 转移 disk'`。
- 组件测试用 window.electronAPI stub（参照 LocalOcrCard.test 的 afterEach 清理模式），覆盖：默认态显示路径；更改→确认→ migrate 成功→重启按钮；migrate 失败→错误提示且无重启按钮；自定义态显示恢复默认；无 electronAPI 时渲染 null。

### 3.6 文档与清理

- `26-packaging-matrix.md`：
  - §6.3 把 `` `${isUpdated}`（升级流程调起卸载器）`` 改为 `--updated（升级流程调起卸载器，由自带 IsUpdatedParam / un.IsUpdatedParam 以 GetOptions "--updated" 匹配）`；
  - 新增 §6.7「应用内修改数据存储位置」：设置页入口、校验（复用 bootstrap 守卫，目标必须空）、复制语义（排除 Chromium 缓存、原目录保留为备份）、指针写入（win32 注册表 / 非 win32 `sage-data-dir` 文件）、重启生效、env 覆写时禁用、失败不写指针。
- `01-desktop.md`「配置文件位置」自定义位置 note 补一句设置页入口与重启生效。
- 删除 `docs/plans/2026-12-21_user-data-dir-lifecycle.md`（已合并完成，规则要求删除）。

## 4. 实施步骤

### M0 清理
- [ ] 删除 `docs/plans/2026-12-21_user-data-dir-lifecycle.md`
- [ ] 修 `docs/technical/26-packaging-matrix.md` §6.3 措辞

### M1 指针读写扩展（bootstrapUserData.ts）
- [ ] `readUserDataDirPointer` / `writeUserDataDirPointer` / `getDefaultUserDataDir`
- [ ] `bootstrapUserData.test.ts` 补 posix 指针文件 + 写/删指针用例

### M2 迁移核心（userDataMigration.ts）
- [ ] 实现 + `userDataMigration.test.ts`（排除项/`.sage`/非空拒绝/符号链接跳过/失败清理）

### M3 IPC + preload + wiring
- [ ] `dataDirIpc.ts` + `dataDirIpc.test.ts`
- [ ] preload `dataDir` 桥 + `selectDirectory` opts 扩展；main.ts 对话 handler 扩展 + 注册（bump baseline）
- [ ] `electron-api.d.ts` 类型

### M4 设置页 UI
- [ ] `DataDirSection.tsx` + BasicTab 挂载 + i18n（zh/en）+ 搜索条目 + baseline bump
- [ ] `DataDirSection.test.tsx`

### M5 文档
- [ ] `26-packaging-matrix.md` §6.7；`01-desktop.md` 设置页入口

### M6 验证
- [ ] tsc（electron + 全量 typecheck）、lint、prettier、architecture-check
- [ ] vitest：新测试 + 相关既有（BasicTab / settingsSearchIndex / i18n / ipc-contract / packaging）
- [ ] 提交 + push + PR + CI；合并后 release/win7 同步

## 5. 风险

| 风险 | 缓解 |
|---|---|
| 复制半途失败留下脏目标 | 目标必须空；失败即清理本次创建的目标；不写指针、原目录不动 |
| 复制 Chromium 缓存巨大 | 顶层排除 Cache/Code Cache/GPUCache 等（`MIGRATION_CACHE_EXCLUDES`） |
| 符号链接/junction 被跟随 | 仅 `lstat` + 跳过 symlink（计数回报） |
| env 覆写（`SAGE_USER_DATA_DIR`）与指针语义冲突 | `envOverride` 时设置页禁用迁移并提示 |
| 重启按钮被托盘/未保存逻辑拦截 | 用 `app.relaunch()` + `app.quit()`（before-quit 已有 clean-exit 记录与后端清理；不改写其逻辑），失败时文案引导手动重启 |
| 架构棘轮 | main.ts/preload.ts/settingsSearchEntries 行数为基线满格 → 同提交 bump |
| 非 Windows 指针文件路径跨平台差异 | 用 `app.getPath('appData')` 固定位置；bootstrap 与 IPC 共用同一读写函数 |
