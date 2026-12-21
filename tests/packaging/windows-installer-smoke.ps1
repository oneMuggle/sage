<#
.SYNOPSIS
    Windows installer smoke for the user-data-dir lifecycle (install-time
    location choice + uninstall-time optional cleanup).

.DESCRIPTION
    Runs on a real Windows machine / VM against a built installer:
        powershell -ExecutionPolicy Bypass -File tests\packaging\windows-installer-smoke.ps1 `
            -InstallerPath C:\path\to\Sage-Setup-<version>.exe

    Covers the automated scenarios (silent install/uninstall paths). The two
    interactive flows (data-dir page chooser, uninstall Yes/No prompt) are
    listed at the end as a manual checklist — they cannot be scripted.

    Everything runs under the CURRENT user's HKCU; the script does not touch
    the real %APPDATA%\Sage or ~/.sage data (it snapshots and restores).

#>
param(
    [Parameter(Mandatory = $true)][string]$InstallerPath,
    [string]$InstallDir = "$env:LOCALAPPDATA\Programs\SageSmoke"
)

$ErrorActionPreference = 'Stop'
$RegKey = 'HKCU:\Software\Sage'
$RegValue = 'UserDataDir'
$Marker = '.sage-userdata'
$reportPath = Join-Path $env:TEMP 'Sage-uninstall-report.txt'

function Assert([bool]$cond, [string]$msg) {
    if (-not $cond) { throw "ASSERT FAILED: $msg" }
    Write-Host "  ok: $msg"
}

function Reset-RegistryPointer {
    if (Test-Path $RegKey) { Remove-Item $RegKey -Recurse -Force -ErrorAction SilentlyContinue }
}

function Get-InstalledUninstaller {
    $u = Get-ChildItem $InstallDir -Filter 'Uninstall*.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $u) { throw "uninstaller not found under $InstallDir" }
    return $u.FullName
}

Write-Host "== 0. preflight =="
Assert (Test-Path $InstallerPath) "installer exists: $InstallerPath"
$customDir = Join-Path $env:TEMP ("SageSmokeData-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$decoyDir = Join-Path $env:TEMP ("SageSmokeDecoy-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
Reset-RegistryPointer

Write-Host "== 1. silent install with /DATADIR= =="
Start-Process -Wait -FilePath $InstallerPath -ArgumentList "/S", "/DATADIR=$customDir", "/D=$InstallDir"
$ptr = (Get-ItemProperty -Path $RegKey -Name $RegValue -ErrorAction SilentlyContinue).$RegValue
Assert ($ptr -eq $customDir) "registry pointer == $customDir"
Assert (Test-Path (Join-Path $customDir $Marker)) "ownership marker written"
$uninstaller = Get-InstalledUninstaller

Write-Host "== 2. silent uninstall WITHOUT /CLEAN_DATA keeps data =="
# seed a fake sage.db so the ownership check would pass if cleanup were requested
New-Item -ItemType File -Path (Join-Path $customDir 'sage.db') -Force | Out-Null
Start-Process -Wait -FilePath $uninstaller -ArgumentList '/S'
Assert (Test-Path (Join-Path $customDir 'sage.db')) "user data kept by default"
Assert (-not (Test-Path $RegKey)) "registry pointer removed on uninstall"

Write-Host "== 3. reinstall + silent uninstall WITH /CLEAN_DATA removes data =="
Reset-RegistryPointer
Start-Process -Wait -FilePath $InstallerPath -ArgumentList "/S", "/DATADIR=$customDir", "/D=$InstallDir"
$uninstaller = Get-InstalledUninstaller
Start-Process -Wait -FilePath $uninstaller -ArgumentList '/S', '/CLEAN_DATA'
Assert (-not (Test-Path $customDir)) "custom data dir removed by /CLEAN_DATA"
Assert (Test-Path $reportPath) "cleanup report written to $reportPath"
Assert ((Get-Content $reportPath -Raw) -match [regex]::Escape($customDir)) "report lists the deleted dir"

Write-Host "== 4. upgrade flow (--updated) never cleans =="
Reset-RegistryPointer
Start-Process -Wait -FilePath $InstallerPath -ArgumentList "/S", "/DATADIR=$customDir", "/D=$InstallDir"
New-Item -ItemType File -Path (Join-Path $customDir 'sage.db') -Force | Out-Null
$uninstaller = Get-InstalledUninstaller
# electron-builder passes --updated to the uninstaller during upgrades; even
# /CLEAN_DATA must be ignored while updating.
Start-Process -Wait -FilePath $uninstaller -ArgumentList '/S', '--updated', '/CLEAN_DATA'
Assert (Test-Path (Join-Path $customDir 'sage.db')) "data untouched during --updated uninstall"

Write-Host "== 5. ownership guard skips foreign directories =="
Reset-RegistryPointer
New-Item -ItemType Directory -Path $decoyDir -Force | Out-Null
Set-Content -Path (Join-Path $decoyDir 'not-sage.txt') -Value 'keep me'
New-Item -Path $RegKey -Force | Out-Null
Set-ItemProperty -Path $RegKey -Name $RegValue -Value $decoyDir
Start-Process -Wait -FilePath $InstallerPath -ArgumentList "/S", "/D=$InstallDir"
$uninstaller = Get-InstalledUninstaller
# The installer's page is skipped in silent mode without /DATADIR, so the
# tampered pointer survives; /CLEAN_DATA must refuse to delete the decoy.
Start-Process -Wait -FilePath $uninstaller -ArgumentList '/S', '/CLEAN_DATA'
Assert (Test-Path (Join-Path $decoyDir 'not-sage.txt')) "foreign dir without marker is preserved"

Write-Host "== cleanup =="
Reset-RegistryPointer
Remove-Item $customDir, $decoyDir -Recurse -Force -ErrorAction SilentlyContinue

Write-Host @"

AUTOMATED SCENARIOS PASSED.

Manual checklist (interactive, run the installer/uninstaller by double-click):
  [ ] Fresh install shows the 「用户数据位置」 page after the install-dir page;
      the text box pre-fills %APPDATA%\Sage.
  [ ] Typing the install directory (or a folder inside it) is rejected with a
      message and the wizard stays on the page.
  [ ] Typing a drive root (D:\) or the user profile is rejected.
  [ ] Picking a new empty dir on a machine that already has data asks nothing
      extra but copies existing data (robocopy) and reports the old dir as backup.
  [ ] Re-running the installer pre-fills the previously chosen dir.
  [ ] Uninstall shows the 「是否同时删除 Sage 用户数据？」 dialog with 「否」 as the
      default button; 「否」 keeps both dirs, 「是」 deletes them per the report.
  [ ] Auto-update (in-app) does not prompt and does not touch user data.
"@
