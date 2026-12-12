@echo off
rem Sage Console 源码环境启动器（Windows 开发用）。
rem 要求已激活 sage-backend conda 环境（或 PATH 中的 python 可用）。
setlocal
pushd "%~dp0.."

if exist .env.local (
  for /f "usebackq tokens=1,* delims==" %%A in (".env.local") do set "%%A=%%B"
)

python -m backend.cli.console %*
set "CONSOLE_EXIT=%ERRORLEVEL%"
popd
exit /b %CONSOLE_EXIT%
