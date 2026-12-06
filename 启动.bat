@echo off
setlocal
set "ROOT=%~dp0"
set "LOG=%~dp0_launch.log"

if not exist "%ROOT%gui\gui_main.py" goto :errcode
if not exist "%ROOT%chartgen\core" goto :errbackend
if not exist "%ROOT%python313\pythonw.exe" goto :errpython

start "" "%ROOT%python313\pythonw.exe" "%ROOT%gui\gui_main.py"
>> "%LOG%" echo [%DATE% %TIME%] launched pythonw gui_main.py
goto :eof

:errcode
>> "%LOG%" echo [%DATE% %TIME%] ERROR missing file gui gui_main.py
echo [ERROR] missing file: gui\gui_main.py
echo See _launch.log for details.
pause
exit /b 1

:errbackend
>> "%LOG%" echo [%DATE% %TIME%] ERROR missing dir chartgen core
echo [ERROR] missing dir: chartgen\core
echo See _launch.log for details.
pause
exit /b 1

:errpython
>> "%LOG%" echo [%DATE% %TIME%] ERROR missing file python313 pythonw.exe
echo [ERROR] missing file: python313\pythonw.exe
echo See _launch.log for details.
pause
exit /b 1
