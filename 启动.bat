@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
title ADOFAI Studio
set "ROOT=%~dp0"
cd /d "%ROOT%"

if /i "%~1"=="--help" goto :help

rem ---- 1) 在 bat 所在目录里找可执行文件（自包含优先，开发版兜底）----
set "EXE="
set "MODE="
if exist "%ROOT%ADOFAI-Studio.exe"         (set "EXE=%ROOT%ADOFAI-Studio.exe"       & set "MODE=自包含"   & goto :found)
if exist "%ROOT%AdofaiStudio.exe"          (set "EXE=%ROOT%AdofaiStudio.exe"        & set "MODE=自包含"   & goto :found)
if exist "%ROOT%out\Release\net10.0-windows\win-x64\publish\AdofaiStudio.exe" (
    set "EXE=%ROOT%out\Release\net10.0-windows\win-x64\publish\AdofaiStudio.exe" & set "MODE=自包含" & goto :found
)
if exist "%ROOT%out\Debug\net10.0-windows\AdofaiStudio.dll" (
    set "EXE=%ROOT%out\Debug\net10.0-windows\AdofaiStudio.dll" & set "MODE=开发版" & goto :found
)

echo.
echo [错误] 在当前目录找不到 Studio 可执行文件。
echo         自包含包应含 ADOFAI-Studio.exe（与本 bat 同目录）。
echo         开发版需 out\Debug\net10.0-windows\AdofaiStudio.dll。
echo.
pause
exit /b 1

:found
rem ---- 2) 开发版需要 .NET 10 SDK ----
if "%MODE%"=="开发版" (
    set "DOTNET_HOST="
    where dotnet >nul 2>&1 && set "DOTNET_HOST=dotnet"
    if not defined DOTNET_HOST if defined DOTNET_ROOT if exist "%DOTNET_ROOT%\dotnet.exe" (
        set "DOTNET_HOST=%DOTNET_ROOT%\dotnet.exe"
    )
    if not defined DOTNET_HOST (
        echo.
        echo [错误] 开发版需要 .NET 10 SDK。请安装 SDK，或把它加到 PATH，
        echo        也可以设环境变量 DOTNET_ROOT 指向 SDK 目录。
        echo.
        pause
        exit /b 2
    )
)

echo [启动] %MODE%  %EXE%
echo.
if "%MODE%"=="开发版" (
    "%DOTNET_HOST%" "%EXE%"
) else (
    "%EXE%"
)

echo.
echo 程序已退出，返回码 = %ERRORLEVEL%
echo 日志：%ROOT%logs\app.log
echo.
pause
exit /b 0

:help
echo.
echo ADOFAI Studio 启动器
echo.
echo   双击本文件即可启动 —— 从 bat 所在目录找 exe，不依赖固定盘符。
echo   环境变量（可选）：
echo     ADOFAI_SHELL_URL       覆盖页面地址
echo     ADOFAI_SHELL_CDP=9222  开壳内调试口（tools\shellcdp.mjs 用）
echo     ADOFAI_SHELL_CHROME=frameless  无边框形态
echo.
echo   自包含发布版把 EXE 放在本 bat 同级，双击 EXE 也能起；
echo   本 bat 只是顺手 cd 到包根 + 把报错说清楚。
echo.
pause
exit /b 0
