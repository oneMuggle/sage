@echo off
rem Sage 终端模式启动器（由 electron-builder extraFiles 放入安装目录）
rem 不依赖 Electron / Chromium；使用 bundled Python 运行 backend.cli.console。
setlocal

set "ROOT=%~dp0"
set "SAGE_IS_PACKAGED=1"

rem 自定义用户数据目录（安装向导可选）记录在 HKCU\Software\Sage\UserDataDir；
rem 指针存在时 SAGE_HOME=<dir>\.sage，让后端 ~/.sage 状态跟随同一目录。
set "SAGE_POINTER_DIR="
if not defined SAGE_USER_DATA_DIR for /f "tokens=2,*" %%a in ('reg query "HKCU\Software\Sage" /v UserDataDir 2^>nul ^| findstr /i "UserDataDir"') do set "SAGE_POINTER_DIR=%%b"
if defined SAGE_POINTER_DIR set "SAGE_USER_DATA_DIR=%SAGE_POINTER_DIR%"
if not defined SAGE_USER_DATA_DIR set "SAGE_USER_DATA_DIR=%APPDATA%\Sage"
if defined SAGE_POINTER_DIR if not defined SAGE_HOME set "SAGE_HOME=%SAGE_POINTER_DIR%\.sage"
if not defined SAGE_DB_PATH set "SAGE_DB_PATH=%SAGE_USER_DATA_DIR%\sage.db"
set "PYTHONPATH=%ROOT%resources\backend;%ROOT%resources\sage-core"

if not exist "%ROOT%resources\python\python.exe" (
  rem Dev fallback: use python from PATH when the bundled runtime is absent.
  where python >nul 2>nul
  if errorlevel 1 (
    echo.
    echo [ERROR] Bundled Python runtime not found:
    echo   %ROOT%resources\python\python.exe
    echo.
    echo The installation may be incomplete. Please reinstall Sage.
    pause
    exit /b 2
  )
  set "SAGE_IS_PACKAGED="
  pushd "%ROOT%.."
  python -m backend.cli.console %*
  set "CONSOLE_EXIT=%ERRORLEVEL%"
  popd
  if not "%CONSOLE_EXIT%"=="0" pause
  exit /b %CONSOLE_EXIT%
)

"%ROOT%resources\python\python.exe" -m backend.cli.console %*
set "CONSOLE_EXIT=%ERRORLEVEL%"

if not "%CONSOLE_EXIT%"=="0" (
  echo.
  echo Console exit code: %CONSOLE_EXIT%
  echo Diagnostics directory: %SAGE_USER_DATA_DIR%\diagnostics\
  pause
)
exit /b %CONSOLE_EXIT%
