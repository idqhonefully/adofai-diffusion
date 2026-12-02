@echo off
set "ROOT=%~dp0"
if not exist "%ROOT%runtime\python.exe" (
    echo [ERROR] runtime\python.exe not found. Keep the whole audio-sep folder intact.
    pause
    exit /b 1
)
if not exist "%ROOT%sep_gui.py" (
    echo [ERROR] sep_gui.py not found.
    pause
    exit /b 1
)
start "" "%ROOT%runtime\python.exe" "%ROOT%sep_gui.py"
