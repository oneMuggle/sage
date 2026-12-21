# 用户数据目录生命周期（安装可选位置 + 卸载可选清理）实施计划

> 日期：2026-12-21
> 分支：`feat/user-data-dir-lifecycle`
> 状态：实施中

## 1. 背景与目标

sage 目前的「用户信息目录」分散在两个根：

| 根 | 内容 | Electron 侧解析 | 后端侧解析 |
|---|---|---|---|
| `%APPDATA%\Sage`（`app.getPath('userData')`） | sage.db、settings.json、audit、models、logs、backups、diagnostics、pets、Chromium profile | `electron/userDataPaths.ts`（`SAGE_USER_DATA_DIR` > packaged userData > dev `cwd/data`） | `SAGE_USER_DATA_DIR`（Electron spawn 注入） |
| `~/.sage` | skills、personas、SAGE.md 全局规则、workflow scripts、literature 站点/缓存、grounding-index、citation_cache.db 等 | — | 约 27 处硬编码 `Path.home() / ".sage"`（部分站点 `SAGE_USER_DATA_DIR` 优先） |

安装器（`build/installer.nsh`，electron-builder NSIS）目前不涉及任何用户数据；卸载时也不询问是否清理。

**目标**（对标 hermes-agent / deepseek-harness / ZCode / openclaw 的成熟做法）：

1. **安装时可选用户信息目录位置**：NSIS 向导新增「用户数据位置」页；选定目录 R 后，Electron userData 与 `~/.sage` 内容统一落到 R 与 `R\.sage`；选择持久化在 `HKCU\Software\Sage\UserDataDir`；静默安装支持 `/DATADIR=<path>`。
2. **卸载时可选清理用户信息目录**：卸载器交互询问（默认「否」= 保留）；静默卸载默认保留、`/CLEAN_DATA` 显式清理；带所有权/路径守卫与清理报告；**升级流程（`${isUpdated}`）绝不清理**。
3. **运行时基础**：统一后端 `~/.sage` 解析（新 env `SAGE_HOME`，优先级 `SAGE_HOME` > 既有 fallback），Electron 启动最早期读取注册表指针并 `app.setPath('userData', …)`。

**不在本轮范围**：应用内「修改数据存储路径」设置 UI（复制迁移 + 重启生效，ZCode 模式）——留待下一轮；Linux deb `afterRemove` 脚本（文档 + env 覆盖即可）。

## 2. 涉及的文件与模块

### 新增

| 文件 | 职责 |
|---|---|
| `backend/utils/sage_home.py` | 用户级 Sage 主目录解析器：`sage_home()` = `SAGE_HOME` env > `Path.home()/".sage"`；`sage_user_root()` = `SAGE_HOME` > `SAGE_USER_DATA_DIR` > `~/.sage`（供历史上前者优先的站点使用） |
| `electron/bootstrapUserData.ts` | 副作用模块：packaged 下读 `HKCU\Software\Sage\UserDataDir`（`reg query`，仅 win32）→ 校验 → `app.setPath('userData', dir)` → 写 `.sage-userdata` marker → `process.env.SAGE_HOME = <dir>\.sage`；导出 `getUserDataBootstrapReport()` |
| `electron/__tests__/bootstrapUserData.test.ts` | 解析/校验/应用逻辑单测（mock electron，参照 `userDataPaths.test.ts`） |
| `backend/tests/unit/utils/test_sage_home.py`（或就近目录） | `sage_home` / `sage_user_root` 单测 |
| `tests/packaging/installer-user-data.spec.ts` | 静态断言：installer.nsh 含关键宏/参数/守卫；`.cmd` 启动器读注册表指针；`electron-builder.yml` 不启用 `deleteAppDataOnUninstall`；`main.ts` 的 import 顺序（bootstrap 先于 crashGuard/logger） |
| `tests/packaging/windows-installer-smoke.ps1` | Windows 手工/CI smoke 步骤（交互卸载保留/删除、静默、`/CLEAN_DATA`、`--updated`、`/DATADIR`、自定义目录清理） |

### 修改

| 文件 | 改动 |
|---|---|
| `electron/main.ts` | `import './bootstrapUserData'` 放在 `electron` 之后、`./crashGuard` / `./logger` 之前；随后 `logger.info('userData bootstrap', getUserDataBootstrapReport())`（bump `architecture-baseline.json` 中 main.ts 行数） |
| `architecture-baseline.json` | `electron/main.ts` 行数基线 bump |
| `build/installer.nsh` | 新增安装页（`customPageAfterChangeDir`）、校验/指针/marker/迁移（`customInstall`）、卸载清理（`customUnInstall`） |
| `resources/SageDoctor.cmd`、`resources/SageWeb.cmd`、`resources/SageCLI.cmd` | 默认值改为：注册表指针 > `%APPDATA%\Sage`；`SAGE_DB_PATH` 跟随解析结果；有指针时 `SAGE_HOME=<dir>\.sage` |
| 后端 ~27 处 `Path.home() / ".sage"` 站点（见 §4 M1 清单） | 改为 `sage_home()` / `sage_user_root()`（保持既有行为不变：env 未设时逐字节等价） |
| `docs/technical/26-packaging-matrix.md` | 新增「用户数据目录与卸载清理」章节 |
| `docs/user-manual/01-desktop.md` | 数据存储位置 + 卸载是否删除数据的说明 |

## 3. 技术方案

### 3.1 数据目录映射

- 未自定义（默认，行为与现状一致）：Electron userData = `%APPDATA%\Sage`；后端 home = `~/.sage`（`SAGE_HOME` 不注入）。
- 自定义根 R（安装时选择，存 `HKCU\Software\Sage\UserDataDir`）：
  - Electron：bootstrap 在 logger/crashGuard 之前 `app.setPath('userData', R)` → 所有 `app.getPath('userData')` 调用点（logs、sage.db、settings、models、Chromium profile…）自动跟随。
  - 后端：bootstrap 设 `process.env.SAGE_HOME = R\.sage`，spawn 时既有的 `...process.env` 继承使其对所有子进程（backend、doctor、rescue）生效；`SAGE_USER_DATA_DIR` 仍由 `resolveSageUserDataDir()` 得到 R。
- 优先级（后端 `sage_home()`）：`SAGE_HOME` env > `Path.home()/".sage"`；历史「`SAGE_USER_DATA_DIR` 优先」的站点用 `sage_user_root()`：`SAGE_HOME` > `SAGE_USER_DATA_DIR` > `~/.sage`。
- 指针语义：注册表值存在且（大小写不敏感地）不等于默认 `%APPDATA%\Sage` 才视为自定义；否则视同默认（不设 SAGE_HOME）。

### 3.2 Electron bootstrap（`electron/bootstrapUserData.ts`）

```ts
export const SAGE_DATA_REGISTRY_KEY = 'HKCU\\Software\\Sage';
export const SAGE_DATA_REGISTRY_VALUE = 'UserDataDir';
export const SAGE_USER_DATA_MARKER = '.sage-userdata';

export interface BootstrapReport {
  source: 'registry' | 'default' | 'invalid-pointer' | 'not-packaged';
  dir: string | null;
  pointer?: string | null;
  reason?: string;
}

export function parseRegQueryOutput(valueName: string, stdout: string): string | null;
export function readRegistryUserDataDir(query?: (k: string, v: string) => string | null): string | null;
export function validateCustomUserDataDir(dir: string, opts: {
  defaultUserDataDir: string; userProfile: string; installDir: string | null;
  platform: NodeJS.Platform; env?: NodeJS.ProcessEnv;
}): { ok: boolean; reason?: string };
export function applyConfiguredUserDataDir(electronApp?: Electron.App, deps?: {...}): BootstrapReport;
export function getUserDataBootstrapReport(): BootstrapReport | null;
```

- 模块顶层调用 `applyConfiguredUserDataDir(app)`（副作用），`getUserDataBootstrapReport()` 供 `main.ts` 在 logger 就绪后记录。
- 仅 `app.isPackaged` 生效（dev 不重定向）。
- 校验规则：绝对路径（win32 需 `^[A-Za-z]:[\\/]`）、拒绝 UNC、拒绝盘符根、拒绝 `== userProfile` 或 userProfile 的祖先、拒绝与安装目录（`app.getAppPath()` 上溯 `resources`）重叠（相等/在其内/其祖先）、拒绝 `%WINDIR%`/`%PROGRAMFILES%`/`%PROGRAMFILES(X86)%` 相等或在其内。校验失败 → 忽略指针（记 report），回落默认。
- `mkdirSync(dir, {recursive:true})` 失败 → 同上回落；成功后写 marker（已存在则跳过）、`setPath('userData', dir)`、设 `process.env.SAGE_HOME`。

### 3.3 NSIS 安装器（`build/installer.nsh`）

常量：`!define SAGE_DATA_REG_KEY "Software\Sage"`、`!define SAGE_DATA_REG_VALUE "UserDataDir"`、`!define SAGE_DATA_MARKER ".sage-userdata"`。

**`customPageAfterChangeDir`**（`Page custom SageDataDirPageShow SageDataDirPageLeave`）：

- `SageDataDirPageShow`：`${if} ${isUpdated}` → `Abort`（升级不显示）；nsDialogs 页（说明文字 + 路径文本框 + 「浏览...」按钮经 `nsDialogs::SelectFolderDialog`）；默认值 = 注册表指针，否则 `$APPDATA\${PRODUCT_FILENAME}`。
- `SageDataDirPageLeave`：取文本 → 去引号/尾斜杠 → `GetFullPathName` 规范化 → 校验：
  - 等于默认（`StrCmp` 大小写不敏感）→ `$SageDataDirChosen = ""`；
  - 否则校验：非盘符根、不在/不等/不包含最终安装目录（按 assistedInstaller 规则 `$INSTDIR` 未含 `${APP_FILENAME}` 时补 `\$APP_FILENAME` 计算）、不等于 `$PROFILE` 且不是其祖先、不在 `$WINDIR`/`$PROGRAMFILES*`、目标非空时须含 `sage.db` 或 `.sage-userdata`；
  - 不合法 → `MessageBox` + `Abort`（留在本页）；合法 → `$SageDataDirChosen = <path>`、`$SageDataDirExplicit = 1`。

**`customInstall`** 追加（先于 VCRedist）：

- 解析 `${GetParameters}` / `${GetOptions}` 的 `/DATADIR=`（静默安装路径，无此参数且静默 → 不做任何改动，保留既有指针）。
- 仅当 `$SageDataDirExplicit == 1` 才写：先做迁移再做注册表写入（失败则不写指针、保持默认）：
  - 迁移：`$APPDATA\${PRODUCT_FILENAME}` 有 `sage.db` 且目标无 `sage.db` → `robocopy "<src>" "<dst>" /E /NFL /NDL /NJH /NJS /NP /R:2 /W:1`（复制不移动，原目录保留为备份；exit < 8 视为成功）；同理 `$PROFILE\.sage` → `<dst>\.sage`。
  - 成功：`CreateDirectory`、写 marker、`WriteRegStr HKCU "${SAGE_DATA_REG_KEY}" "${SAGE_DATA_REG_VALUE}" "$chosen"`。
  - 选择默认：`DeleteRegValue`（清理旧指针）。
  - 说明文案告知：数据已复制到新位置，原目录作为备份可手动删除。

### 3.4 NSIS 卸载器（`customUnInstall`）

`Call un.SageCleanupUserData`（`!ifdef BUILD_UNINSTALLER` 定义）：

1. `${if} ${isUpdated}` → Return（升级绝不清理、不弹窗）。
2. 读 `${GetOptions} $R0 "/CLEAN_DATA"`；读指针 `ReadRegStr HKCU` → 目标列表：
   - dataDir：指针非空 → 指针；否则 `$APPDATA\${PRODUCT_FILENAME}`；
   - homeDir：指针非空 → `<指针>\.sage`；否则 `$PROFILE\.sage`；
   - legacy：指针非空且 `$APPDATA\${PRODUCT_FILENAME}` 仍存在（迁移备份）→ 一并列入。
3. 静默：仅 `/CLEAN_DATA` 时清理，否则 `DetailPrint` 保留说明。交互：`MessageBox MB_YESNO|MB_ICONEXCLAMATION|MB_DEFBUTTON2 … /SD IDNO`，文案列出将删除的具体路径与内容类型，明确「否 = 保留」。
4. 每个候选目录经 `un.SageValidateDeletableDir` 守卫（任一不满足 → 跳过并记入报告）：
   - 非空、非盘符根、`GetFullPathName` 规范化；
   - 不是 `$INSTDIR` 或其祖先/后代；不是 `$PROFILE` 或其祖先；不在/不包含 `$WINDIR`、`$PROGRAMFILES`、`$PROGRAMFILES64`、`$SYSDIR`；
   - 不是 reparse point（`GetFileAttributesW` & 0x400）；
   - 所有权 marker：含 `sage.db` 或 `.sage-userdata`，或 home 特征（`SAGE.md`/`skills`/`personas`/`literature_sites`/`workflows`/`citation_cache.db`/`grounding-index`）。
5. 删除用 `nsExec::ExecToStack 'cmd /c rd /s /q "<dir>"'`（`rd /s` 不递归进 junction）→ 校验目录消失，失败记入报告。
6. 写 `$TEMP\Sage-uninstall-report.txt`（逐目录：已删除/已跳过+原因/删除失败），`DetailPrint` 同步；存在失败项时 `MessageBox` 提示。
7. 无论保留或清理：`DeleteRegValue` + `DeleteRegKey HKCU "${SAGE_DATA_REG_KEY}"`。

### 3.5 启动器 .cmd

三个打包启动器（`SageDoctor.cmd` / `SageWeb.cmd` / `SageCLI.cmd`）在 `SAGE_IS_PACKAGED=1` 后统一改为：

```bat
if not defined SAGE_USER_DATA_DIR (
  for /f "tokens=2,*" %%a in ('reg query "HKCU\Software\Sage" /v UserDataDir 2^>nul ^| findstr /i "UserDataDir"') do set "SAGE_USER_DATA_DIR=%%b"
  if defined SAGE_USER_DATA_DIR set "SAGE_HOME=%SAGE_USER_DATA_DIR%\.sage"
)
if not defined SAGE_USER_DATA_DIR set "SAGE_USER_DATA_DIR=%APPDATA%\Sage"
if not defined SAGE_DB_PATH set "SAGE_DB_PATH=%SAGE_USER_DATA_DIR%\sage.db"
```

## 4. 实施步骤

### M1 后端统一 `~/.sage` 解析

- [x] 新建 `backend/utils/sage_home.py`（`ENV_VAR="SAGE_HOME"`、`sage_home(environ=None)`、`sage_user_root(environ=None)`）
- [x] 单测 `backend/tests/unit/utils/test_sage_home.py`：env 覆盖、fallback、`sage_user_root` 的 `SAGE_HOME > SAGE_USER_DATA_DIR > ~/.sage` 链
- [x] 替换用户级站点（保持默认行为不变）：
  - `backend/api/global_rules_routes.py`、`backend/services/rules_registry.py`、`backend/chat/project_context.py`、`backend/api/rules_import_routes.py`（SAGE.md）
  - `backend/skills/loader.py`、`backend/skills/discovery.py`、`backend/skills/skill_md/{importer,delete,loader}.py`、`backend/api/skill_storage_export_routes.py`、`backend/cli/checks/skills.py`、`backend/cli/harness_export.py`、`backend/skills/specialist_skills.py`、`backend/adapters/out/skill/persona_loader.py`（skills/personas/specialists）
  - `backend/literature/{profile_store,fulltext_index,router}.py`、`backend/literature/verifiers/local_cache.py`（动态化 `_DEFAULT_RELATIVE`）、`backend/mcp/workspace_scope.py`、`backend/services/project_template.py`、`backend/hooks/builtin_audit.py`、`backend/orchestration/workflow_scripts.py`、`backend/auth_gateway/supervisor.py`
  - `sage_user_root()` 站点：`backend/tools/{checkpoint_tool,symbol_search_tool,workspace_index}.py`、`backend/chat/spill.py`、`backend/services/sage_docs/paths.py`、`backend/cli/console_server.py`（`environ` 透传）、`backend/cli/checks/sqlite_writable.py`
  - 更新受影响 docstring/注释（`global_rules_routes.py` 顶部、`services/rescue/paths.py`）
- [x] `grep -rn '\.sage' backend --include='*.py' | grep -v tests` 复查剩余命中均为项目级（`cwd`/workspace）
- [x] 运行相关单测（skill/literature/rules/docs 模块）确认无回归

### M2 Electron bootstrap

- [ ] 新建 `electron/bootstrapUserData.ts`（§3.2）
- [ ] `electron/main.ts`：插入 `import './bootstrapUserData';`（electron 之后、crashGuard 之前）+ logger 启动日志；bump `architecture-baseline.json`
- [ ] 新建 `electron/__tests__/bootstrapUserData.test.ts`：指针有效/无效（相对路径、盘符根、==userProfile、在安装目录内、UNC）/等于默认/非打包/reg 输出解析（含带空格路径）
- [ ] `npx vitest run electron/__tests__/bootstrapUserData.test.ts electron/__tests__/userDataPaths.test.ts electron/__tests__/backendLauncher.test.ts`

### M3 启动器与打包静态测试

- [ ] 三个 `.cmd` 启动器按 §3.5 改造
- [ ] 新建 `tests/packaging/installer-user-data.spec.ts`（§2 所列静态断言）
- [ ] `npx vitest run tests/packaging/`

### M4 NSIS 安装页

- [ ] `build/installer.nsh`：常量、`SageDataDirPageShow/Leave`、校验、`customPageAfterChangeDir`
- [ ] `customInstall`：`/DATADIR=`、marker、robocopy 复制迁移、注册表写入/删除
- [ ] 若本机可装 `makensis`（conda-forge `nsis`，独立环境不污染 base）则搭最小 harness 做编译级语法校验；否则以静态断言 + Windows smoke 脚本覆盖

### M5 NSIS 卸载清理

- [ ] `customUnInstall` + `un.SageCleanupUserData` + 守卫 + `/CLEAN_DATA` + 报告 + 注册表清理（§3.4）
- [ ] `tests/packaging/windows-installer-smoke.ps1`：交互（保留/删除）、静默默认保留、`/CLEAN_DATA`、升级 `--updated` 不动数据、`/DATADIR` 安装、自定义目录清理、非 marker 目录被跳过

### M6 文档

- [ ] `docs/technical/26-packaging-matrix.md`：新增章节（安装数据目录页、注册表指针、`/DATADIR=`、卸载提示与守卫、`/CLEAN_DATA`、升级不清理、Linux env 方案）
- [ ] `docs/user-manual/01-desktop.md`：数据位置说明 + 安装/卸载行为

### M7 收尾验证

- [ ] `npx tsc -p tsconfig.electron.json --noEmit`、`npm run lint`、`node scripts/architecture-check.mjs`
- [ ] `npx vitest run electron/__tests__/bootstrapUserData.test.ts electron/__tests__/userDataPaths.test.ts tests/packaging/`
- [ ] `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest` 相关子集 + `ruff check` 改动文件
- [ ] 按里程碑提交 conventional commits；push 分支 → 开 PR → 监控 CI
- [ ] （后续）release/win7 cherry-pick（main PR 合并后）

## 5. 风险评估与依赖

| 风险 | 缓解 |
|---|---|
| 升级误删数据 | `customUnInstall` 首行 `${if} ${isUpdated}` 返回；smoke 覆盖 `--updated` 场景 |
| 数据目录放进安装目录，更新覆盖丢数据 | 安装页校验拒绝（含 assistedInstaller 的 `${APP_FILENAME}` 补全规则） |
| `RMDir /r` 穿越 junction / 指针被篡改删错目录 | 卸载用 `cmd rd /s /q` 不跟进链接 + reparse 检测 + 路径白名单（仅指针/默认路径）+ 所有权 marker 校验 |
| 指针读取时机晚于 logger | bootstrap 作为 main.ts 首个副作用 import；静态测试锁 import 顺序 |
| 既有桌面用户数据"消失" | 默认链不变（未设 `SAGE_HOME` 时 `~/.sage` 行为逐字节等价）；仅自定义根时才注入 |
| NSIS 无法本地编译 | 静态断言 + Windows smoke 脚本；尽可能用独立环境装 makensis 做编译级检查 |
| 架构棘轮 | 新逻辑放新模块；`electron/main.ts` 仅 +2 行并 bump baseline |
| 迁移（robocopy 复制）失败 | 复制不移动（原目录保留）；失败不写指针、提示并维持默认位置 |

依赖：无新增 npm/pip 依赖；electron-builder NSIS 模板已确认提供 `customPageAfterChangeDir`、`customUnInstall`、`${isUpdated}`、`$PLUGINSDIR`、`nsDialogs`/`LogicLib`/`FileFunc`。
