@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto python
py -3 launcher.py
if errorlevel 1 pause
goto end
:python
where python >nul 2>nul
if errorlevel 1 goto missing
python launcher.py
if errorlevel 1 pause
goto end
:missing
echo Python 3.10+ with Tcl/Tk is required: https://python.org/downloads/windows/
pause
:end
