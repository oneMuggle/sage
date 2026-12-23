; build/installer.nsh
;
; Custom NSIS macros for Sage installer.
; Wired in via electron-builder.yml: nsis.include = "build/installer.nsh"
;
; customCheckAppRunning: replaces electron-builder's built-in CHECK_APP_RUNNING
; (which force-kills only its own PID tree and then gives up with a modal
; "cannot be closed" error). Runs inside the install section, before
; uninstallOldVersion, so:
;   - $INSTDIR is final (directory page / /D= already applied);
;   - the installer's CWD has not entered $INSTDIR yet (SetOutPath comes
;     later), so renaming the old install directory cannot be blocked by a
;     locked working directory;
;   - the instfiles page is visible, so DetailPrint updates the status line.
;
;   1. Ask a running Sage.exe to exit gracefully (taskkill without /F sends
;      WM_CLOSE → before-quit releases the Python backend and file handles).
;   2. Poll for up to ~5s, then force-kill the process tree.
;   3. Sweep an orphaned Python backend (left behind by a crash or a manual
;      "close" that only killed Electron).
;   4. Interactive installs get one Retry/Cancel dialog as a last resort;
;      silent installs continue and let the file copy report a real error.
;   5. Run the rollback staging batch (installer only, never the uninstaller).
;
; customInstall: silently install VC++ 2015-2022 Redistributable (x64).
;   - vc_redist.x64.exe is loaded from BUILD_RESOURCES_DIR (= ./resources)
;     into $PLUGINSDIR at install time, then ExecWait runs the silent installer.
;   - The MS installer is idempotent: if VCRedist is already present (or newer),
;     it exits within ~5s without changes.
;   - Required for clean Win7 SP1 first-launch - Electron 21 native modules
;     (ffmpeg.dll, etc.) link against msvcp140.dll and friends.
;
; Reference: https://www.electron.build/configuration/nsis#custom-nsis-script

; ═════════════════════════════════════════════════════════════════════════
; 用户数据目录生命周期（2026-12-21）
;
; 安装向导「用户数据位置」页（customPageAfterChangeDir）：
;   - 默认 %APPDATA%\Sage（Electron userData 默认值）
;   - 自定义目录写入注册表指针 HKCU\Software\Sage\UserDataDir
;     （与 electron/bootstrapUserData.ts、resources/Sage*.cmd 共享同一键值）
;   - 非默认目录带 .sage-userdata 所有权 marker；应用启动时
;     app.setPath('userData', <dir>) 并把 SAGE_HOME 导出为 <dir>\.sage，
;     让后端 ~/.sage 状态（技能/人设/SAGE.md/文献缓存）跟随同一根目录
;   - 已有默认位置数据时：robocopy 复制到新目录（保留原目录为备份）
;   - 静默安装：/DATADIR=<path> 指定自定义目录；无该参数则不改动既有指针
;
; 卸载（customUnInstall → un.SageCleanupUserData）：
;   - 交互询问（默认「否」= 保留）；静默卸载默认保留，/CLEAN_DATA 显式清理
;   - 升级流程（electron-builder 以 --updated 调起卸载器）绝不清理、不询问
;   - 删除前做路径守卫（盘符根/系统目录/用户主目录/安装目录重叠/
;     reparse point）与所有权 marker 校验；删除用 cmd rd /s /q
;     （对 junction 只删链接本身，不进入目标）
;   - 清理报告写入 %TEMP%\Sage-uninstall-report.txt
; ═════════════════════════════════════════════════════════════════════════

!define SAGE_DATA_REG_KEY "Software\Sage"
!define SAGE_DATA_REG_VALUE "UserDataDir"
!define SAGE_DATA_MARKER ".sage-userdata"

; 自定义 include 在 electron-builder 公共脚本头（模板 include 之前）展开，
; 标准库需自行引入（均有 include guard，模板后置重复 include 无副作用）。
!include MUI2.nsh   ; 含 MUI_INCLUDED 守卫；MUI_HEADER_TEXT 需在函数解析前可用
!include LogicLib.nsh
!include nsDialogs.nsh
!include FileFunc.nsh

; ── 共享路径辅助（安装器/卸载器各编一份；寄存器约定见各函数注释）──

; 输入 $0 = candidate，$1 = base；输出 $R7 = "1" 若 candidate 等于或位于
; base 之下（大小写不敏感、容忍 base 尾部分隔符）。破坏 $2/$3。
!macro SagePathEqOrUnderBody
  StrCpy $R7 "0"
  ${If} $0 == $1
    StrCpy $R7 "1"
  ${Else}
    StrCpy $2 $1
    StrCpy $3 $2 1 -1
    ${If} $3 != "\"
      StrCpy $2 "$2\"
    ${EndIf}
    StrLen $3 "$2"
    IntOp $3 $3 + 1
    StrCpy $3 "$0" $3
    ${If} $3 == "$2"
      StrCpy $R7 "1"
    ${EndIf}
  ${EndIf}
!macroend

; 输出 $R7 = "1" 当命令行带 --updated（electron-builder 更新流程调起安装器/卸载器）。
; 独立实现（FileFunc GetOptions）而非 StdUtils 的 isUpdated 条件：自定义 include
; 在公共脚本头里展开时 StdUtils 的 !addplugindir 尚未出现（CI 实证：
; "Plugin not found, cannot call StdUtils::TestParameter"）。保留 $0/$1。
!macro SageIsUpdatedParamBody
  Push $0
  Push $1
  ${GetParameters} $0
  ${GetOptions} $0 "--updated" $1
  ${If} ${Errors}
    StrCpy $R7 "0"
  ${Else}
    StrCpy $R7 "1"
  ${EndIf}
  Pop $1
  Pop $0
!macroend

; 输出 $R5 = 当前用户 Roaming AppData、$R4 = 当前用户 Local AppData、
; $R3 = ProgramData（所有用户共享目录）。
; 不用 $APPDATA/$LOCALAPPDATA：「所有用户」安装模式（SetShellVarContext all）
; 下它们会变成 C:\ProgramData —— 2026-12-23 事件：数据目录页把
; C:\ProgramData\Sage 当默认路径预填（该目录不存在），校验拿到空串后误报
; 「目录  非空且不是 Sage 数据目录」。SHGetFolderPathW(CSIDL_*|CSIDL_FLAG_CREATE,
; 0x1a/0x1c/0x23 | 0x8000) 与 shell 上下文无关，始终是当前用户的真实目录；
; 失败回退 $PROFILE 下的 AppData 布局 / ProgramData 环境变量。破坏 $0/$1。
!macro SageUserShellFoldersBody
  Push $0
  Push $1
  System::Call 'shell32::SHGetFolderPathW(p 0, i 0x801a, p 0, i 0, w .r5) i .r0'
  ${If} $0 != 0
  ${OrIf} $R5 == ""
    StrCpy $R5 "$PROFILE\AppData\Roaming"
  ${EndIf}
  System::Call 'shell32::SHGetFolderPathW(p 0, i 0x801c, p 0, i 0, w .r4) i .r0'
  ${If} $0 != 0
  ${OrIf} $R4 == ""
    StrCpy $R4 "$PROFILE\AppData\Local"
  ${EndIf}
  System::Call 'shell32::SHGetFolderPathW(p 0, i 0x8023, p 0, i 0, w .r3) i .r0'
  ${If} $0 != 0
  ${OrIf} $R3 == ""
    ReadEnvStr $R3 ProgramData
  ${EndIf}
  Pop $1
  Pop $0
!macroend

!ifdef BUILD_UNINSTALLER

; ── 卸载器：可选清理用户数据 ─────────────────────────────────────────────

Var SageUnDataDir
Var SageUnHomeDir
Var SageUnLegacyDir
Var SageUnReport
Var SageUnFailures
Var SageUnPrompt

Function un.SagePathEqOrUnder
  !insertmacro SagePathEqOrUnderBody
FunctionEnd

Function un.IsUpdatedParam
  !insertmacro SageIsUpdatedParamBody
FunctionEnd

Function un.SageUserShellFolders
  !insertmacro SageUserShellFoldersBody
FunctionEnd

; $0 = candidate，$1 = base；$R7 = "1" 表示两者相等或互相包含（对称重叠）。
Function un.SagePathOverlaps
  Push $2
  Push $3
  Call un.SagePathEqOrUnder
  ${If} $R7 != 1
    Push $0
    StrCpy $0 $1
    Pop $1
    Call un.SagePathEqOrUnder
    Push $0
    StrCpy $0 $1
    Pop $1
  ${EndIf}
  Pop $3
  Pop $2
FunctionEnd

; 删除一个候选数据目录（输入 $R0）。守卫不通过/不存在 → 记录并跳过；
; 删除用 cmd rd /s /q（对 junction 只删链接本身，不进入目标）。
; 结果追加到 $SageUnReport；失败置 $SageUnFailures=1。
Function un.SageDeleteDataDir
  Push $0
  Push $1
  Push $2
  Push $3

  ; $R5 = 当前用户 Roaming AppData，$R4 = Local（供下方 AppData 根守卫用；
  ; $APPDATA 在「所有用户」卸载上下文中是 C:\ProgramData，不能直接用）
  Call un.SageUserShellFolders

  ${If} $R0 == ""
    Goto sageUnDelDone
  ${EndIf}

  ; 规范化（kernel32 GetFullPathNameW：不要求路径已存在。NSIS 内建
  ; GetFullPathName 对不存在的路径会清空输出）
  StrCpy $1 "$R0"
  System::Call 'kernel32::GetFullPathNameW(w r1, i ${NSIS_MAX_STRLEN}, w .r0, p 0) i .r2'
  ${If} $2 == 0
  ${OrIf} $0 == ""
    StrCpy $SageUnReport "$SageUnReport$R0 : 无法解析路径，跳过$\r$\n"
    Goto sageUnDelDone
  ${EndIf}
  StrCpy $R0 "$0"

  ; 去尾部反斜杠；剥到盘符（"D:"）即命中保护规则
  ${Do}
    StrCpy $0 "$R0" 1 -1
    ${If} $0 != "\"
      ${ExitDo}
    ${EndIf}
    StrCpy $R0 "$R0" -1
    StrLen $0 "$R0"
    ${If} $0 == 0
      Goto sageUnDelSkipGuard
    ${EndIf}
    ${If} $0 == 2
      StrCpy $1 "$R0" 1 1
      ${If} $1 == ":"
        Goto sageUnDelSkipGuard
      ${EndIf}
    ${EndIf}
  ${Loop}

  ; 存在性（不存在/不是目录 → 跳过不报错）
  ${IfNot} ${FileExists} "$R0\*.*"
    StrCpy $SageUnReport "$SageUnReport$R0 : 不存在，跳过$\r$\n"
    Goto sageUnDelDone
  ${EndIf}

  ; reparse point（symlink/junction）不处理
  System::Call 'kernel32::GetFileAttributesW(w "$R0") i .r2'
  ${If} $2 == -1
    StrCpy $SageUnReport "$SageUnReport$R0 : 无法读取属性，跳过$\r$\n"
    Goto sageUnDelDone
  ${EndIf}
  IntOp $2 $2 & 1024
  ${If} $2 != 0
    StrCpy $SageUnReport "$SageUnReport$R0 : 符号链接/联接点，跳过$\r$\n"
    Goto sageUnDelDone
  ${EndIf}

  ; 与安装目录重叠（相等/包含/被包含）
  StrCpy $0 "$R0"
  StrCpy $1 "$INSTDIR"
  Call un.SagePathOverlaps
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}

  ; 用户主目录本身或祖先
  StrCpy $0 "$PROFILE"
  StrCpy $1 "$R0"
  Call un.SagePathEqOrUnder
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}

  ; 系统保护区（对称重叠）
  StrCpy $0 "$R0"
  StrCpy $1 "$WINDIR"
  Call un.SagePathOverlaps
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}
  StrCpy $0 "$R0"
  StrCpy $1 "$SYSDIR"
  Call un.SagePathOverlaps
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}
  StrCpy $0 "$R0"
  StrCpy $1 "$PROGRAMFILES"
  Call un.SagePathOverlaps
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}
  StrCpy $0 "$R0"
  StrCpy $1 "$PROGRAMFILES64"
  Call un.SagePathOverlaps
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}

  ; ProgramData（$R3，所有用户共享目录）不允许删除
  StrCpy $0 "$R0"
  StrCpy $1 "$R3"
  Call un.SagePathOverlaps
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}

  ; %APPDATA% / %LOCALAPPDATA%（当前用户；$R5/$R4 来自 SHGetFolderPathW，
  ; 与 shell 上下文无关）本身或其祖先不允许（其下子目录允许）
  StrCpy $0 "$R5"
  StrCpy $1 "$R0"
  Call un.SagePathEqOrUnder
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}
  StrCpy $0 "$R4"
  StrCpy $1 "$R0"
  Call un.SagePathEqOrUnder
  ${If} $R7 == 1
    Goto sageUnDelSkipGuard
  ${EndIf}

  ; 所有权 marker：sage.db / .sage-userdata，或 ~/.sage 形态特征
  ${If} ${FileExists} "$R0\sage.db"
    Goto sageUnDelOwned
  ${EndIf}
  ${If} ${FileExists} "$R0\${SAGE_DATA_MARKER}"
    Goto sageUnDelOwned
  ${EndIf}
  ${If} ${FileExists} "$R0\SAGE.md"
    Goto sageUnDelOwned
  ${EndIf}
  ${If} ${FileExists} "$R0\skills\*.*"
    Goto sageUnDelOwned
  ${EndIf}
  ${If} ${FileExists} "$R0\personas\*.*"
    Goto sageUnDelOwned
  ${EndIf}
  ${If} ${FileExists} "$R0\literature_sites\*.*"
    Goto sageUnDelOwned
  ${EndIf}
  ${If} ${FileExists} "$R0\workflows\*.*"
    Goto sageUnDelOwned
  ${EndIf}
  StrCpy $SageUnReport "$SageUnReport$R0 : 未通过所有权校验（无 sage.db/.sage-userdata 等标记），跳过$\r$\n"
  Goto sageUnDelDone

  sageUnDelOwned:
  nsExec::ExecToStack 'cmd /c rd /s /q "$R0"'
  Pop $1
  Pop $2
  ${If} ${FileExists} "$R0\*.*"
    StrCpy $SageUnReport "$SageUnReport$R0 : 删除不完整（可能被占用），请手动删除$\r$\n"
    StrCpy $SageUnFailures "1"
    DetailPrint "用户数据删除不完整: $R0"
  ${Else}
    StrCpy $SageUnReport "$SageUnReport$R0 : 已删除$\r$\n"
    DetailPrint "已删除用户数据: $R0"
  ${EndIf}
  Goto sageUnDelDone

  sageUnDelSkipGuard:
  StrCpy $SageUnReport "$SageUnReport$R0 : 命中保护规则，跳过$\r$\n"
  Goto sageUnDelDone

  sageUnDelDone:
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; 卸载清理主流程：/CLEAN_DATA 解析、交互询问（默认否）、逐目录删除、报告、清指针。
Function un.SageCleanupUserData
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4

  ; 升级流程（electron-builder 以 --updated 调起卸载器）：绝不清理、不询问
  Call un.IsUpdatedParam
  ${If} $R7 == 1
    Goto sageUnCleanupDone
  ${EndIf}

  StrCpy $SageUnReport "Sage 卸载 — 用户数据清理报告$\r$\n"
  StrCpy $SageUnFailures "0"

  ; 读取安装期写入的自定义数据目录指针
  ReadRegStr $4 HKCU "${SAGE_DATA_REG_KEY}" "${SAGE_DATA_REG_VALUE}"
  ; $R5 = 当前用户 Roaming AppData（$APPDATA 在「所有用户」卸载上下文中
  ; 是 C:\ProgramData，不能直接用）
  Call un.SageUserShellFolders
  ${If} $4 == ""
    StrCpy $SageUnDataDir "$R5\${PRODUCT_FILENAME}"
    StrCpy $SageUnHomeDir "$PROFILE\.sage"
    StrCpy $SageUnLegacyDir ""
  ${Else}
    StrCpy $SageUnDataDir "$4"
    StrCpy $SageUnHomeDir "$4\.sage"
    StrCpy $SageUnLegacyDir "$R5\${PRODUCT_FILENAME}"
  ${EndIf}

  ; /CLEAN_DATA（静默卸载/运维显式清理）
  ${GetParameters} $0
  ${GetOptions} $0 "/CLEAN_DATA" $1
  ${If} ${Errors}
    StrCpy $3 "0"
  ${Else}
    StrCpy $3 "1"
  ${EndIf}

  StrCpy $2 "0"
  ${If} ${Silent}
    ${If} $3 == "1"
      StrCpy $2 "1"
    ${Else}
      DetailPrint "静默卸载：保留用户数据（传入 /CLEAN_DATA 可删除）"
    ${EndIf}
  ${Else}
    StrCpy $SageUnPrompt "是否同时删除 Sage 用户数据？$\r$\n$\r$\n选择「是」将永久删除以下目录（聊天记录、设置、模型、日志、技能、人设、文献缓存等）：$\r$\n  数据目录: $SageUnDataDir$\r$\n  配置目录: $SageUnHomeDir"
    ${If} $SageUnLegacyDir != ""
      StrCpy $SageUnPrompt "$SageUnPrompt$\r$\n  旧默认目录: $SageUnLegacyDir"
    ${EndIf}
    StrCpy $SageUnPrompt "$SageUnPrompt$\r$\n$\r$\n选择「否」将保留这些数据，重新安装 Sage 后可继续使用。"
    MessageBox MB_YESNO|MB_ICONEXCLAMATION|MB_DEFBUTTON2 $SageUnPrompt /SD IDNO IDYES sageUnDoClean
    Goto sageUnCleanupSkipClean
    sageUnDoClean:
    StrCpy $2 "1"
    sageUnCleanupSkipClean:
  ${EndIf}

  ${If} $2 == "1"
    StrCpy $R0 "$SageUnDataDir"
    Call un.SageDeleteDataDir
    StrCpy $R0 "$SageUnHomeDir"
    Call un.SageDeleteDataDir
    ${If} $SageUnLegacyDir != ""
      StrCpy $R0 "$SageUnLegacyDir"
      Call un.SageDeleteDataDir
    ${EndIf}
  ${Else}
    StrCpy $SageUnReport "$SageUnReport用户数据已保留（数据目录: $SageUnDataDir）$\r$\n"
  ${EndIf}

  ; 写报告（%TEMP%\Sage-uninstall-report.txt）
  ClearErrors
  FileOpen $1 "$TEMP\Sage-uninstall-report.txt" w
  ${IfNot} ${Errors}
    FileWrite $1 "$SageUnReport"
    FileClose $1
    DetailPrint "用户数据清理报告: $TEMP\Sage-uninstall-report.txt"
  ${EndIf}

  ${If} $SageUnFailures == "1"
    ${IfNot} ${Silent}
      MessageBox MB_OK|MB_ICONEXCLAMATION "部分用户数据未能删除，请查看 $TEMP\Sage-uninstall-report.txt 并手动清理。"
    ${EndIf}
  ${EndIf}

  ; 删除注册表指针（无论保留或清理）
  DeleteRegValue HKCU "${SAGE_DATA_REG_KEY}" "${SAGE_DATA_REG_VALUE}"
  DeleteRegKey HKCU "${SAGE_DATA_REG_KEY}"

  sageUnCleanupDone:
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

!else

; ── 安装器：可选用户数据位置 ─────────────────────────────────────────────

Var SageDataDirChosen      ; "" = 默认/未选择；否则自定义绝对路径
Var SageDataDirExplicit    ; "1" = 页面或 /DATADIR= 显式给出选择
Var SageDataDirDefault     ; 默认用户数据目录（<当前用户 Roaming AppData>\${PRODUCT_FILENAME}）
Var SageDataDirDlgText
Var SageDataDirDlgBrowse

Function SagePathEqOrUnder
  !insertmacro SagePathEqOrUnderBody
FunctionEnd

Function IsUpdatedParam
  !insertmacro SageIsUpdatedParamBody
FunctionEnd

Function SageUserShellFolders
  !insertmacro SageUserShellFoldersBody
FunctionEnd

; $0 = candidate，$1 = base；$R7 = "1" 表示两者相等或互相包含（对称重叠）。
Function SagePathOverlaps
  Push $2
  Push $3
  Call SagePathEqOrUnder
  ${If} $R7 != 1
    Push $0
    StrCpy $0 $1
    Pop $1
    Call SagePathEqOrUnder
    Push $0
    StrCpy $0 $1
    Pop $1
  ${EndIf}
  Pop $3
  Pop $2
FunctionEnd

; 校验候选数据目录。
; 输入 $R0 = 原始候选路径
; 输出 $R1 = 错误消息（"" 表示通过），$R0 = 规范化后的绝对路径，
;      $R2 = "1" 表示与默认用户数据目录等价（调用方按“默认”处理）
; 破坏 $0-$3、$R3-$R5、$R7。
Function SageValidateDataDir
  Push $0
  Push $1
  Push $2
  Push $3

  StrCpy $R1 ""
  StrCpy $R2 "0"

  ; $R5 = 当前用户 Roaming AppData，$R4 = Local（下方 AppData 根守卫用；
  ; $APPDATA 在「所有用户」安装模式下是 C:\ProgramData，不能直接用）
  Call SageUserShellFolders

  ; 去首尾双引号（浏览对话框/命令行可能带引号）
  StrCpy $0 "$R0" 1
  ${If} $0 == '"'
    StrCpy $R0 "$R0" -1 1
  ${EndIf}
  StrCpy $0 "$R0" 1 -1
  ${If} $0 == '"'
    StrCpy $R0 "$R0" -1
  ${EndIf}
  ${If} $R0 == ""
    StrCpy $R1 "用户数据目录不能为空。"
    Goto sageVdDone
  ${EndIf}

  ; 规范化为绝对路径。NSIS 内建 GetFullPathName 要求路径已存在（exec.c 的
  ; EW_GETFULLPATHNAME 会 file_exists() 检查，失败即清空输出 + 置错误标志），
  ; 会把尚不存在的新目录变成空串 —— 2026-12-23 事件：空串绕过全部守卫，
  ; 非空检查又把 "$R0\*.*" 当成 `\*.*`（当前盘根目录）来扫，误报
  ; 「目录  非空且不是 Sage 数据目录」。改用 kernel32::GetFullPathNameW
  ; （不要求存在，语义与原意一致：允许用户新建目录）。
  StrCpy $1 "$R0"
  System::Call 'kernel32::GetFullPathNameW(w r1, i ${NSIS_MAX_STRLEN}, w .r0, p 0) i .r2'
  ${If} $2 == 0
  ${OrIf} $0 == ""
    StrCpy $R1 "无法解析目录路径：$R0"
    Goto sageVdDone
  ${EndIf}
  StrCpy $R0 "$0"

  ; 盘符根（D:\ 或 D:）拒绝
  StrLen $0 "$R0"
  ${If} $0 == 2
  ${OrIf} $0 == 3
    StrCpy $2 "$R0" 1 1
    ${If} $2 == ":"
      StrCpy $R1 "不能直接使用磁盘根目录，请选择子目录（例如 D:\SageData）。"
      Goto sageVdDone
    ${EndIf}
  ${EndIf}

  ; 去尾部反斜杠
  ${Do}
    StrCpy $0 "$R0" 1 -1
    ${If} $0 != "\"
      ${ExitDo}
    ${EndIf}
    StrCpy $R0 "$R0" -1
    StrLen $0 "$R0"
    ${If} $0 == 2
      StrCpy $1 "$R0" 1 1
      ${If} $1 == ":"
        StrCpy $R1 "不能直接使用磁盘根目录，请选择子目录（例如 D:\SageData）。"
        Goto sageVdDone
      ${EndIf}
    ${EndIf}
    ${If} $R0 == ""
      StrCpy $R1 "用户数据目录不能为空。"
      Goto sageVdDone
    ${EndIf}
  ${Loop}

  ; 与默认目录相同 → 按默认处理
  ${If} $R0 == "$SageDataDirDefault"
    StrCpy $R2 "1"
    Goto sageVdDone
  ${EndIf}

  ; 用户主目录：不能等于 $PROFILE 或为其祖先（其下子目录允许）
  StrCpy $0 "$PROFILE"
  StrCpy $1 "$R0"
  Call SagePathEqOrUnder
  ${If} $R7 == 1
    StrCpy $R1 "不能选择用户主目录本身或其上级目录，请选择其他位置（例如 D:\SageData）。"
    Goto sageVdDone
  ${EndIf}

  ; 默认用户数据目录：不能相等/包含/被包含（相等已在上面按默认处理）
  StrCpy $0 "$R0"
  StrCpy $1 "$SageDataDirDefault"
  Call SagePathOverlaps
  ${If} $R7 == 1
    StrCpy $R1 "不能选择默认数据目录的上级或内部目录。"
    Goto sageVdDone
  ${EndIf}

  ; 安装目录重叠（保守：同时检查 $INSTDIR 与 $INSTDIR\${APP_FILENAME}）
  StrCpy $0 "$R0"
  StrCpy $1 "$INSTDIR"
  Call SagePathOverlaps
  ${If} $R7 == 1
    StrCpy $R1 "用户数据目录不能与安装目录重叠（安装目录：$INSTDIR）。"
    Goto sageVdDone
  ${EndIf}
  StrCpy $0 "$R0"
  StrCpy $1 "$INSTDIR\${APP_FILENAME}"
  Call SagePathOverlaps
  ${If} $R7 == 1
    StrCpy $R1 "用户数据目录不能与安装目录重叠（安装目录：$INSTDIR）。"
    Goto sageVdDone
  ${EndIf}

  ; 系统保护区（等于/在其内/其祖先）
  StrCpy $0 "$R0"
  StrCpy $1 "$WINDIR"
  Call SagePathOverlaps
  ${If} $R7 == 1
    Goto sageVdErrProtected
  ${EndIf}
  StrCpy $0 "$R0"
  StrCpy $1 "$SYSDIR"
  Call SagePathOverlaps
  ${If} $R7 == 1
    Goto sageVdErrProtected
  ${EndIf}
  StrCpy $0 "$R0"
  StrCpy $1 "$PROGRAMFILES"
  Call SagePathOverlaps
  ${If} $R7 == 1
    Goto sageVdErrProtected
  ${EndIf}
  StrCpy $0 "$R0"
  StrCpy $1 "$PROGRAMFILES64"
  Call SagePathOverlaps
  ${If} $R7 == 1
    Goto sageVdErrProtected
  ${EndIf}

  ; ProgramData（$R3，所有用户共享目录，普通用户不可写）子树不允许
  StrCpy $0 "$R0"
  StrCpy $1 "$R3"
  Call SagePathOverlaps
  ${If} $R7 == 1
    Goto sageVdErrProtected
  ${EndIf}

  ; %APPDATA% / %LOCALAPPDATA%（当前用户；$R5/$R4 来自 SHGetFolderPathW，
  ; 与 shell 上下文无关）本身及其祖先不允许（其下子目录允许）
  StrCpy $0 "$R5"
  StrCpy $1 "$R0"
  Call SagePathEqOrUnder
  ${If} $R7 == 1
    Goto sageVdErrProtected
  ${EndIf}
  StrCpy $0 "$R4"
  StrCpy $1 "$R0"
  Call SagePathEqOrUnder
  ${If} $R7 == 1
    Goto sageVdErrProtected
  ${EndIf}

  ; 目标目录非空时必须像 Sage 数据目录（sage.db 或 marker）
  ${If} ${FileExists} "$R0\*.*"
  ${AndIfNot} ${FileExists} "$R0\sage.db"
  ${AndIfNot} ${FileExists} "$R0\${SAGE_DATA_MARKER}"
    FindFirst $0 $2 "$R0\*.*"
    StrCpy $3 "0"
    ${Do}
      ${If} $2 == ""
        ${ExitDo}
      ${EndIf}
      ${If} $2 != "."
      ${AndIf} $2 != ".."
        StrCpy $3 "1"
        ${ExitDo}
      ${EndIf}
      FindNext $0 $2
    ${Loop}
    FindClose $0
    ${If} $3 == "1"
      StrCpy $R1 "目录 $R0 非空且不是 Sage 数据目录；请选择空目录或已有的 Sage 数据目录。"
      Goto sageVdDone
    ${EndIf}
  ${EndIf}

  ; 尝试创建目录（验证路径合法且可写）
  ClearErrors
  CreateDirectory "$R0"
  ${If} ${Errors}
    StrCpy $R1 "无法创建目录 $R0，请检查路径是否合法、磁盘是否可写。"
    Goto sageVdDone
  ${EndIf}
  Goto sageVdDone

  sageVdErrProtected:
  StrCpy $R1 "不能选择系统目录（Windows/System32/Program Files/ProgramData/AppData 根）或其上级目录。"

  sageVdDone:
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; 写所有权 marker（与 electron/bootstrapUserData.ts 一致）。输入 $R0 = 目录。
Function SageWriteMarker
  Push $0
  ClearErrors
  FileOpen $0 "$R0\${SAGE_DATA_MARKER}" w
  ${IfNot} ${Errors}
    FileWrite $0 "sage-user-data$\r$\n"
    FileClose $0
  ${EndIf}
  Pop $0
FunctionEnd

; 已有默认位置数据时复制到新目录（robocopy 复制不移动，原目录保留为备份）。
; 输入 $SageDataDirChosen；输出 $R6 = "0" 成功 / "1" 失败。
Function SageMigrateUserData
  Push $0
  Push $1
  Push $3
  StrCpy $R6 "0"

  ; $R5 = 当前用户 Roaming AppData（默认位置数据源；「所有用户」安装模式下
  ; $APPDATA 是 C:\ProgramData，不能直接用）
  Call SageUserShellFolders

  ${If} ${FileExists} "$R5\${PRODUCT_FILENAME}\sage.db"
  ${AndIfNot} ${FileExists} "$SageDataDirChosen\sage.db"
    DetailPrint "正在复制现有用户数据到 $SageDataDirChosen（请勿关闭安装程序）..."
    nsExec::ExecToStack 'robocopy "$R5\${PRODUCT_FILENAME}" "$SageDataDirChosen" /E /NFL /NDL /NJH /NJS /NP /R:2 /W:1'
    Pop $0
    Pop $1
    ${If} $0 >= 8
      DetailPrint "复制用户数据失败（robocopy exit $0）。"
      StrCpy $R6 "1"
      Goto sageMigrateDone
    ${EndIf}
    DetailPrint "用户数据已复制到 $SageDataDirChosen（原目录保留为备份，可手动删除）。"
  ${EndIf}

  ${If} ${FileExists} "$PROFILE\.sage\*.*"
  ${AndIfNot} ${FileExists} "$SageDataDirChosen\.sage\*.*"
    DetailPrint "正在复制用户配置（.sage）到 $SageDataDirChosen\.sage ..."
    nsExec::ExecToStack 'robocopy "$PROFILE\.sage" "$SageDataDirChosen\.sage" /E /NFL /NDL /NJH /NJS /NP /R:2 /W:1'
    Pop $0
    Pop $1
    ${If} $0 >= 8
      DetailPrint "复制用户配置（.sage）失败（robocopy exit $0）。"
      StrCpy $R6 "1"
      Goto sageMigrateDone
    ${EndIf}
  ${EndIf}

  sageMigrateDone:
  Pop $3
  Pop $1
  Pop $0
FunctionEnd

Function SageDataDirBrowseClick
  ${NSD_GetText} $SageDataDirDlgText $0
  nsDialogs::SelectFolderDialog "选择 Sage 用户数据目录" "$0"
  Pop $1
  ${If} $1 != "error"
  ${AndIf} $1 != ""
    ${NSD_SetText} $SageDataDirDlgText "$1"
  ${EndIf}
FunctionEnd

Function SageDataDirPageShow
  Call IsUpdatedParam
  ${If} $R7 == 1
    Abort
  ${EndIf}

  ; 默认数据目录 = 当前用户 Roaming AppData\Sage（SHGetFolderPathW，与
  ; 「所有用户」安装模式的 SetShellVarContext 无关；应用侧 Electron
  ; userData 永远按当前用户的 %APPDATA%\Sage 解析）
  Call SageUserShellFolders
  StrCpy $SageDataDirDefault "$R5\${PRODUCT_FILENAME}"

  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}

  !insertmacro MUI_HEADER_TEXT "用户数据位置" "选择 Sage 用户数据的存放位置。"

  ${NSD_CreateLabel} 0 0 100% 44u "Sage 的用户数据（聊天数据库、设置、模型、日志，以及技能、人设与全局规则）默认保存在：$\r$\n$SageDataDirDefault$\r$\n$\r$\n如需更改，请在下方输入或选择新的目录；保持默认即使用默认位置。"
  Pop $0

  ${NSD_CreateText} 0 48u 78% 12u ""
  Pop $SageDataDirDlgText

  ${NSD_CreateButton} 80% 48u 20% 12u "浏览..."
  Pop $SageDataDirDlgBrowse
  GetFunctionAddress $0 SageDataDirBrowseClick
  nsDialogs::OnClick $SageDataDirDlgBrowse $0

  ReadRegStr $1 HKCU "${SAGE_DATA_REG_KEY}" "${SAGE_DATA_REG_VALUE}"
  ${If} $1 == ""
    ${NSD_SetText} $SageDataDirDlgText "$SageDataDirDefault"
  ${Else}
    ${NSD_SetText} $SageDataDirDlgText "$1"
  ${EndIf}

  nsDialogs::Show
FunctionEnd

Function SageDataDirPageLeave
  StrCpy $SageDataDirChosen ""
  StrCpy $SageDataDirExplicit "1"

  ${NSD_GetText} $SageDataDirDlgText $R0
  ${If} $R0 == ""
    Goto sageDdLeaveDone
  ${EndIf}

  Call SageValidateDataDir
  ${If} $R1 != ""
    MessageBox MB_OK|MB_ICONEXCLAMATION "$R1"
    Abort
  ${EndIf}
  ${If} $R2 == "1"
    StrCpy $SageDataDirChosen ""
  ${Else}
    StrCpy $SageDataDirChosen "$R0"
  ${EndIf}

  sageDdLeaveDone:
FunctionEnd

; 安装目录页之后插入「用户数据位置」页（升级跳过由 PageShow 内 isUpdated 处理）
!macro customPageAfterChangeDir
  Page custom SageDataDirPageShow SageDataDirPageLeave
!macroend

; 在 customInstall 中执行：/DATADIR= 解析、迁移、marker、注册表指针。
!macro SageApplyUserDataDirSelection
  ; /DATADIR=<path>（静默安装/运维参数）优先于页面选择
  ${If} $SageDataDirExplicit != "1"
    ${GetParameters} $0
    ${GetOptions} $0 "/DATADIR=" $1
    ${IfNot} ${Errors}
      StrCpy $SageDataDirExplicit "1"
      StrCpy $SageDataDirChosen ""
      StrCpy $R0 "$1"
      Call SageUserShellFolders
      StrCpy $SageDataDirDefault "$R5\${PRODUCT_FILENAME}"
      Call SageValidateDataDir
      ${If} $R1 != ""
        ${IfNot} ${Silent}
          MessageBox MB_OK|MB_ICONSTOP "用户数据目录无效：$R1"
        ${EndIf}
        DetailPrint "用户数据目录无效：$R1"
        SetErrorLevel 1
        Abort
      ${EndIf}
      ${If} $R2 != "1"
        StrCpy $SageDataDirChosen "$R0"
      ${EndIf}
    ${EndIf}
  ${EndIf}

  ${If} $SageDataDirExplicit != "1"
    DetailPrint "用户数据目录：保持默认/既有设置"
  ${ElseIf} $SageDataDirChosen == ""
    DeleteRegValue HKCU "${SAGE_DATA_REG_KEY}" "${SAGE_DATA_REG_VALUE}"
    DetailPrint "用户数据目录：默认 ($SageDataDirDefault)"
  ${Else}
    DetailPrint "用户数据目录：$SageDataDirChosen"
    Call SageMigrateUserData
    ${If} $R6 != "0"
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONEXCLAMATION "迁移用户数据到 $SageDataDirChosen 失败，本次安装不修改用户数据位置（现有数据不受影响）。$\r$\n可在卸载或手动移动数据后重试，或直接使用默认位置。"
      ${EndIf}
      DetailPrint "用户数据迁移失败，保持原有用户数据位置设置不变。"
    ${Else}
      CreateDirectory "$SageDataDirChosen"
      StrCpy $R0 "$SageDataDirChosen"
      Call SageWriteMarker
      WriteRegStr HKCU "${SAGE_DATA_REG_KEY}" "${SAGE_DATA_REG_VALUE}" "$SageDataDirChosen"
    ${EndIf}
  ${EndIf}
!macroend

!endif

!macro customCheckAppRunning
  ; Defines a helper string: tasklist filtered to Sage.exe, piped through
  ; findstr so the exit code is 0 only when such a process exists.
  !define SAGE_TASKLIST_CHECK 'cmd /c tasklist /FI "IMAGENAME eq Sage.exe" /NH | findstr /I /C:"Sage.exe"'

  nsExec::ExecToStack '${SAGE_TASKLIST_CHECK}'
  Pop $R0

  ${If} $R0 == 0
    DetailPrint "正在关闭 Sage，请稍候…"
    DetailPrint "Closing Sage gracefully..."

    ; No /F: taskkill posts WM_CLOSE to GUI processes, letting Electron run
    ; its before-quit cleanup. /T still covers the Python backend child tree.
    nsExec::ExecToLog 'taskkill /IM "Sage.exe" /T'
    Pop $R0

    StrCpy $R2 0
    ${While} $R2 < 10
      Sleep 500
      nsExec::ExecToStack '${SAGE_TASKLIST_CHECK}'
      Pop $R0
      ${If} $R0 != 0
        StrCpy $R2 10
      ${Else}
        IntOp $R2 $R2 + 1
      ${EndIf}
    ${EndWhile}

    ${If} $R0 == 0
      DetailPrint "Sage 未能自行退出，正在强制关闭…"
      DetailPrint "Sage did not exit on its own, force-closing..."
      nsExec::ExecToLog 'taskkill /F /IM "Sage.exe" /T'
      Pop $R0
      Sleep 500
    ${EndIf}
  ${EndIf}

  ; Orphaned backend sweep: also runs when Sage.exe was already gone (e.g. the
  ; user closed the window but a crashed/left-over backend still holds locks
  ; inside $INSTDIR). Skipped on fresh installs (no bundled runtime yet).
  ${If} $R0 == 0
  ${OrIf} ${FileExists} "$INSTDIR\resources\python\python.exe"
    ${If} ${FileExists} "$SYSDIR\wbem\wmic.exe"
      DetailPrint "正在清理残留的 Sage 后端进程…"
      DetailPrint "Terminating leftover Sage backend processes..."
      nsExec::ExecToLog "$\"$SYSDIR\wbem\wmic.exe$\" process where $\"name='python.exe' and commandline like '%-m backend.main%'$\" call terminate"
      Pop $R0
    ${EndIf}
  ${EndIf}

  ; Last resort for interactive installs. Silent installs skip the dialog:
  ; there is nobody to click it, and the file copy will surface a real error.
  nsExec::ExecToStack '${SAGE_TASKLIST_CHECK}'
  Pop $R0
  ${If} $R0 == 0
    ${IfNot} ${Silent}
      ${While} $R0 == 0
        MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(appCannotBeClosed)" /SD IDCANCEL IDRETRY sage_retry_force
        SetErrorLevel 2
        Quit
        sage_retry_force:
        nsExec::ExecToLog 'taskkill /F /IM "Sage.exe" /T'
        Pop $R0
        Sleep 1000
        nsExec::ExecToStack '${SAGE_TASKLIST_CHECK}'
        Pop $R0
      ${EndWhile}
    ${EndIf}
  ${EndIf}

  !ifndef BUILD_UNINSTALLER
    ; Rollback staging: the running app writes .prepare-rollback.bat to the
    ; install's parent before handing off to the installer. It moves the
    ; current install to .prev so the NEW files land in a clean directory and
    ; the OLD files stay available for rollback(). Missing on fresh installs.
    StrCpy $R1 "$INSTDIR\..\.prepare-rollback.bat"
    IfFileExists "$R1" 0 sage_rollback_staging_done
    DetailPrint "Running rollback staging script: $R1"
    nsExec::ExecToLog 'cmd /c "$R1"'
    Pop $R0
    ${If} $R0 != 0
      DetailPrint "Rollback staging script exited with code $R0 (continuing install)."
    ${EndIf}
    sage_rollback_staging_done:
  !endif

  !undef SAGE_TASKLIST_CHECK
!macroend

!macro customInstall
  ; 用户数据目录：页面选择或 /DATADIR= 显式指定时落盘（迁移 + marker + 注册表指针）
  !insertmacro SageApplyUserDataDirSelection

  DetailPrint "Installing Microsoft Visual C++ 2015-2022 Redistributable (x64)..."
  File "/oname=$PLUGINSDIR\vc_redist.x64.exe" "${BUILD_RESOURCES_DIR}\vc_redist.x64.exe"
  ExecWait '"$PLUGINSDIR\vc_redist.x64.exe" /install /quiet /norestart' $0
  ${If} $0 == 0
    DetailPrint "VC++ Redistributable installed successfully."
  ${ElseIf} $0 == 1638
    DetailPrint "VC++ Redistributable already installed (or newer version present)."
  ${Else}
    DetailPrint "VC++ Redistributable installer exited with code $0 (non-fatal, continuing)."
  ${EndIf}

  ; 2026-11-08: 内网救援工具入口 —— 开始菜单「Sage 修复工具」。
  ; 指向 SageDoctor.cmd（extraFiles 已复制到安装根目录），不依赖 Electron，
  ; 前端闪退时用户仍可双击进入配置/体检/修复。
  DetailPrint "Creating Sage Repair Tool shortcut..."
  CreateShortCut "$SMPROGRAMS\Sage 修复工具.lnk" "$INSTDIR\SageDoctor.cmd" "" "$INSTDIR\Sage.exe" 0 SW_SHOWNORMAL

  ; 2026-11-22: 网页模式入口 —— 开始菜单「Sage 网页模式」。
  ; 指向 SageWeb.cmd（extraFiles 已复制到安装根目录）。Electron 桌面端被
  ; 安全软件拦截时，用户可改用浏览器打开 Sage；不依赖 Electron/Chromium。
  DetailPrint "Creating Sage Web Mode shortcut..."
  CreateShortCut "$SMPROGRAMS\Sage 网页模式.lnk" "$INSTDIR\SageWeb.cmd" "" "$INSTDIR\Sage.exe" 0 SW_SHOWNORMAL

  ; 2026-12-12: 终端模式入口 —— 开始菜单「Sage 终端模式」。
  ; 指向 SageCLI.cmd（extraFiles 已复制到安装根目录）。Electron 与浏览器都
  ; 不可用时，用户仍可在终端使用聊天/会话/审批/技能/任务等核心能力。
  DetailPrint "Creating Sage Console shortcut..."
  CreateShortCut "$SMPROGRAMS\Sage 终端模式.lnk" "$INSTDIR\SageCLI.cmd" "" "$INSTDIR\Sage.exe" 0 SW_SHOWNORMAL
!macroend

!macro customUnInstall
  ; 清理救援工具 / 网页模式快捷方式（electron-builder 默认只清理自己创建的 Sage 快捷方式）
  Delete "$SMPROGRAMS\Sage 修复工具.lnk"
  Delete "$SMPROGRAMS\Sage 网页模式.lnk"
  Delete "$SMPROGRAMS\Sage 终端模式.lnk"


  ; 可选清理用户数据（交互询问，默认保留；静默 /CLEAN_DATA；升级绝不清理）
  Call un.SageCleanupUserData
!macroend
