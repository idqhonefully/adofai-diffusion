@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title ADOFAI Diffusion - 下载模型

set "PY=%~dp0audio-sep\runtime\python.exe"
if not exist "%PY%" (
    echo.
    echo [错误] 找不到内置 Python：%PY%
    echo        请确认本 bat 放在 ADOFAI Diffusion 程序根目录（与 启动.bat 同级）。
    echo.
    pause
    exit /b 1
)

"%PY%" "%~dp0tools\dl_models.py" %*

echo.
pause
